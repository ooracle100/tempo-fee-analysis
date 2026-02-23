#!/usr/bin/env python3
"""
repair_fees.py

Purpose:
  Read existing tempo_transactions_raw.csv, re-fetch receipts for each tx_hash,
  extract authoritative fee (Transfer -> FeeManager) when present, otherwise compute
  a better estimate. Save result to tempo_transactions_raw_reprocessed.csv.

Usage:
  python3 repair_fees.py
"""

import os
import time
import math
import traceback
from dotenv import load_dotenv
from web3 import Web3
import pandas as pd

load_dotenv()

# CONFIG
RPC_URL = os.getenv("TEMPO_RPC_URL", "https://rpc.moderato.tempo.xyz")
INPUT_CSV = os.getenv("INPUT_CSV", "./data/tempo_transactions_raw.csv")
OUTPUT_CSV = os.getenv("OUTPUT_CSV", "./data/tempo_transactions_raw_reprocessed.csv")
BATCH_SIZE = int(os.getenv("REPAIR_BATCH_SIZE", "200"))   # rows to process before flushing
HTTP_TIMEOUT = int(os.getenv("HTTP_TIMEOUT", "20"))
MAX_RPC_RETRIES = int(os.getenv("MAX_RPC_RETRIES", "5"))
RPC_BACKOFF_BASE = float(os.getenv("RPC_BACKOFF_BASE", "0.25"))
RATE_SLEEP = float(os.getenv("RATE_SLEEP", "0.01"))
FEE_MANAGER_ADDR = os.getenv("FEE_MANAGER_ADDR", "0xfeec000000000000000000000000000000000000")
KNOWN_TEMPO_STABLES = {
    "0x20c0000000000000000000000000000000000000": {"symbol": "PathUSD", "decimals": 6},
    "0x20c0000000000000000000000000000000000001": {"symbol": "AlphaUSD", "decimals": 6},
    "0x20c0000000000000000000000000000000000002": {"symbol": "BetaUSD", "decimals": 6},
    "0x20c0000000000000000000000000000000000003": {"symbol": "ThetaUSD", "decimals": 6},
    "0x20c00000000000000000000073de6a754c7fd5ff": {"symbol": "QPUSD", "decimals": 6},
}

# Setup web3
w3 = Web3(Web3.HTTPProvider(RPC_URL, request_kwargs={"timeout": HTTP_TIMEOUT}))
if not w3.is_connected():
    raise SystemExit("❌ Cannot connect to RPC")

# Helpers
def rpc_retry(fn, *args, max_retries=MAX_RPC_RETRIES, base_delay=RPC_BACKOFF_BASE, **kwargs):
    last_exc = None
    for attempt in range(max_retries):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            last_exc = e
            time.sleep(base_delay * (2 ** attempt))
    raise last_exc

def to_hex_prefixed(x):
    if x is None:
        return None
    if hasattr(x, "hex"):
        return "0x" + x.hex()
    s = str(x)
    return s if s.startswith("0x") else "0x" + s

def raw_hex_without_0x(x):
    if x is None:
        return ""
    if hasattr(x, "hex"):
        return x.hex()
    if isinstance(x, (bytes, bytearray)):
        return x.hex()
    if isinstance(x, str):
        return x[2:] if x.startswith("0x") else x
    return ""

def safe_int(x, default=0):
    try:
        return int(x)
    except Exception:
        return default

# lightweight token meta cache
_token_meta_cache = {}
def get_token_metadata(addr):
    if not addr:
        return None, 18
    a = addr.lower()
    if a in _token_meta_cache:
        return _token_meta_cache[a]
    if a in KNOWN_TEMPO_STABLES:
        meta = KNOWN_TEMPO_STABLES[a]
        _token_meta_cache[a] = (meta["symbol"], int(meta["decimals"]))
        return _token_meta_cache[a]
    # try contract read (best-effort)
    try:
        checksum = Web3.to_checksum_address(addr)
        abi = [
            {"constant": True, "inputs": [], "name": "decimals", "outputs": [{"name": "", "type": "uint8"}], "type": "function"},
            {"constant": True, "inputs": [], "name": "symbol", "outputs": [{"name": "", "type": "string"}], "type": "function"},
        ]
        contract = w3.eth.contract(address=checksum, abi=abi)
        decimals = rpc_retry(contract.functions.decimals().call)
        symbol = rpc_retry(contract.functions.symbol().call)
        _token_meta_cache[a] = (symbol, int(decimals))
        return _token_meta_cache[a]
    except Exception:
        _token_meta_cache[a] = (None, 18)
        return _token_meta_cache[a]

