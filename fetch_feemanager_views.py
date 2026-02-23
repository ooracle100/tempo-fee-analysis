#!/usr/bin/env python3
"""
fetch_feemanager_views.py
Resumable fetcher for FeeManager views:
 - collectedFees(address validator, address token) -> uint256
 - getValidatorToken(address validator) -> address
 - getPool(address userToken, address validatorToken) -> (uint256, uint256)

Usage examples:
  # validator list (one per line, 0x-prefixed)
  python3 fetch_feemanager_views.py --validators data/validators.txt --tokens data/tokens.txt
  # OR supply explicit validator,token pairs CSV (validator,token columns):
  python3 fetch_feemanager_views.py --pairs data/validator_token_pairs.csv

Output:
  ./data/feemanager_views.csv
  ./data/feemanager_views_progress.json  (resumable marker)

Environment:
  TEMPO_RPC_URL (default https://rpc.moderato.tempo.xyz)
  FEEMANAGER_ADDR (default 0xfeec000000000000000000000000000000000000)
"""
import os
import time
import json
import csv
import argparse
from datetime import datetime
from web3 import Web3
from web3.exceptions import ContractLogicError

# --- Config / selectors (change only if you know they differ) ---
COLLECTED_FEES_SEL = "e43660c0"   # collectedFees(address,address)
GET_VALIDATOR_TOKEN_SEL = "e94e023b"  # getValidatorToken(address)
GET_POOL_SEL = "c1ec9d23"           # getPool(address,address)
# -----------------------------------------------------------------

RPC_URL = os.getenv("TEMPO_RPC_URL", "https://rpc.moderato.tempo.xyz")
FEEMANAGER_ADDR = os.getenv("FEEMANAGER_ADDR", "0xfeec000000000000000000000000000000000000")

OUT_CSV = os.path.join("data", "feemanager_views.csv")
PROGRESS_PATH = os.path.join("data", "feemanager_views_progress.json")

w3 = Web3(Web3.HTTPProvider(RPC_URL, request_kwargs={"timeout": 20}))
if not w3.is_connected():
    raise SystemExit("❌ RPC connection failed: " + RPC_URL)

def pad_addr_no0x(a: str) -> str:
    if not a:
        return "0" * 64
    s = a.lower().replace("0x", "")
    return s.rjust(64, "0")

def to_hex(x:int) -> str:
    return hex(x)

def decode_uint256(ret: str):
    if not ret or ret == "0x":
        return None
    return int(ret, 16)

def decode_address(ret: str):
    # ABI-encoded address is right-aligned in 32 bytes: take last 40 hex chars
    if not ret or ret == "0x":
        return None
    h = ret[2:]
    if len(h) < 64:
        h = h.rjust(64, "0")
    addr = "0x" + h[-40:]
    try:
        return Web3.to_checksum_address(addr)
    except Exception:
        return addr.lower()

def eth_call_hex(to: str, data_hex: str):
    """Return raw hex string or None on error/revert (records error message)."""
    try:
        payload = {"to": Web3.to_checksum_address(to), "data": "0x" + data_hex}
        res = w3.provider.make_request("eth_call", [payload, "latest"])
        if "error" in res:
            return {"error": res["error"]}
        return {"result": res.get("result")}
    except ContractLogicError as e:
        return {"error": str(e)}
    except Exception as e:
        return {"error": str(e)}

def build_collected_fees_call(validator: str, token: str) -> str:
    return COLLECTED_FEES_SEL + pad_addr_no0x(validator) + pad_addr_no0x(token)

def build_get_validator_token_call(validator: str) -> str:
    return GET_VALIDATOR_TOKEN_SEL + pad_addr_no0x(validator)

def build_get_pool_call(user_token: str, validator_token: str) -> str:
    return GET_POOL_SEL + pad_addr_no0x(user_token) + pad_addr_no0x(validator_token)

def load_validators_tokens(args):
    pairs = []
    if args.pairs:
        with open(args.pairs, newline='') as f:
            rdr = csv.DictReader(f)
            for r in rdr:
                v = r.get('validator') or r.get('validator_address') or r.get('validator_addr')
                t = r.get('token') or r.get('token_address') or r.get('token_addr')
                if v and t:
                    pairs.append((v.strip(), t.strip()))
    else:
        validators = []
        tokens = []
        if args.validators:
            with open(args.validators) as f:
                validators = [l.strip() for l in f if l.strip()]
        if args.tokens:
            with open(args.tokens) as f:
                tokens = [l.strip() for l in f if l.strip()]
        if not validators:
            raise SystemExit("No validators provided. Use --validators or --pairs")
        if not tokens:
            # default to Tempo known stables if tokens file not provided
            tokens = [
                "0x20C0000000000000000000000000000000000000",
                "0x20C0000000000000000000000000000000000001",
                "0x20C0000000000000000000000000000000000002",
                "0x20C0000000000000000000000000000000000003",
            ]
        # build cross-product (validator x tokens) prioritized by validator order
        for v in validators:
            for t in tokens:
                pairs.append((v, t))
    return pairs

