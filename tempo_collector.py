#!/usr/bin/env python3
"""
tempo_collector.py — robust, chunked, resumable Tempo testnet collector

Run:
    NUM_BLOCKS=1000 CHUNK_SIZE=500 python3 tempo_collector.py

What it does (sequence):
 - load config / env
 - connect to RPC (with timeout)
 - load existing CSV (dedupe) and checkpoint file (resume)
 - iterate blocks in chunks -> fetch block -> for each tx fetch tx+receipt (with retry)
 - extract authoritative fee from logs (Transfer -> FeeManager) if present
 - otherwise estimate fee using gasUsed * effectiveGasPrice (and decimals)
 - classify tx and append as CSV row (atomic append)
 - write checkpoint per-block
"""

import os
import time
import sys
import traceback
from datetime import datetime, timezone
from dotenv import load_dotenv
from web3 import Web3
import pandas as pd

# ------------------------------
# Configuration / env
# ------------------------------
load_dotenv()

RPC_URL = os.getenv("TEMPO_RPC_URL", "https://rpc.moderato.tempo.xyz")
NUM_BLOCKS = int(os.getenv("NUM_BLOCKS", "1000"))
OUT_DIR = os.getenv("OUT_DIR", "./data")
OUTPUT_FILE = os.path.join(OUT_DIR, "tempo_transactions_raw.csv")
LAST_BLOCK_FILE = os.path.join(OUT_DIR, "last_block.chk")

CHUNK_SIZE = int(os.getenv("CHUNK_SIZE", "500"))
TX_LOG_STEP = int(os.getenv("TX_LOG_STEP", "100"))

HTTP_TIMEOUT = int(os.getenv("HTTP_TIMEOUT", "20"))
MAX_RPC_RETRIES = int(os.getenv("MAX_RPC_RETRIES", "5"))
RPC_BACKOFF_BASE = float(os.getenv("RPC_BACKOFF_BASE", "0.25"))
BLOCK_LOG_INTERVAL = int(os.getenv("BLOCK_LOG_INTERVAL", "25"))
MAX_CONSECUTIVE_BLOCK_FAILURES = int(os.getenv("MAX_BLOCK_FAILURES", "10"))

# Fee sanity threshold (USD) — used for sanity when mapping to USD
MAX_REASONABLE_FEE_USD = float(os.getenv("MAX_REASONABLE_FEE_USD", "1000.0"))

# Known Tempo TIP-20 stablecoins (canonical 6 decimals)
KNOWN_TEMPO_STABLES = {
    "0x20c0000000000000000000000000000000000000": {"symbol": "PathUSD", "decimals": 6},
    "0x20c0000000000000000000000000000000000001": {"symbol": "AlphaUSD", "decimals": 6},
    "0x20c0000000000000000000000000000000000002": {"symbol": "BetaUSD", "decimals": 6},
    "0x20c0000000000000000000000000000000000003": {"symbol": "ThetaUSD", "decimals": 6},
    "0x20c00000000000000000000073de6a754c7fd5ff": {"symbol": "QPUSD", "decimals": 6},
}

# FeeManager precompile (checksum)
FEE_MANAGER_ADDR = Web3.to_checksum_address("0xfeec000000000000000000000000000000000000")

# Precompute ERC-20 Transfer topic (no 0x)
TRANSFER_TOPIC_NO0X = "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"

os.makedirs(OUT_DIR, exist_ok=True)

# ------------------------------
# Connect to RPC
# ------------------------------
w3 = Web3(Web3.HTTPProvider(RPC_URL, request_kwargs={"timeout": HTTP_TIMEOUT}))
if not w3.is_connected():
    raise SystemExit("❌ Failed to connect to Tempo RPC")

print(f"✅ Connected to Tempo testnet")
print(f"Chain ID: {w3.eth.chain_id}")
print(f"Latest block: {w3.eth.block_number:,}")