# authoritative fee extraction from receipt logs
TRANSFER_TOPIC_NO0X = "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
def extract_fee_from_receipt(receipt, feemanager_addr=FEE_MANAGER_ADDR):
    """
    Return (token_address_checksum, raw_amount_int, amount_human) or (None,None,None)
    """
    feemanager_pad = feemanager_addr.lower().replace("0x", "").rjust(64, "0")
    for log in receipt.get("logs", []):
        topics = log.get("topics") or []
        if not topics:
            continue
        # topic0 compare
        t0 = topics[0].hex() if hasattr(topics[0], "hex") else str(topics[0])
        t0 = t0[2:] if t0.startswith("0x") else t0
        if t0 != TRANSFER_TOPIC_NO0X:
            continue
        if len(topics) < 3:
            continue
        t2 = topics[2].hex() if hasattr(topics[2], "hex") else str(topics[2])
        t2 = t2[2:] if t2.startswith("0x") else t2
        # check fee manager as recipient (topic2)
        if not t2.endswith(feemanager_pad):
            continue
        # token address is log['address']
        token_addr = log.get("address")
        data = log.get("data")
        data_hex = data.hex() if hasattr(data, "hex") else str(data)
        data_hex = data_hex[2:] if data_hex.startswith("0x") else data_hex
        amount_raw = int(data_hex, 16) if data_hex else 0
        # human units assume 6 decimals for Tempo stable; we'll fetch correct decimals later
        amount_human_assume6 = amount_raw / 1_000_000
        return token_addr, amount_raw, amount_human_assume6
    return None, None, None

def compute_estimated_fee_usd(receipt, fee_token_addr):
    """
    Compute fee = ceil(effectiveGasPrice * gasUsed / 10**12) in microdollars (6 decimals)
    Then divide by 10**decimals to get human units.
    We'll return (fee_amount, fee_amount_usd) where fee_amount is in token units.
    """
    gas_used = safe_int(receipt.get("gasUsed", 0))
    eff_price = safe_int(receipt.get("effectiveGasPrice", 0)) or 0
    raw_attodollars = gas_used * eff_price  # attodollars (1e-18 USD)
    # Convert attodollars -> microdollars (1e-6 USD) requires dividing by 1e12
    # use ceiling: (raw + denom - 1) // denom
    denom = 10 ** 12
    microdollars = (raw_attodollars + denom - 1) // denom
    # microdollars are integer in units of 1e-6 USD; to token units:
    # if token decimals = 6 then token units == microdollars
    symbol, decimals = get_token_metadata(fee_token_addr) if fee_token_addr else (None, 6)
    fee_token_decimals = int(decimals or 6)
    # convert microdollars -> human token amount depends on decimals:
    # microdollars is anchored to 6 decimals; if fee token uses 6 decimals, fee_amount = microdollars / 10**6
    fee_amount_in_token = microdollars / (10 ** fee_token_decimals)
    # USD (since stablecoins) ≈ fee_amount_in_token (1 token = $1)
    fee_usd = fee_amount_in_token if ((fee_token_addr and fee_token_addr.lower() in KNOWN_TEMPO_STABLES) or (symbol and 'USD' in str(symbol).upper())) else None
    return fee_amount_in_token, fee_usd

