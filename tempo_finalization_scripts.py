#!/usr/bin/env python3
"""
tempo_finalization_scripts.py

Usage:
  python3 tempo_finalization_scripts.py mismatch-summary
  python3 tempo_finalization_scripts.py finalize-snapshot
  python3 tempo_finalization_scripts.py spot-check --sample-file data/mismatch_unexplained_sample.csv
  python3 tempo_finalization_scripts.py charts --out-dir data/charts

Notes:
- Expects your main repaired file at data/tempo_transactions_repaired.csv (or .norm.csv)
- Uses TEMPO_RPC_URL environment or --rpc-url for eth calls (spot-check).
- Idempotent: re-running will overwrite the intended outputs but not the source CSVs.
"""
import os
import sys
import json
import time
import argparse
from pathlib import Path
from math import ceil
import pandas as pd

# optional web3 for spot-check
try:
    from web3 import Web3
except Exception:
    Web3 = None

ROOT = Path.cwd()
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)

def load_repaired(prefer_normalized=True):
    """Load the repaired dataset (prefer normalized file if present)."""
    candidates = []
    if prefer_normalized:
        candidates.append(DATA / "tempo_transactions_repaired.norm.csv")
        candidates.append(DATA / "tempo_transactions_repaired.csv")
    else:
        candidates.append(DATA / "tempo_transactions_repaired.csv")
        candidates.append(DATA / "tempo_transactions_repaired.norm.csv")
    for p in candidates:
        if p.exists():
            print(f"Loading: {p}")
            return pd.read_csv(p, dtype=str, low_memory=False)
    raise FileNotFoundError("No repaired file found; expected data/tempo_transactions_repaired*.csv")