# ------------------------------
# Utility helpers
# ------------------------------
def rpc_retry(fn, *args, max_retries=MAX_RPC_RETRIES, base_delay=RPC_BACKOFF_BASE, **kwargs):
    """Retry wrapper with exponential backoff."""
    last_exc = None
    for attempt in range(max_retries):
        try:
            if attempt > 0:
                print(f"  rpc_retry: attempt {attempt+1} for {getattr(fn, '__name__', str(fn))}", flush=True)
            return fn(*args, **kwargs)
        except Exception as e:
            last_exc = e
            print(f"  rpc_retry: {getattr(fn,'__name__',str(fn))} failed attempt {attempt+1}: {e}", flush=True)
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

# token metadata cache
_token_meta_cache = {}

def get_token_metadata(addr):
    """
    Returns (symbol, decimals). Caches results.
    Checks KNOWN_TEMPO_STABLES first; otherwise attempts contract call (with retry).
    """
    if not addr:
        return None, 18
    # normalize to lowercase hex string
    addr_norm = addr.lower() if isinstance(addr, str) else to_hex_prefixed(addr).lower()
    if addr_norm in _token_meta_cache:
        return _token_meta_cache[addr_norm]
    if addr_norm in KNOWN_TEMPO_STABLES:
        meta = KNOWN_TEMPO_STABLES[addr_norm]
        _token_meta_cache[addr_norm] = (meta["symbol"], int(meta["decimals"]))
        return _token_meta_cache[addr_norm]

    # contract fallback
    try:
        checksum = Web3.to_checksum_address(addr)
        abi = [
            {"constant": True, "inputs": [], "name": "decimals", "outputs": [{"name": "", "type": "uint8"}], "type": "function"},
            {"constant": True, "inputs": [], "name": "symbol", "outputs": [{"name": "", "type": "string"}], "type": "function"},
        ]
        contract = w3.eth.contract(address=checksum, abi=abi)
        try:
            decimals = rpc_retry(contract.functions.decimals().call)
        except Exception:
            decimals = 18
        try:
            symbol = rpc_retry(contract.functions.symbol().call)
        except Exception:
            symbol = None
        _token_meta_cache[addr_norm] = (symbol, int(decimals))
        return _token_meta_cache[addr_norm]
    except Exception:
        _token_meta_cache[addr_norm] = (None, 18)
        return _token_meta_cache[addr_norm]

# ------------------------------
# Classification helper
# ------------------------------
def classify_transaction_type(tx_data):
    flags = {
        'is_contract_creation': False,
        'is_token_transfer': False,
        'is_batch_call': False,
        'is_sponsored': False,
        'has_memo': False,
        'is_failed': False,
    }
    if tx_data.get('to_address') in (None, '', '0x', '0x0'):
        flags['is_contract_creation'] = True
    inp = tx_data.get('input_data') or '0x'
    if inp and inp[2:].startswith('a9059cbb'):
        flags['is_token_transfer'] = True
    if int(tx_data.get('logs_count', 0)) > 5:
        flags['is_batch_call'] = True
    if tx_data.get('fee_payer') and tx_data.get('from_address') and tx_data.get('fee_payer').lower() != tx_data.get('from_address').lower():
        flags['is_sponsored'] = True
    if flags['is_token_transfer'] and int(tx_data.get('input_length', 0)) > 68:
        flags['has_memo'] = True
    if tx_data.get('status') == 0:
        flags['is_failed'] = True
    return flags

# ------------------------------
# Authoritative fee extractor (single, robust)
# ------------------------------
def extract_fee_from_receipt(receipt, feemanager_addr=FEE_MANAGER_ADDR):
    """
    Search receipt logs for ERC20 Transfer -> FeeManager.
    Returns (token_addr, amount_raw, amount_decimal) or (None, None, None).
    This is authoritative when present.
    """
    feemanager_pad = feemanager_addr.lower().replace("0x", "").rjust(64, "0")
    for log in receipt.get("logs", []):
        topics = log.get("topics") or []
        if len(topics) < 3:
            continue
        # topic0 (Transfer signature)
        topic0 = topics[0].hex() if hasattr(topics[0], "hex") else str(topics[0])
        topic0 = topic0[2:] if topic0.startswith("0x") else topic0
        if topic0 != TRANSFER_TOPIC_NO0X:
            continue
        # topic2 is 'to' padded
        topic2 = topics[2].hex() if hasattr(topics[2], "hex") else str(topics[2])
        topic2 = topic2[2:] if topic2.startswith("0x") else topic2
        if topic2.endswith(feemanager_pad):
            # found authoritative fee transfer to FeeManager
            token_addr = log.get("address")
            data_field = log.get("data")
            data_hex = data_field.hex() if hasattr(data_field, "hex") else str(data_field)
            data_hex = data_hex[2:] if data_hex.startswith("0x") else data_hex
            amount_raw = int(data_hex, 16) if data_hex else 0
            # determine decimals (use token metadata if possible; default to 6 for Tempo TIP-20)
            sym, dec = get_token_metadata(token_addr)
            dec = int(dec) if dec is not None else 6
            amount_decimal = amount_raw / (10 ** dec)
            return token_addr, amount_raw, amount_decimal
    return None, None, None