# MAIN
def main():
    if not os.path.exists(INPUT_CSV):
        raise SystemExit(f"Input file not found: {INPUT_CSV}")

    # Define the authoritative column order based on tempo_collector.py / tempo_transactions_raw.csv
    CORRECT_COLUMNS = [
        "block_number", "timestamp", "datetime", "tx_hash", "from_address", "to_address", "value",
        "gas_limit", "gas_price", "gas_used", "effective_gas_price", "nonce", "status", "logs_count",
        "contract_address", "input_data", "input_length", "fee_token_addr", "fee_payer",
        "fee_token_symbol", "fee_token_decimals", "fee_token_amount", "fee_token_usd", "fee_anomaly",
        "is_contract_creation", "is_token_transfer", "is_batch_call", "is_sponsored", "has_memo", "is_failed"
    ]

    print(f"Reading {INPUT_CSV} with forced schema (30 columns)...")
    # robustly read:
    # - header=0: skip the first row (whether it's 'col_0...' or correct header)
    # - names=CORRECT_COLUMNS: assign our authoritative names
    # - usecols=range(30): only read the first 30 columns, ignoring any trailing garbage
    # - on_bad_lines='warn': warn if rows are still problematic (e.g. too few columns)
    try:
        df = pd.read_csv(
            INPUT_CSV,
            dtype=str,
            header=0,
            names=CORRECT_COLUMNS,
            usecols=list(range(30)),
            on_bad_lines='warn'
        )
    except Exception as e:
        print(f"CRITICAL: Failed to read CSV: {e}")
        # fallback for debugging? No, just fail.
        raise e

    print(f"Successfully loaded {len(df)} rows.")

    # basic validation
    if "tx_hash" not in df.columns:
         raise KeyError("tx_hash column missing even after forcing schema. This should not happen.")
    
    # drop empty rows if any
    df.dropna(subset=["tx_hash"], inplace=True)
    
    tx_hashes = df["tx_hash"].astype(str).tolist()
    total = len(tx_hashes)
    print(f"Loaded {total:,} tx hashes from {INPUT_CSV}")

    # Prepare output CSV: write header first if needed
    out_cols = list(df.columns)
    add_cols = [
        "fee_token_onchain_addr", "fee_token_onchain_raw", "fee_token_onchain",
        "fee_token_addr", "fee_token_symbol", "fee_token_decimals",
        "fee_token_amount_estimated", "fee_token_usd", "fee_source", "fee_anomaly"
    ]
    for c in add_cols:
        if c not in out_cols:
            out_cols.append(c)

    # Resume logic
    processed = set()
    if os.path.exists(OUTPUT_CSV):
        try:
            print(f"Checking {OUTPUT_CSV} for existing records...")
            # optimize by only reading the tx_hash col
            dprev = pd.read_csv(OUTPUT_CSV, usecols=["tx_hash"], dtype=str)
            processed = set(dprev["tx_hash"].astype(str).tolist())
            print(f"Resuming: {len(processed):,} transactions already processed.")
        except Exception as e:
            print(f"Warning: Could not read existing output for resume: {e}")
            processed = set()

    # Filter tx_hashes to only those needing processing
    tx_hashes_todo = [t for t in tx_hashes if t not in processed]
    print(f"Transactions remaining to process: {len(tx_hashes_todo):,}")

    if not tx_hashes_todo:
        print("All transactions processed. Exiting.")
        return

    # open output file in append mode check
    first_write = not os.path.exists(OUTPUT_CSV)
    
    # Thread pool config
    MAX_WORKERS = int(os.getenv("MAX_WORKERS", "10"))
    print(f"Starting parallel processing with {MAX_WORKERS} workers...")

    from concurrent.futures import ThreadPoolExecutor, as_completed

    rows_buffer = []
    completed_count = 0
    total_todo = len(tx_hashes_todo)

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        # submit all tasks
        # mapping future -> tx_hash for tracking/debugging if needed
        future_to_tx = {
            executor.submit(process_single_tx, txh, df, FEE_MANAGER_ADDR): txh 
            for txh in tx_hashes_todo
        }

        try:
            for future in as_completed(future_to_tx):
                txh = future_to_tx[future]
                try:
                    result_row = future.result()
                    if result_row:
                        rows_buffer.append(result_row)
                except Exception as exc:
                    print(f"Generated an exception for {txh}: {exc}")
                
                completed_count += 1
                if completed_count % 100 == 0:
                    print(f"Progress: {completed_count}/{total_todo} ({completed_count/total_todo:.1%}) done")

                # buffer flush in main thread (thread-safe writing)
                if len(rows_buffer) >= BATCH_SIZE:
                    _flush(rows_buffer, out_cols, OUTPUT_CSV, first_write)
                    first_write = False
                    rows_buffer = []
        except KeyboardInterrupt:
            print("Stopping...")
            executor.shutdown(wait=False)
            raise

    # final flush
    if rows_buffer:
        _flush(rows_buffer, out_cols, OUTPUT_CSV, first_write)

    print(f"Done. Output: {OUTPUT_CSV}")


