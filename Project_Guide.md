# Tempo Testnet Fee Analysis — Complete Project Guide

## What This Project Is

You're analyzing fee data from **Tempo's testnet** — a Layer-2 blockchain. The goal is to extract every transaction, determine the exact fees paid, and surface insights that help:

1. **Tempo** understand if their fee system is production-ready
2. **Institutional clients** know how to use Tempo optimally (where value lies, where risks hide)

---

## How the Data Pipeline Works

```mermaid
graph TD
    A["1. Collect — tempo_collector.py"] -->|"writes"| B["tempo_transactions_raw.csv"]
    B -->|"CSV had broken rows"| C["2. Unify — unify_by_txhash.py"]
    C -->|"deduped by tx_hash"| D["tempo_transactions_raw.unified.csv"]
    D -->|"re-fetch receipts"| E["3. Repair — repair_fees.py"]
    E -->|"authoritative fees added"| F["tempo_transactions_repaired.csv"]
    F -->|"merge FeeManager data"| G["4. Finalize — tempo_finalization_scripts.py"]
    G --> H["tempo_transactions_final.snapshot.csv"]
    G --> I["Charts in data/charts/"]
    J["5. FeeManager — fetch_feemanager_views.py"] -->|"validator totals"| K["feemanager_views.csv"]
    K -->|"merged in step 4"| G
```

### Step-by-step explanation

| Step | Script | What it does | Output |
|------|--------|-------------|--------|
| **1. Collect** | `tempo_collector.py` | Connects to Tempo RPC, walks blocks, extracts transaction data (from/to/value/gas/fees/flags). Resumable via `last_block.chk`. | `data/tempo_transactions_raw.csv` |
| **2. Unify** | `unify_by_txhash.py` | The collector sometimes wrote rows with inconsistent column counts (due to commas in `input_data`). This script keeps the best row per `tx_hash`. | `data/tempo_transactions_raw.unified.csv` |
| **3. Repair** | `repair_fees.py` | For each tx, re-fetches the on-chain receipt. Looks for a `Transfer → FeeManager` log (authoritative fee). If not found, estimates fee from `gasUsed × effectiveGasPrice`. | `data/tempo_transactions_repaired.csv` |
| **4. Finalize** | `tempo_finalization_scripts.py` | Merges repaired data + FeeManager view data, produces the final snapshot and charts (time-series, pie, bar). | `data/tempo_transactions_final.snapshot.csv` + `data/charts/*.png` |
| **5. FeeManager** | `fetch_feemanager_views.py` | Calls FeeManager contract views (`collectedFees`, `getValidatorToken`, `getPool`) for each validator×token pair. Many calls revert — this is partial. | `data/feemanager_views.csv` |

---

## What Each Script Does (in plain language)

### Core Scripts (KEEP)

| Script | Purpose | When to use |
|--------|---------|-------------|
| `tempo_collector.py` | Walks Tempo blocks and saves transaction data | When collecting fresh data from scratch |
| `repair_fees.py` | Adds authoritative on-chain fees to each transaction | After collection, to get accurate fee amounts |
| `unify_by_txhash.py` | Deduplicates malformed CSV rows | Only if raw CSV has inconsistent column counts |
| `tempo_finalization_scripts.py` | Creates final snapshot + charts | Every time you want to (re)generate outputs |
| `fetch_feemanager_views.py` | Gets per-validator fee totals from FeeManager contract | When you need validator-level fee breakdowns |
| `diagnose_unexplained.py` | Investigates fee mismatches by re-checking receipt logs | When triaging why computed vs on-chain fees differ |
| `validate_data.py` | Quick data health check: row counts, fee coverage, anomalies | Sanity-checking any CSV at any stage |

### Analytics Scripts (in `scripts/`)

| Script | What it tells you |
|--------|-------------------|
| `fix_pie_labels.py` | Regenerates the pie chart with human-readable token names instead of raw addresses |
| `top_payers_detail.py` | For each top payer: tx count, most-used function selectors, contract vs EOA |
| `top_selectors.py` | Most common function selectors (what operations people run most) |
| `top_spike_hours.py` | The 3 busiest hours by total fees (identifies activity spikes) |
| `validator_distribution.py` | How fees are distributed across validators (concentration risk) |

---

## Data Files: What to Keep vs Archive

### Critical (DO NOT DELETE)

| File | Rows | Purpose |
|------|------|---------|
| `tempo_transactions_final.snapshot.csv` | 38,019 | **The main working dataset** — everything downstream reads this |
| `tempo_transactions_repaired.csv` | 38,019 | Repaired fees — input to finalization |
| `feemanager_views.csv` | 9,800 | Validator fee data (partial, many errors) |
| `data/charts/*` | 7 files | Generated charts (PNG + CSV) |

### Keep for Audit Trail