# -------------------------
# mismatch-summary
# -------------------------
def mismatch_summary(output_prefix="data"):
    df = load_repaired()
    # safe numeric conversions
    gas_used = pd.to_numeric(df.get("gas_used"), errors="coerce").fillna(0).astype(int)
    eff_price = pd.to_numeric(df.get("effective_gas_price"), errors="coerce").fillna(0).astype(int)

    # computed microdollars (integer micro = ceil(gas_used * eff_price / 1e12))
    raw = gas_used.astype(object) * eff_price.astype(object)  # object to keep python int if needed
    denom = 10 ** 12
    computed_micro = ((raw + denom - 1) // denom).astype(int)

    # on-chain micro from fee_token_onchain if present (fee_token_onchain is token units, 6 decimals assumed)
    onchain_token = pd.to_numeric(df.get("fee_token_onchain"), errors="coerce")
    onchain_micro = (onchain_token * 1e6).round().fillna(pd.NA).astype("Int64")

    # classification
    reason = []
    for cm, om in zip(computed_micro, onchain_micro):
        if pd.isna(om):
            reason.append("computed_only")
        else:
            # exact or very close (<=1 micro)
            if abs(int(om) - int(cm)) <= 1:
                reason.append("match_exact")
            else:
                # if onchain >> computed (possible AMM or swap moved large amounts) mark as amm_like
                if int(om) > max(1, int(cm)) * 1000:
                    reason.append("amm_like")
                else:
                    reason.append("unexplained_diff")

    df_out = df.copy()
    df_out["computed_micro"] = computed_micro
    df_out["onchain_micro"] = onchain_micro
    df_out["mismatch_reason"] = reason

    # summary counts
    summary = df_out["mismatch_reason"].value_counts().to_dict()
    (Path(output_prefix) / "mismatch_reason_summary.csv").write_text(json.dumps(summary, indent=2))
    print("Wrote data/mismatch_reason_summary.csv")

    # write samples (up to 200 each)
    samples = {
        "mismatch_unexplained_sample.csv": df_out[df_out["mismatch_reason"] == "unexplained_diff"].head(200),
        "mismatch_amm_sample.csv": df_out[df_out["mismatch_reason"] == "amm_like"].head(200),
        "mismatch_computed_only_sample.csv": df_out[df_out["mismatch_reason"] == "computed_only"].head(200),
    }
    for name, sample in samples.items():
        path = Path(output_prefix) / name
        sample.to_csv(path, index=False)
        print(f"Wrote: {path} ({len(sample)} rows)")

    return df_out

# -------------------------
# finalize-snapshot
# -------------------------
def finalize_snapshot(out_name="data/tempo_transactions_final.snapshot.csv"):
    print("Finalizing snapshot...")
    df = load_repaired()
    # normalize token addrs
    df["fee_token_addr_norm"] = df.get("fee_token_addr", "").fillna("").astype(str).str.strip().str.lower()
    # normalize datetime
    df["datetime"] = pd.to_datetime(df["datetime"], utc=True, errors="coerce")

    # attach FeeManager aggregates if available (feemanager_views.csv)
    fm_file = DATA / "feemanager_views.csv"
    if fm_file.exists():
        try:
            fm = pd.read_csv(fm_file, dtype=str, low_memory=False)
            # expect fm to have columns like validator, token (address), collected_micro (int) or collected_token
            # normalize token column name guesses
            token_col = next((c for c in ["token","fee_token_addr","token_addr"] if c in fm.columns), None)
            collected_col = next((c for c in ["collected_micro","collected","collected_token","collected_amount"] if c in fm.columns), None)
            if token_col and collected_col:
                fm["token_norm"] = fm[token_col].astype(str).str.lower().str.replace("^0x","", regex=True).apply(lambda x: "0x"+x if x and not x.startswith("0x") else x)
                # aggregate by token_norm
                agg = fm.groupby("token_norm")[collected_col].agg(lambda s: pd.to_numeric(s, errors="coerce").sum()).reset_index().rename(columns={collected_col: "feemanager_collected_micro"})
                # token_norm format might have 0x prefix; normalize ours for merge key
                agg["token_norm"] = agg["token_norm"].astype(str).str.lower()
                # merge into df keyed by fee_token_addr_norm
                df["fee_token_addr_norm"] = df["fee_token_addr_norm"].astype(str).str.lower()
                # try a merge
                # make a matching token_norm form: keep both lowercase with/without 0x
                agg_key = agg["token_norm"].str.lower()
                df = df.merge(agg.rename(columns={"token_norm":"fee_token_addr_norm"}), on="fee_token_addr_norm", how="left")
                print("Attached feemanager aggregated totals (by token) into snapshot.")
            else:
                print("feemanager_views.csv present but missing expected token/collected columns — skipping merge.")
        except Exception as e:
            print("Failed to process feemanager_views.csv:", e)
    else:
        print("No feemanager_views.csv found — snapshot will not include FeeManager aggregates.")

    # write final snapshot
    outp = Path(out_name)
    df.to_csv(outp, index=False)
    print(f"Wrote final snapshot: {outp} ({len(df)} rows)")
    return outp

# -------------------------
# spot-check receipts (resumable)
# -------------------------
def spot_check(sample_file, rpc_url=None, out_dir="data/spot_check", batch_sleep=0.01):
    if Web3 is None:
        raise SystemExit("web3.py is required for spot-check. Install it in your venv (pip install web3).")

    rpc_url = rpc_url or os.getenv("TEMPO_RPC_URL", "https://rpc.moderato.tempo.xyz")
    w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 20}))
    if not w3.is_connected():
        raise SystemExit(f"Cannot connect to RPC {rpc_url}")

    sample = pd.read_csv(sample_file, dtype=str, usecols=["tx_hash"])["tx_hash"].astype(str).tolist()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    prog_file = out_dir / "progress.json"
    processed = set()
    if prog_file.exists():
        try:
            processed = set(json.loads(prog_file.read_text()))
        except Exception:
            processed = set()

    for idx, tx in enumerate(sample, start=1):
        if tx in processed:
            continue
        try:
            r = w3.eth.get_transaction_receipt(tx)
            # convert web3 types to native
            rec = dict(r)
            # ensure logs are serializable (convert HexBytes)
            for li, lg in enumerate(rec.get("logs", []) or []):
                rec["logs"][li] = {k: (v.hex() if hasattr(v, "hex") else v) for k, v in dict(lg).items()}
            (out_dir / f"{tx}.json").write_text(json.dumps(rec, indent=2))
            processed.add(tx)
            if idx % 20 == 0:
                print(f"[{idx}/{len(sample)}] saved {tx}")
        except Exception as e:
            print(f"[{idx}/{len(sample)}] receipt error {tx}: {e}")
            # save minimal error file
            (out_dir / f"{tx}.json").write_text(json.dumps({"error": str(e)}))
            processed.add(tx)
        finally:
            prog_file.write_text(json.dumps(sorted(list(processed))))
            time.sleep(batch_sleep)
    print("Spot-check complete. Files in", out_dir)