def process_single_tx(txh, whole_df, fee_manager):
    """
    Worker function to process one tx.
    Returns a dict (row) or None.
    """
    # get base row data efficiently
    # filtering huge dataframe per row is slow, but acceptable if df is in memory
    # optimization hack: pass the row data series directly if possible, but 
    # to avoid pickling huge objects, passing `whole_df` is actually shared memory in threads (GIL).
    # Locating row:
    try:
        # this lookup might be the bottleneck if DF is huge. 
        # But pandas dict lookup is fast if indexed? No index set on tx_hash.
        # Speedup: create a dict mapping tx_hash -> row_dict ONCE before loop?
        # For 38k rows, it uses ~100MB RAM. Fine.
        # Let's rely on the fact we are I/O bound on RPC.
        base_series = whole_df[whole_df["tx_hash"] == txh].iloc[0]
        base_row = base_series.to_dict()
    except IndexError:
        print(f"Error: tx {txh} not found in dataframe (?)")
        return None

    try:
        # fetch receipt
        receipt = rpc_retry(w3.eth.get_transaction_receipt, txh)
    except Exception as e:
        # print(f"Receipt error for {txh}: {e}")
        # keep original row, mark failure
        base_row.update({
            "fee_source": "receipt_error",
            "fee_anomaly": True
        })
        return base_row

    # core logic
    try:
        token_addr_onchain, amt_raw, amt_human = extract_fee_from_receipt(receipt, fee_manager)
    except Exception:
        token_addr_onchain, amt_raw, amt_human = None, None, None

    fee_source = None
    fee_usd = None
    fee_token_symbol = None
    fee_token_decimals = None
    fee_token_amount_estimated = None
    fee_token_addr_final = None
    fee_token_onchain_val = None
    fee_token_onchain_raw_val = None
    fee_anomaly = False

    if token_addr_onchain and amt_raw is not None:
        # got on-chain Transfer->FeeManager
        fee_token_onchain_raw_val = int(amt_raw)
        sym, dec = get_token_metadata(token_addr_onchain)
        fee_token_symbol = sym
        fee_token_decimals = int(dec or 6)
        # calc float
        try:
            fee_token_onchain_val = fee_token_onchain_raw_val / (10 ** fee_token_decimals)
        except:
            fee_token_onchain_val = 0
        
        fee_token_addr_final = to_hex_prefixed(token_addr_onchain)
        
        # USD mapping
        if fee_token_addr_final.lower() in KNOWN_TEMPO_STABLES:
            fee_usd = fee_token_onchain_val
        elif fee_token_symbol and 'USD' in str(fee_token_symbol).upper():
            fee_usd = fee_token_onchain_val
        
        fee_source = "onchain"
    else:
        # fallback estimate
        try:
            receipt_fee_token = receipt.get("feeToken")
            if isinstance(receipt_fee_token, dict):
                fee_token_addr_raw = receipt_fee_token.get("address")
            else:
                fee_token_addr_raw = receipt_fee_token
            
            fee_token_addr_candidate = fee_token_addr_raw or base_row.get("fee_token_addr") or base_row.get("fee_token")
            if fee_token_addr_candidate:
                fee_token_addr_final = to_hex_prefixed(fee_token_addr_candidate)
            
            fee_token_amount_estimated, fee_usd = compute_estimated_fee_usd(receipt, fee_token_addr_final)
            
            if fee_token_addr_final:
                sym, dec = get_token_metadata(fee_token_addr_final)
                fee_token_symbol = sym
                fee_token_decimals = int(dec or 6)
            
            fee_source = "estimated"
        except Exception:
            fee_source = "estimate_error"

    # anomaly check
    # anomaly check
    if fee_usd is not None:
        if fee_usd < 0 or fee_usd > 50: 
            fee_anomaly = True
            # keep the value but mark anomaly
    
    base_row.update({
        "fee_token_onchain_addr": to_hex_prefixed(token_addr_onchain) if token_addr_onchain else None,
        "fee_token_onchain_raw": fee_token_onchain_raw_val,
        "fee_token_onchain": fee_token_onchain_val,
        "fee_token_addr": fee_token_addr_final,
        "fee_token_symbol": fee_token_symbol,
        "fee_token_decimals": fee_token_decimals,
        "fee_token_amount_estimated": fee_token_amount_estimated,
        "fee_token_usd": fee_usd,
        "fee_source": fee_source,
        "fee_anomaly": fee_anomaly
    })
    
    return base_row


def _flush(rows, columns, outpath, write_header):
    """Append rows (list of dict) to CSV"""
    if not rows: return
    df_out = pd.DataFrame(rows, columns=columns)
    df_out.to_csv(outpath, mode="a", header=write_header, index=False)
    print(f"  Flushed {len(rows)} rows to {outpath}")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Interrupted by user")
    except Exception:
        traceback.print_exc()
        raise