# ------------------------------
# Single-tx extraction
# ------------------------------
def extract_transaction_data(tx_hash, block_timestamp):
    tx_hash_prefixed = to_hex_prefixed(tx_hash)
    try:
        tx = rpc_retry(w3.eth.get_transaction, tx_hash)
        receipt = rpc_retry(w3.eth.get_transaction_receipt, tx_hash)
    except Exception as e:
        print(f"⚠️ Failed to fetch tx/receipt {tx_hash_prefixed}: {e}", flush=True)
        return None

    # robust tx extraction (prefer mapping .get())
    if hasattr(tx, "get"):
        tx_from = tx.get('from')
        tx_to = tx.get('to')
        tx_value = safe_int(tx.get('value', 0))
        tx_gas = safe_int(tx.get('gas', 0))
        tx_gas_price = safe_int(tx.get('gasPrice', 0))
        tx_nonce = safe_int(tx.get('nonce', 0))
        raw_input = tx.get('input', b'')
    else:
        tx_from = getattr(tx, 'from', None)
        tx_to = getattr(tx, 'to', None)
        tx_value = safe_int(getattr(tx, 'value', 0))
        tx_gas = safe_int(getattr(tx, 'gas', 0))
        tx_gas_price = safe_int(getattr(tx, 'gasPrice', 0))
        tx_nonce = safe_int(getattr(tx, 'nonce', 0))
        raw_input = getattr(tx, 'input', b'')

    # receipt-normalized values
    gas_used = safe_int(receipt.get('gasUsed', 0))
    effective_gas_price = safe_int(receipt.get('effectiveGasPrice', 0)) or tx_gas_price
    status = int(receipt.get('status', 0))
    logs_count = len(receipt.get('logs', []))
    contract_address = receipt.get('contractAddress')

    # normalize input hex (no 0x)
    input_hex = raw_hex_without_0x(raw_input)
    input_data = '0x' + input_hex if input_hex else '0x'
    input_length_bytes = len(input_hex) // 2

    # base row
    row = {
        'block_number': receipt.get('blockNumber'),
        'timestamp': block_timestamp,
        'datetime': datetime.fromtimestamp(block_timestamp, timezone.utc).isoformat(),
        'tx_hash': tx_hash_prefixed,
        'from_address': tx_from,
        'to_address': tx_to,
        'value': tx_value,
        'gas_limit': tx_gas,
        'gas_price': tx_gas_price,
        'gas_used': gas_used,
        'effective_gas_price': effective_gas_price,
        'nonce': tx_nonce,
        'status': status,
        'logs_count': logs_count,
        'contract_address': contract_address,
        'input_data': input_data,
        'input_length': input_length_bytes,
    }

    # receipt-provided fee fields (may be present)
    fee_token_raw = receipt.get('feeToken')
    fee_payer_raw = receipt.get('feePayer')

    fee_token_addr = to_hex_prefixed(fee_token_raw) if fee_token_raw else None
    fee_payer = to_hex_prefixed(fee_payer_raw) if fee_payer_raw else (tx_from if tx_from else None)

    # initialize all fee-related vars (consistent names for CSV)
    fee_token_symbol = None
    fee_token_decimals = 18
    fee_token_amount = None                     # canonical displayed amount (preferred onchain)
    fee_token_amount_estimated = None
    fee_token_amount_onchain_raw = None
    fee_token_amount_onchain = None
    fee_token_amount_validator = None
    fee_token_usd = None
    fee_source = None
    fee_anomaly = False

    # ---------- authoritative: try extracting Transfer -> FeeManager ----------
    token_addr_onchain, amt_raw, amt_decimal = extract_fee_from_receipt(receipt)
    if token_addr_onchain:
        # authoritative on-chain fee found
        fee_token_addr = to_hex_prefixed(token_addr_onchain)
        fee_token_amount_onchain_raw = int(amt_raw)
        fee_token_amount_onchain = float(amt_decimal)
        fee_token_amount = fee_token_amount_onchain
        fee_source = "onchain"

        # metadata (decimals / symbol)
        sym, dec = get_token_metadata(fee_token_addr)
        fee_token_symbol = sym
        fee_token_decimals = int(dec) if dec is not None else 6

        # validator receives amount after swap rate (9970 / 10000)
        validator_raw = (fee_token_amount_onchain_raw * 9970) // 10000
        fee_token_amount_validator = validator_raw / (10 ** fee_token_decimals)

        # USD heuristics for stable tokens
        if fee_token_addr.lower() in KNOWN_TEMPO_STABLES or (fee_token_symbol and "USD" in str(fee_token_symbol).upper()):
            fee_token_usd = fee_token_amount

    else:
        # ---------- fallback: estimator using gasUsed * effectiveGasPrice ----------
        fee_source = "estimated"
        if fee_token_addr:
            sym, dec = get_token_metadata(fee_token_addr)
            fee_token_symbol = sym
            fee_token_decimals = int(dec) if dec is not None else 18
        else:
            fee_token_symbol = None
            fee_token_decimals = 18

        try:
            raw_amount = gas_used * effective_gas_price   # attodollars (10^-18)
            # convert to token units using token decimals (Tempo stablecoins often 6)
            fee_token_amount_estimated = raw_amount / (10 ** fee_token_decimals)
            fee_token_amount = fee_token_amount_estimated
        except Exception:
            fee_token_amount_estimated = None
            fee_token_amount = None

        # USD heuristics + sanity cap
        if fee_token_addr and (fee_token_addr.lower() in KNOWN_TEMPO_STABLES or (fee_token_symbol and "USD" in str(fee_token_symbol).upper())):
            if fee_token_amount is not None and 0 <= fee_token_amount <= MAX_REASONABLE_FEE_USD:
                fee_token_usd = fee_token_amount
            else:
                fee_anomaly = True
                fee_token_usd = None
        else:
            fee_token_usd = None

    # final row update: consistent columns
    row.update({
        'fee_token_addr': fee_token_addr,
        'fee_payer': fee_payer,
        'fee_token_symbol': fee_token_symbol,
        'fee_token_decimals': fee_token_decimals,
        'fee_token_amount': fee_token_amount,
        'fee_token_usd': fee_token_usd,
        'fee_source': fee_source,
        'fee_anomaly': fee_anomaly,
        'fee_token_amount_by_decimals': fee_token_amount,               # legacy alias
        'fee_token_amount_onchain_raw': fee_token_amount_onchain_raw,
        'fee_token_amount_onchain': fee_token_amount_onchain,
        'fee_token_amount_validator': fee_token_amount_validator,
        'fee_token_amount_estimated': fee_token_amount_estimated,
    })

    return row