def load_progress():
    if os.path.exists(PROGRESS_PATH):
        with open(PROGRESS_PATH) as f:
            return json.load(f)
    return {"index": 0}

def save_progress(idx):
    with open(PROGRESS_PATH, "w") as f:
        json.dump({"index": idx, "ts": datetime.utcnow().isoformat()}, f)

def append_csv_row(row, header=False):
    os.makedirs(os.path.dirname(OUT_CSV), exist_ok=True)
    write_header = header or (not os.path.exists(OUT_CSV))
    with open(OUT_CSV, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(row.keys()))
        if write_header:
            w.writeheader()
        w.writerow(row)

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--validators", help="file with list of validators (one per line, 0x...)")
    p.add_argument("--tokens", help="file with list of tokens (one per line, 0x...)")
    p.add_argument("--pairs", help="CSV with validator,token columns (explicit pairs)")
    p.add_argument("--batch-size", type=int, default=200)
    p.add_argument("--sleep", type=float, default=0.02)
    p.add_argument("--start-index", type=int, default=0)
    args = p.parse_args()

    pairs = load_validators_tokens(args)
    prog = load_progress()
    start = max(prog.get("index", 0), args.start_index)
    total = len(pairs)
    print(f"RPC: {RPC_URL}  FEEMANAGER: {FEEMANAGER_ADDR}")
    print(f"Pairs to fetch: {total} (resuming at {start})")

    # header template row to ensure consistent columns
    header_written = os.path.exists(OUT_CSV)
    processed = 0

    for i in range(start, total):
        validator, token = pairs[i]
        idx_display = f"[{i+1}/{total}]"
        row = {
            "validator": validator,
            "token": token,
            "collected_raw": None,
            "collected_int": None,
            "getValidatorToken_raw": None,
            "getValidatorToken_addr": None,
            "getPool_raw": None,
            "getPool_reserveU": None,
            "getPool_reserveV": None,
            "errors": None,
            "ts": datetime.utcnow().isoformat()
        }

        errs = []

        # 1) collectedFees(validator, token)
        data_cf = build_collected_fees_call(validator, token)
        r_cf = eth_call_hex(FEEMANAGER_ADDR, data_cf)
        if r_cf.get("error"):
            errs.append("collectedFees_err:" + str(r_cf["error"]))
        else:
            row["collected_raw"] = r_cf.get("result")
            row["collected_int"] = decode_uint256(r_cf.get("result"))

        # 2) getValidatorToken(validator)
        data_gt = build_get_validator_token_call(validator)
        r_gt = eth_call_hex(FEEMANAGER_ADDR, data_gt)
        if r_gt.get("error"):
            errs.append("getValidatorToken_err:" + str(r_gt["error"]))
        else:
            row["getValidatorToken_raw"] = r_gt.get("result")
            row["getValidatorToken_addr"] = decode_address(r_gt.get("result"))

        # 3) getPool(userToken=token, validatorToken=validatorToken) -- call only if we have validator token addr
        validator_token_addr = None
        if row["getValidatorToken_addr"]:
            validator_token_addr = row["getValidatorToken_addr"]
            data_gp = build_get_pool_call(token, validator_token_addr)
            r_gp = eth_call_hex(FEEMANAGER_ADDR, data_gp)
            if r_gp.get("error"):
                errs.append("getPool_err:" + str(r_gp["error"]))
            else:
                row["getPool_raw"] = r_gp.get("result")
                # result is two uint256s back-to-back -> decode as two 32-byte integers
                ret = r_gp.get("result")
                if ret and len(ret) >= 66:
                    h = ret[2:].rjust(64*2, "0")
                    u = int(h[0:64], 16)
                    v = int(h[64:128], 16)
                    row["getPool_reserveU"] = u
                    row["getPool_reserveV"] = v

        row["errors"] = ";".join(errs) if errs else ""
        append_csv_row(row, header=not header_written)
        header_written = True
        processed += 1
        save_progress(i + 1)
        if processed % args.batch_size == 0:
            print(f"{idx_display} processed {processed} rows; last processed index saved: {i+1}")
        time.sleep(args.sleep)

    print("DONE. Processed all pairs.")
    save_progress(total)

if __name__ == "__main__":
    main()