| File | Purpose |
|------|---------|
| `tempo_transactions_raw.unified.csv` | Intermediate: deduplicated raw data |
| `tempo_transactions_repaired.norm.csv` | Normalized variant of repaired data |
| `mismatch_*.csv` | Mismatch samples for transparency |
| `token_fee_summary.csv` | Aggregated fee totals by token |
| `top_payers_detail.csv`, `top_selectors.csv` | Analytics outputs |
| `feemanager_views_progress.json` | Resume marker for FeeManager fetcher |
| `validators.txt`, `tokens.txt` | Input lists for FeeManager fetcher |

### Archive (redundant/outdated)

| File | Why archive |
|------|------------|
| `tempo_transactions_raw.csv` | Replaced by unified + repaired versions |
| `tempo_transactions_raw.copy.csv` | Working copy, no longer needed |
| `tempo_transactions_raw1.csv` | Partial earlier extract |
| `tempo_transactions_raw.fixed_header.csv` | Intermediate repair artifact |
| `tempo_transactions_raw.normalized.csv` | Intermediate normalization artifact |
| `tempo_transactions_raw.snapshot.csv` | Superseded by final snapshot |
| `tempo_transactions_repaired.backup.csv` | Backup of repaired data |
| `tempo_transactions_repaired.norm.anomaly_fixed.csv` | Extra variant, not used downstream |
| `bad_lines.csv`, `bad_line_counts.txt` | Debugging artifacts from CSV repair |
| `unexplained_receipt_logs.csv` | Was empty (65 bytes = header only) |
| `data/tempo_finalization_scripts.py` | Duplicate of root script |

---

## Key Concepts Explained

### How Fees Work on Tempo

**The actual gas fee** for any transaction is:

```
gas_fee = gasUsed × effectiveGasPrice / 10^18
```

This gives the fee in token units (USD-equivalent, since all Tempo fee tokens are 6-decimal stablecoins). Typical fees are **$0.0001–$0.02** per transaction.

**CRITICAL WARNING — Transfer→FeeManager logs are NOT just fees:**

Tempo's FeeManager contract routes **both** gas fees AND liquidity/swap values. A `Transfer` log to FeeManager may contain:
- The gas fee (~$0.006) for a simple transfer
- The **entire deposit amount** (~$662,000) for an Add Liquidity / mint operation

Our `extract_fee_from_receipt()` in `repair_fees.py` captures the Transfer→FeeManager amount, which is correct for simple transactions but **massively inflated** for liquidity operations. The `fee_token_onchain` column in the CSV therefore contains a mix of actual gas fees and routed values.

**For chart generation and analysis, always use the gas-based formula above.** The `tempo_finalization_scripts.py` charts function has been updated to do this.

### FeeManager View Limitations

Most `eth_call` queries to the FeeManager revert with `execution reverted`. This means for many validator×token pairs we **cannot** get authoritative collected totals via view functions. Workaround: aggregate `Transfer` logs directly (log-based reconstruction).

---

## How to Reuse This for Future Projects

### Runbook: Collecting & Analyzing Blockchain Transaction Data

```bash
# 1. SETUP
python3 -m venv venv && source venv/bin/activate
pip install web3 pandas matplotlib python-dotenv

# 2. CONFIGURE (.env)
echo 'TEMPO_RPC_URL="https://your-rpc-endpoint"' > .env
echo 'NUM_BLOCKS=5000' >> .env

# 3. COLLECT (resumable — safe to Ctrl+C and restart)
python3 tempo_collector.py

# 4. VERIFY raw data
python3 validate_data.py

# 5. REPAIR FEES (re-fetches receipts, adds authoritative fees)
python3 repair_fees.py

# 6. FINALIZE + CHARTS
python3 tempo_finalization_scripts.py finalize-snapshot
python3 tempo_finalization_scripts.py charts --out-dir data/charts

# 7. DEEPER ANALYSIS
python3 scripts/fix_pie_labels.py           # named pie chart
python3 scripts/top_selectors.py            # function breakdown
python3 scripts/top_spike_hours.py          # busiest periods
python3 scripts/validator_distribution.py   # validator concentration
```

### Lessons for Next Time

1. **Never write raw blobs to CSV** — use NDJSON or Parquet, or base64-encode `input_data`
2. **Lock files during writes** — don't let multiple scripts write the same CSV simultaneously
3. **Validate after every step** — run a sanity check between each pipeline stage
4. **Small batches first** — collect 10 blocks and verify the full pipeline before 100k
5. **Use log-based fee reconstruction** — `Transfer` event logs are immutable and easier than calling view functions that may revert

---

## The `testnet-1/` Folder

This was an **earlier phase** of the project with different scripts. It has its own small dataset (~300 transactions), basic charts, and analysis scripts. The `tempo-series/` work supersedes it entirely, but `testnet-1/` can be kept as historical reference or archived.