# ------------------------------
# Chunked collection driver
# ------------------------------
def collect_transactions(num_blocks=NUM_BLOCKS, chunk_size=CHUNK_SIZE):
    latest_block = w3.eth.block_number
    start_block = max(0, latest_block - num_blocks + 1)
    end_block = latest_block

    print(f"\nScanning blocks: {start_block:,} → {end_block:,} (count={num_blocks:,})")
    print(f"Chunk size: {chunk_size:,} blocks")
    print(f"Output CSV: {OUTPUT_FILE}\n")

    # load processed tx set for dedupe (fast)
    processed_tx = set()
    if os.path.exists(OUTPUT_FILE):
        try:
            df_prev = pd.read_csv(OUTPUT_FILE, usecols=["tx_hash"])
            processed_tx = set(df_prev["tx_hash"].astype(str).tolist())
            print(f"Loaded {len(processed_tx):,} previously collected tx hashes")
        except Exception:
            processed_tx = set()

    # resume point
    resume_from = start_block
    if os.path.exists(LAST_BLOCK_FILE):
        try:
            with open(LAST_BLOCK_FILE, "r") as f:
                last_done = int(f.read().strip())
            if last_done >= start_block:
                resume_from = last_done + 1
                print(f"Resuming from checkpoint block {last_done:,} -> starting at {resume_from:,}")
        except Exception:
            pass

    overall_seen = 0
    overall_written = 0

    for chunk_start in range(resume_from, end_block + 1, chunk_size):
        chunk_end = min(end_block, chunk_start + chunk_size - 1)
        print(f"\n=== Processing chunk {chunk_start:,} → {chunk_end:,} ===", flush=True)

        chunk_seen = 0
        chunk_written = 0
        consecutive_block_failures = 0

        for block_num in range(chunk_start, chunk_end + 1):
            if (block_num - chunk_start) % BLOCK_LOG_INTERVAL == 0:
                print(f"  Fetching block {block_num:,} ... ", end="", flush=True)
            try:
                block = rpc_retry(w3.eth.get_block, block_num, False)
            except Exception as e:
                consecutive_block_failures += 1
                print(f"\n  ❌ Block fetch failed {block_num:,}: {e}", flush=True)
                if consecutive_block_failures >= MAX_CONSECUTIVE_BLOCK_FAILURES:
                    print(f"  ❌ Too many consecutive block failures ({consecutive_block_failures}), aborting chunk.", flush=True)
                    break
                continue

            consecutive_block_failures = 0
            if (block_num - chunk_start) % BLOCK_LOG_INTERVAL == 0:
                print("OK", flush=True)

            tx_hashes = block.get('transactions', [])
            if not tx_hashes:
                # checkpoint empty block
                with open(LAST_BLOCK_FILE, "w") as f:
                    f.write(str(block_num))
                continue

            for idx, tx_hash in enumerate(tx_hashes, start=1):
                overall_seen += 1
                chunk_seen += 1
                if idx % TX_LOG_STEP == 1:
                    print(f"    block {block_num:,} — processing tx #{idx} -> {to_hex_prefixed(tx_hash)[:18]} ...", flush=True)

                tx_row = extract_transaction_data(tx_hash, block.get('timestamp'))
                if tx_row is None:
                    continue

                flags = classify_transaction_type(tx_row)
                tx_row.update(flags)

                tx_hash_str = tx_row.get('tx_hash')
                if tx_hash_str in processed_tx:
                    continue

                # append row atomically
                try:
                    df_row = pd.DataFrame([tx_row])
                    write_header = not os.path.exists(OUTPUT_FILE)
                    df_row.to_csv(OUTPUT_FILE, mode="a", header=write_header, index=False)
                    processed_tx.add(tx_hash_str)
                    overall_written += 1
                    chunk_written += 1
                except Exception as e:
                    print(f"\n  ❌ Failed to write tx {tx_hash_str} to CSV: {e}", flush=True)
                    continue

            # block done: checkpoint
            try:
                with open(LAST_BLOCK_FILE, "w") as f:
                    f.write(str(block_num))
            except Exception:
                pass

        print(f"\nChunk summary ({chunk_start:,}->{chunk_end:,}): seen={chunk_seen:,}, written={chunk_written:,}", flush=True)

    # final summary
    print("\n=== COLLECTION COMPLETE ===")
    print(f"Overall txs seen: {overall_seen:,}")
    print(f"Overall txs written: {overall_written:,}")
    if os.path.exists(OUTPUT_FILE):
        try:
            df_final = pd.read_csv(OUTPUT_FILE)
            print(f"CSV rows (final): {len(df_final):,}")
            if 'fee_token_usd' in df_final.columns and df_final['fee_token_usd'].notna().any():
                mean_fee = df_final['fee_token_usd'].dropna().astype(float).mean()
                print(f"Avg fee (USD) [valid rows]: {mean_fee:.6f}")
        except Exception:
            pass

# ------------------------------
# CLI entrypoint
# ------------------------------
if __name__ == "__main__":
    try:
        collect_transactions(NUM_BLOCKS, CHUNK_SIZE)
    except KeyboardInterrupt:
        print("\nInterrupted. Exiting.")
    except Exception:
        traceback.print_exc()
        sys.exit(1)
