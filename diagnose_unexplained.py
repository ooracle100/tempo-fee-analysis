#!/usr/bin/env python3
# diagnose_unexplained.py
import os, time, csv
from dotenv import load_dotenv
from web3 import Web3
import pandas as pd

load_dotenv()
RPC = os.getenv("TEMPO_RPC_URL", "https://rpc.moderato.tempo.xyz")
OUT = "data/unexplained_receipt_logs.csv"
SAMPLE_N = int(os.getenv("DIAG_SAMPLE_N", "100"))

w3 = Web3(Web3.HTTPProvider(RPC, request_kwargs={"timeout": 30}))
if not w3.is_connected():
    raise SystemExit("Cannot connect to RPC")

# load unexplained list (from earlier mismatch file)
mfile = "data/mismatch_unexplained_sample.csv"
if not os.path.exists(mfile):
    raise SystemExit(f"{mfile} not found — run mismatch classification first")

df = pd.read_csv(mfile, dtype=str)
txs = df["tx_hash"].dropna().unique().tolist()[:SAMPLE_N]

TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
rows = []
for tx in txs:
    try:
        rec = w3.eth.get_transaction_receipt(tx)
    except Exception as e:
        rows.append({"tx_hash": tx, "error": f"receipt_error: {e}"})
        time.sleep(0.05)
        continue

    logs = rec.get("logs", []) or []
    for i, log in enumerate(logs):
        # ensure topic0 exists
        t0 = None
        try:
            t0 = (log["topics"][0].hex() if hasattr(log["topics"][0], "hex") else str(log["topics"][0]))
        except Exception:
            t0 = ""
        if not t0:
            continue
        if t0.lower().replace("0x","") != TRANSFER_TOPIC:
            continue

        token_addr = log.get("address")
        data = log.get("data") or b"0x0"
        data_hex = data.hex() if hasattr(data, "hex") else str(data)
        data_hex = data_hex[2:] if data_hex.startswith("0x") else data_hex
        try:
            amount_raw = int(data_hex, 16)
        except:
            amount_raw = None

        # try fetch decimals (best-effort)
        decimals = None
        try:
            token_chksum = Web3.to_checksum_address(token_addr)
            erc20 = w3.eth.contract(address=token_chksum, abi=[
                {"constant": True, "inputs": [], "name": "decimals", "outputs": [{"name": "", "type": "uint8"}], "type": "function"},
                {"constant": True, "inputs": [], "name": "symbol", "outputs": [{"name": "", "type": "string"}], "type": "function"},
            ])
            decimals = erc20.functions.decimals().call()
            symbol = erc20.functions.symbol().call()
        except Exception:
            # fallback known tempo stables assumption
            token_addr_l = (token_addr or "").lower()
            if token_addr_l in ("0x20c0000000000000000000000000000000000000",
                                "0x20c0000000000000000000000000000000000001",
                                "0x20c0000000000000000000000000000000000002",
                                "0x20c0000000000000000000000000000000000003"):
                decimals = 6
                symbol = "TempoStable"
            else:
                decimals = None
                symbol = None

        human = None
        if amount_raw is not None and decimals is not None:
            human = amount_raw / (10 ** decimals)

        rows.append({
            "tx_hash": tx,
            "log_index": log.get("logIndex"),
            "token": token_addr,
            "symbol": symbol,
            "decimals": decimals,
            "amount_raw": amount_raw,
            "amount_human": human,
            "computed_micro_from_receipt_formula": None  # placeholder
        })

    time.sleep(0.03)  # gentle rate
# write CSV
keys = ["tx_hash","log_index","token","symbol","decimals","amount_raw","amount_human"]
with open(OUT, "w", newline="") as f:
    w = csv.DictWriter(f, keys)
    w.writeheader()
    for r in rows:
        w.writerow(r)

print("Wrote", OUT, "— inspect rows for each tx to see which transfer corresponds to FeeManager transfer and whether amounts match computed micro.")
