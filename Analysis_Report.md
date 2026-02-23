# Tempo Testnet Fee Analysis: Institutional Insights

**Date:** February 18, 2026
**Dataset:** 38,019 transactions
**Status:** Final (Corrected)

## Executive Summary

This report analyzes gas fee activity on the Tempo testnet. Fees are **ultra-low** (sub-$1 per transaction, typically $0.0001–$0.02), consistent with Tempo's design for institutional-grade, low-cost settlement. Total gas fees across the entire dataset are ~$232 USD-equivalent. Activity is dominated by scripted/stress-test wallets and a small set of fee tokens.

**Critical Discovery:** Tempo's FeeManager contract routes both gas fees AND liquidity/swap amounts via `Transfer` logs. Any analysis using raw Transfer-to-FeeManager logs as "fees" will be inflated by orders of magnitude. The correct fee is: `gasUsed × effectiveGasPrice / 10^18`.

---

## 1. Key Findings

### Activity Spikes & Timing

Activity is bursty, consistent with scheduled stress-testing or batch scripts:

| Peak Hour (UTC) | Gas Fees (USD) | Tx Count | Avg Fee/Tx |
|:---|---:|---:|---:|
| Feb 10, 16:00 | $75.96 | 12,799 | $0.006 |
| Feb 13, 14:00 | $75.60 | 11,985 | $0.006 |
| Feb 13, 12:00 | $32.46 | 5,263 | $0.006 |

**Insight:** On-the-hour spikes suggest automated stress-testing. Average fee per tx is ~$0.006, confirming Tempo's sub-cent fee target.

### Fee Token Distribution

| Token | Total Gas Fees (USD) | Share |
|:---|---:|---:|
| AlphaUSD | $114.77 | 49.5% |
| PathUSD | $87.10 | 37.6% |
| BetaUSD | $15.44 | 6.7% |
| ThetaUSD | $14.96 | 6.5% |

**Insight:** AlphaUSD is the primary gas fee token, not PathUSD (which dominates as a liquidity token). Multi-token fee abstraction is working across all 4 stablecoins.

### Transaction Composition

| Selector | Count | Type |
|:---|---:|:---|
| (empty/fallback) | 14,210 | Simple transfers |
| `0xa9059cbb` | 8,007 | ERC20 `transfer` |
| `0x095ea7b3` | 2,199 | ERC20 `approve` |
| `0x84bb1e42` | 1,823 | `claim` |
| `0x775c300c` | 1,412 | Custom contract call |

**Insight:** High approve-to-transfer ratio (2,199 vs 8,007) suggests scripts are not using infinite approvals, wasting gas.

### Payer Concentration

One wallet (`0x5bc1...`) dominates with $88.47 in total gas fees — **38% of all fees**. The next largest payer is only $1.06. This extreme concentration confirms synthetic/test activity.

---

## 2. Critical Discovery: FeeManager Routing

During analysis, we discovered that Tempo's FeeManager contract handles **both**:

1. **Gas fees** — the actual cost of block space (sub-cent, `gasUsed × gasPrice`)
2. **Value routing** — liquidity deposits, swaps, and pool operations pass through FeeManager

Both appear as `Transfer` logs to the FeeManager address. **Any tool or analysis that reads Transfer-to-FeeManager logs as "fees" will see values 1,000–1,000,000x higher than actual gas costs.**

**For accurate fee analysis, always compute gas fees from `gasUsed × effectiveGasPrice / 10^18`. Do NOT use raw Transfer log amounts.**

---

## 3. Strategic Recommendations for Tempo

1. **Fee Target Achieved:** Average gas fee of ~$0.006 confirms sub-cent targets are met
2. **Approve Optimization:** Encourage infinite approvals or EIP-2612 permits in dApps to reduce unnecessary approve transactions
3. **Multi-Token Validation:** All 4 stablecoins are used for gas payment — fee abstraction works
4. **Explorer Clarification:** Tempo's block explorer labels both gas fees and routed liquidity as "Transaction Fee" — this may confuse analysts and institutional clients. Consider separating "Gas Fee" from "Routed Value"

---

## Artifacts

- **Dataset:** `data/tempo_transactions_final.snapshot.csv` (38,019 rows)
- **Charts:** `data/charts/` (time-series, pie, bar — all using corrected gas fees)
- **Caveats:** `fee_token_onchain` column in the CSV contains FeeManager-routed amounts (NOT gas fees). Use `gas_used × effective_gas_price / 10^18` for actual gas cost.
