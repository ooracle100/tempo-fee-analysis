# Tempo Testnet Fee Analysis

Analysis of 38,019 transactions on the Tempo testnet revealing a critical bug in fee interpretation that affects anyone analyzing Tempo data.

## Critical Discovery

Tempo's FeeManager contract routes **both gas fees AND liquidity/swap amounts** via `Transfer` logs. Any tool or analysis reading Transfer-to-FeeManager logs as "fees" will see values **1,000–1,000,000x higher** than actual gas costs.

**Correct fee formula:**
```
gas_fee = gasUsed × effectiveGasPrice / 10^18
```

**Wrong (but common) approach:** Reading `Transfer → FeeManager` log amounts as fees.

## Results

| Metric | Value |
|--------|-------|
| Transactions analyzed | 38,019 |
| Total gas fees | ~$232 USD-equivalent |
| Average fee per tx | $0.006 |
| Fee tokens validated | 4 (AlphaUSD, PathUSD, BetaUSD, ThetaUSD) |
| FeeManager bug | Transfer logs inflate fees by 1000x+ |

## Data Pipeline

```
tempo_collector.py     → Raw transaction collection (resumable, block-walking)
unify_by_txhash.py     → Deduplication of malformed CSV rows
repair_fees.py         → Re-fetch receipts, add authoritative gas fees
tempo_finalization_scripts.py → Final snapshot + chart generation
```

## Key Findings

1. **Fee target achieved:** ~$0.006 average confirms sub-cent targets
2. **Multi-token fees work:** All 4 stablecoins used for gas payment
3. **Activity is synthetic:** On-the-hour spikes, one wallet = 38% of all fees
4. **Approve waste:** High approve-to-transfer ratio suggests scripts not using infinite approvals

## Files

| File | Purpose |
|------|---------|
| `Analysis_Report.md` | Institutional-grade report with tables and findings |
| `Project_Guide.md` | 181-line complete project guide with data flow diagrams |
| `tempo_collector.py` | Block-walking transaction collector (resumable) |
| `repair_fees.py` | Receipt re-fetcher with gas-based fee calculation |
| `charts/` | Time-series, pie chart, top payer visualizations |

## Usage

```bash
python3 -m venv venv && source venv/bin/activate
pip install web3 pandas matplotlib python-dotenv

# Collect (resumable)
python3 tempo_collector.py

# Repair fees
python3 repair_fees.py

# Generate charts
python3 tempo_finalization_scripts.py
```

Requires `.env` with `TEMPO_RPC_URL`.

---

Built by [Marvin Ohanwe](https://github.com/ooracle100)