# -------------------------
# charts
# -------------------------
def charts(out_dir="data/charts"):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.ticker as mticker

    df = load_repaired()
    df["datetime"] = pd.to_datetime(df["datetime"], utc=True, errors="coerce")

    # IMPORTANT: fee_token_onchain includes liquidity/swap amounts routed through
    # FeeManager, NOT just gas fees. The actual gas fee is:
    #   gasUsed × effectiveGasPrice / 10^18  (in token units, assuming 6-decimal stablecoins)
    gas_used = pd.to_numeric(df.get("gas_used"), errors="coerce").fillna(0)
    eff_price = pd.to_numeric(df.get("effective_gas_price"), errors="coerce").fillna(0)
    df["fee"] = (gas_used * eff_price) / 1e18

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # map known tokens to friendly names (used across charts)
    NAME_MAP = {
        "0x20c0000000000000000000000000000000000000": "PathUSD",
        "0x20c0000000000000000000000000000000000001": "AlphaUSD",
        "0x20c0000000000000000000000000000000000002": "BetaUSD",
        "0x20c0000000000000000000000000000000000003": "ThetaUSD",
    }

    def abbrev_addr(addr):
        """Shorten a hex address to 0x1234…abcd format."""
        s = str(addr).strip()
        if len(s) > 12 and s.startswith("0x"):
            return s[:6] + "…" + s[-4:]
        return s

    # ── 1. Hourly time series ──
    ts = df.set_index("datetime").resample("1h")["fee"].agg(["sum", "count"]).reset_index()
    ts_path = out_dir / "fee_timeseries_hourly.csv"
    ts.to_csv(ts_path, index=False)

    fig, ax = plt.subplots(figsize=(12, 5))
    ax.plot(ts["datetime"], ts["sum"], linewidth=1.2)
    ax.set_title("Tempo Testnet — Hourly Gas Fees", fontsize=14, fontweight="bold")
    ax.set_xlabel("Date / Time (UTC)")
    ax.set_ylabel("Gas Fees (USD-equivalent)")
    ax.yaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: f"{x:,.0f}"))
    fig.autofmt_xdate()
    plt.tight_layout()
    plt.savefig(out_dir / "fee_timeseries_hourly.png", dpi=150)
    plt.close(fig)
    print(f"Wrote {ts_path} and PNG")

    # ── 2. Token fee share (pie) ──
    df["fee_token_addr_norm"] = df.get("fee_token_addr", "").fillna("").astype(str).str.lower()
    token_agg = df.groupby("fee_token_addr_norm")["fee"].sum().sort_values(ascending=False).reset_index().rename(columns={"fee": "total_fee"})
    # friendly name, or abbreviated address for unknowns
    token_agg["token_name"] = token_agg["fee_token_addr_norm"].map(NAME_MAP).fillna(
        token_agg["fee_token_addr_norm"].apply(abbrev_addr)
    )
    token_agg.to_csv(out_dir / "token_fee_share.csv", index=False)

    fig, ax = plt.subplots(figsize=(8, 8))
    # filter out tokens with < 0.5% share to avoid label overlap / shading
    total_all = token_agg["total_fee"].sum()
    top = token_agg[(token_agg["total_fee"] > 0) & (token_agg["total_fee"] / total_all >= 0.005)].head(10)
    ax.pie(top["total_fee"], labels=top["token_name"], autopct="%1.1f%%", textprops={"fontsize": 11})
    ax.set_title("Tempo Testnet — Fee Token Share", fontsize=14, fontweight="bold")
    plt.tight_layout()
    plt.savefig(out_dir / "token_fee_share_top10.png", dpi=150)
    plt.close(fig)
    print("Wrote token fee share CSV + pie PNG")

    # ── 3. Top payers (horizontal bar) ──
    payer_agg = df.groupby("from_address")["fee"].sum().sort_values(ascending=False).reset_index().rename(columns={"fee": "total_fee"})
    payer_agg.head(200).to_csv(out_dir / "top_payers.csv", index=False)

    fig, ax = plt.subplots(figsize=(10, 6))
    top10 = payer_agg.head(10)
    labels = top10["from_address"].apply(abbrev_addr)[::-1]
    values = top10["total_fee"][::-1]
    ax.barh(labels, values)
    ax.set_title("Tempo Testnet — Top 10 Fee Payers", fontsize=14, fontweight="bold")
    ax.set_xlabel("Total Gas Fees Paid (USD-equivalent)")
    ax.xaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: f"{x:,.0f}"))
    plt.tight_layout()
    plt.savefig(out_dir / "top_payers.png", dpi=150)
    plt.close(fig)
    print("Wrote top payers CSV + PNG")

    # validator collected (if feemanager_views aggregated attached in snapshot)
    fm_agg_col = "feemanager_collected_micro"
    if fm_agg_col in df.columns:
        # convert micro -> token units
        df_fmv = df[~df[fm_agg_col].isna()][["fee_token_addr_norm", fm_agg_col]].drop_duplicates()
        df_fmv[fm_agg_col] = pd.to_numeric(df_fmv[fm_agg_col], errors="coerce").fillna(0)
        df_fmv["collected_token_units"] = df_fmv[fm_agg_col] / 1e6
        df_fmv.to_csv(out_dir / "validator_collected_token_by_token.csv", index=False)
        print("Wrote validator_collected_token_by_token.csv")

    print("Charts complete in", out_dir)

# -------------------------
# CLI
# -------------------------
def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("mismatch-summary")
    sub.add_parser("finalize-snapshot")
    sp = sub.add_parser("spot-check")
    sp.add_argument("--sample-file", required=True)
    sp.add_argument("--rpc-url", required=False)
    sp.add_argument("--out-dir", default="data/spot_check")
    ch = sub.add_parser("charts")
    ch.add_argument("--out-dir", default="data/charts")

    args = parser.parse_args()
    if args.cmd == "mismatch-summary":
        mismatch_summary()
    elif args.cmd == "finalize-snapshot":
        finalize_snapshot()
    elif args.cmd == "spot-check":
        spot_check(args.sample_file, rpc_url=args.rpc_url, out_dir=args.out_dir)
    elif args.cmd == "charts":
        charts(out_dir=args.out_dir)
    else:
        parser.print_help()

if __name__ == "__main__":
    main()
