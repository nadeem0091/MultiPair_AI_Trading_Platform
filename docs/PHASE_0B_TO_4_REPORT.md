# Phases 0-B to 4 Report: Data, Validation, AI, Risk, Operations

**Date:** 2026-11-17 · **Code commits:** `413f5fc`, `2e50f01` · **Data:** FTMO-Demo history, UTC, closed bars only
**Development period:** 2010-01-04 → 2026-04-30 · **Holdout (2026-05-01 →): not used.** The ledger tags holdout rows as `period = holdout`, and every study filters to `period = 'dev'`. `holdout_window()` has never been called, so `database/research/holdout_access.jsonl` does not exist.

> **Status of the numbers.** Sections 2–5 currently show the **8-pair preview**: EURUSD, GBPUSD, USDCHF, USDJPY, USDCAD, AUDUSD, AUDCAD and AUDCHF, about 4.1 M non-overlapping candidate trades. The 28-pair run is waiting on the history download. When it finishes, this file is updated and the preview JSONs (`reports/*_preview8.json`) are kept for comparison.

## 1. Bottom line (honest)

**No strategy has a robust edge after costs on 16 years of data.**

- **Promotion gate:** all 120 strategy × timeframe units are **REJECT**, under both the EA exit policy and the fixed exit policy.
- **Best unit:** −0.024 R per trade after costs (S24_G04 on M15), with a 90% CI that is entirely negative.
- **Gross expectancy:** every family is at or below zero *before* costs. Costs then add about 0.10 R (H1) and 0.22 R (M15).
- **Old top performers:** the cells the old Phase 4 audit picked from about 2 weeks of data (trust weight 2.0–2.9, win rate 67–100%) lose money over the full development period. They return −0.08 to −0.36 R per trade, and every 90% CI is below zero.
- **Exits, weights and regimes:** none of these makes a negative strategy positive.
  - Module 11 exits differ by at most ±0.02 R.
  - Module 8 Bayesian weights correctly allocate almost nothing.
  - Module 10 regimes are all negative.
- **Module 9 meta-labelling** is the only positive signal: about +0.04 R on about 1% of candidates. It is **not** a validated edge; see §4.2.

What this means for live trading: the platform's current signals should not be traded with real money. The safety work (0-A, Phase 3, Phase 4) is still valuable, because it stops the platform from losing money *faster* than its strategies do. But it does not create an edge.

## 2. Before / after on identical data

### 2.1 Selection method: old trust weight vs new promotion gate

The old method ranked cells by win rate and profit factor over about 2 weeks, giving 3–7 trades per cell. The new method uses a walk-forward out-of-sample test from 2015-01 (after the first 30% of time), DSR with the real number of trials, PBO, bootstrap CI and a Monte Carlo breach test. The data is the same for both: the FTMO_2STEP_USD cost profile and the EA exit policy.

| Old top-25 cell (8-pair subset) | Old trades | Old win % | Old PF | Old weight | Dev trades | Dev net R | 90% CI |
|---|---|---|---|---|---|---|---|
| S49_C19 AUDUSD M15 | 3 | 100.0 | 8.83 | 2.00 | 2,194 | −0.243 | [−0.285, −0.202] |
| S51_I02 USDCHF M15 | 7 | 85.7 | 16.72 | 2.86 | 8,828 | −0.185 | [−0.205, −0.164] |
| S45_C15 GBPUSD M15 | 5 | 80.0 | 9.50 | 2.80 | 10,562 | −0.169 | [−0.186, −0.148] |
| S45_C15 EURUSD H1 | 4 | 75.0 | 8.94 | 2.55 | 2,548 | −0.088 | [−0.124, −0.060] |
| S35_V06 GBPUSD H1 | 4 | 75.0 | 7.34 | 2.75 | 1,218 | −0.081 | [−0.138, −0.022] |
| S30_V01 GBPUSD M15 | 4 | 75.0 | 7.31 | 2.75 | 2,906 | −0.114 | [−0.147, −0.079] |
| S31_V02 GBPUSD M15 | 6 | 66.7 | 4.67 | 2.67 | 5,759 | −0.361 | [−0.397, −0.325] |
| S46_C01 EURUSD H1 | 3 | 66.7 | 5.87 | 2.47 | 2,436 | −0.225 | [−0.275, −0.187] |
| S54_I05 USDJPY M15 | 3 | 66.7 | 5.60 | 2.00 | 3,857 | −0.261 | [−0.308, −0.221] |
| S30_V01 USDCHF M15 | 3 | 66.7 | 5.72 | 2.67 | 2,744 | −0.143 | [−0.170, −0.112] |

The other 15 old cells are either on pairs outside the preview or are AI-synthesised strategies (S61_AI_*), which the ledger does not reproduce.

**Promotion gate results:**

| | EA exits | Fixed 1:3 exits |
|---|---|---|
| Units (strategy × TF, pooled over pairs) | 120 | 120 |
| PASS / WATCH / REJECT | 0 / 0 / **120** | 0 / 0 / **120** |
| Units with OOS expectancy > 0 | 0 | 0 |
| Units with 90% CI lower bound > 0 | 0 | 0 |
| Median net expectancy | −0.147 R | −0.145 R |
| Best unit | S24_G04 M15 −0.024 R [−0.043, −0.006] | S24_G04 H1 −0.022 R [−0.061, +0.017] |
| Highest DSR | ≈ 1e-24 | ≈ 6e-17 |
| Median P(breach in 30 days) at 0.5% risk per trade | 0.72 | 0.78 |
| Trials counted for DSR | 6,371 (cells in this run + 5,411 earlier platform searches) | same |

PBO is 0.0 because the *ranking* of units is stable from one period to the next: the least-bad units stay least bad. That does not mean they are profitable.

**By family (EA exits, mean of unit expectancy / best unit):**

| Family | Units | Mean net R | Best unit |
|---|---|---|---|
| G1 MEGAMATRIX | 40 | −0.150 | −0.053 |
| G2 GANN / time cycle | 18 | −0.095 | −0.024 |
| G3 VSA / Wyckoff | 20 | −0.183 | −0.075 |
| G4 Candlestick | 20 | −0.238 | −0.101 |
| G5 ICT / SMC | 16 | −0.187 | −0.081 |
| G6 Core breakout | 6 | −0.117 | −0.047 |

### 2.2 Gross edge vs cost

| TF | Gross R per trade | Cost R per trade | Net R per trade |
|---|---|---|---|
| H1 | −0.015 | 0.10 | −0.118 |
| M15 | −0.042 | 0.22 | −0.257 |

**Exits:** TP 11.5%, SL about 55%, time exit about 34%. Same-bar SL/TP ties occur in 0.23–0.27% of trades; they are resolved as SL when there is no M1 data.

**The old simulator understated costs.** It assumed a commission of 3.50 USD per lot round-turn; the measured FTMO figure is **5.00 USD**. It also ignored spread at entry, rollover widening and swaps. On M15, with tight stops, cost alone is about a fifth of the risk unit.

### 2.3 Data and time fixes that changed the numbers
- **Server time → UTC uses the NY_CLOSE rule.** The live platform labels bars in server time. Session features such as `f_hour` were therefore shifted by 2–3 hours, and the shift changed twice a year.
- **Live features can use the still-forming bar.** Behind flag `data_closed_bars_only` (OFF), the fix is to evaluate closed bars only.
- **Epoch conversion bug, found and fixed during this phase.** pandas 3 stores datetimes in microseconds, so `astype(int64) // 10**9` produced epochs 1000× too small. All code now uses `to_epoch_seconds()`, which has a test covering ns, us, ms and s. Results from before this fix were discarded, and the ledger was rebuilt from scratch.

## 3. Phase 1: validation stack

The methods are implemented and unit-tested: purged walk-forward, CPCV, PSR/DSR, PBO (CSCV), block bootstrap, Monte Carlo breach, and the promotion gate. Results are in §2.1 and `reports/phase1_promotion_report.json`.

**Shadow logging** (`shadow_signal_logging`) and **Module 7 position aggregation** (`module7_position_aggregation`) are built but the flags are OFF.

## 4. Phase 2: AI modules (8-pair preview, walk-forward OOS)

### 4.1 Module 8: Bayesian strategy weights
Refit every 180 days and applied to the next window.

| Weighting | OOS trades with weight > 0 | Net R per trade |
|---|---|---|
| Equal weight (everything) | 3,633,150 | −0.217 |
| Legacy TP-rate rule (max weight 2.49×) | 28,405 | −0.072 |
| Bayesian 10th-percentile posterior (max 1.12×) | **103** (2 cells) | −0.081 |

The Bayesian rule behaves as designed. When no cell's lower bound is positive, it switches almost everything off.

### 4.2 Module 9: meta-labelling
HGB champion, 4 purged walk-forward folds, 600k-trade sample.

| | Value |
|---|---|
| All candidates | −0.220 R |
| Taken by the model (take rate about 1%) | **+0.044 R** (mean of 4 folds) |
| Per fold | +0.168, **−0.112**, +0.110, +0.009 |
| Brier vs base rate | −0.002 (small improvement) |
| ECE | 0.007 (well calibrated) |
| AUC | 0.55–0.56 |
| Stable features | `sl_atr`, `f_atr_pct`, `f_ema50_dist`, `f_hour`, `f_atr_rank` |

The GBM legacy family gives similar numbers (+0.045 R at a 0.58% take rate).

**Why this is not an edge yet:**
1. One of 4 folds is clearly negative.
2. There are only about 1,000 trades per fold.
3. The strongest feature is the stop width relative to ATR. A wide stop means lower cost in R. So the model may simply be a cost filter.

#### 4.2a Robustness check (`research/module9_robustness.py`, `reports/module9_robustness_preview8.json`)
Same sample and folds as above. The baselines take the same share of trades as the model in each fold, using thresholds fitted on the training fold only.

| Fold (test window) | All | Model | Widest stop in pips | Widest stop vs ATR | Random | Model, excl. wide-pip trades |
|---|---|---|---|---|---|---|
| 0 (2015-01 → 2017-11) | −0.228 | **+0.168** [+0.078, +0.262] | −0.161 | −0.023 | −0.226 | +0.161 |
| 1 (2017-11 → 2020-09) | −0.224 | **−0.112** [−0.174, −0.049] | −0.152 | −0.071 | −0.225 | −0.096 |
| 2 (2020-09 → 2023-07) | −0.215 | **+0.110** [−0.038, +0.289] | +0.002 | −0.028 | −0.210 | +0.081 |
| 3 (2023-07 → 2026-04) | −0.212 | **+0.009** [−0.073, +0.099] | −0.027 | −0.024 | −0.208 | −0.074 |

Net R per trade; brackets are 90% block-bootstrap CIs.

**What it shows:**
- **The model is more than a cost filter.** Cost on the model's trades is 0.03–0.05 R, against about 0.18 R for all trades. But simple wide-stop filters at the same take rate, which are just as cheap, are negative in every fold. The model beats them in 3 of 4 folds.
- **It is not a robust edge.**
  - Only 1 of 4 folds has a CI lower bound above zero.
  - Fold 1 is clearly negative.
  - In the most recent fold, the model is flat, and negative once wide-stop trades are excluded.
  - About half of the taken trades share a (symbol, bar) with another taken trade: for example, 580 unique bars for 1,116 trades in fold 0. The effective sample is therefore smaller than the trade count, and the CIs are optimistic.
- **Verdict:** WATCH-level research lead, not deployable. The next test is the 28-pair run under the full promotion gate.

**A leak found and fixed during this check.** The first draft used *realised* Cost_R as a baseline filter, and that "filter" showed +0.28 to +0.47 R. Realised cost includes stop-exit slippage and swap nights, which depend on how the trade ends, so filtering on it is look-ahead. The baseline now uses the ex-ante stop width only, and the module docstring warns against using realised cost. The meta-labeller's own features never included realised cost.

### 4.3 Module 10: regimes
Later half of the development period, from 2018-04.

| Regime | Trades | Net R |
|---|---|---|
| RANGE | 234,827 | −0.197 |
| TREND_STABLE | 38,038 | −0.169 |
| TREND_EXHAUSTING | 33,028 | −0.179 |
| HIGH_VOL_SHOCK | 10,100 | −0.072 |
| BREAKOUT_FORMING | 4,007 | −0.185 |

Unweighted −0.188 R; with the regime risk multiplier −0.191 R. **No benefit.**

## 5. Phase 4: Module 11 exits
Identical entries, later half of the development period, change vs the fixed 1:3 exit with a 90% CI.

| Policy | Net R | vs baseline | 90% CI |
|---|---|---|---|
| FIXED_RR3 (baseline) | −0.194 | 0 | – |
| FIXED_RR2 | −0.194 | +0.001 | [−0.001, +0.003] |
| FIXED_RR1.5 | −0.193 | +0.001 | [−0.001, +0.004] |
| BE_ONLY | −0.193 | +0.001 | [−0.001, +0.003] |
| PARTIAL_ONLY | −0.195 | −0.001 | [−0.003, +0.000] |
| EA_BE_PARTIAL (current EA) | −0.194 | +0.000 | [−0.002, +0.003] |
| TRAIL_1.0R | −0.195 | −0.001 | [−0.004, +0.002] |
| TRAIL_1.5R | −0.200 | −0.006 | [−0.009, −0.003] |
| **TIME_8** | **−0.183** | **+0.011** | [+0.008, +0.014] |
| TIME_16 | −0.190 | +0.005 | [+0.002, +0.007] |

The EA's +1R break-even and +1.5R partial-close management is worth about **0.000 R**. A shorter holding time helps slightly, but no exit policy makes any family positive.

**Module 12 drift monitor:** built and tested. It only has something to monitor once a strategy passes the gate.

## 6. Phase 3: risk & execution (built, tested, not yet live)
- **Portfolio ES and stress tests:** `risk_engine/portfolio_expected_shortfall.py`.
- **Position sizer and account policies:** `risk_engine/position_sizer.py` and `config/account_policies/`.
  - **Profile A, retail small:** `retail_small.yaml`.
  - **Profile B, FTMO:** `ftmo_2step_challenge.yaml`, `ftmo_2step_verification.yaml`, `ftmo_funded_standard.yaml` and `ftmo_funded_swing.yaml`. They share `_ftmo_common.yaml`.
  - The FTMO rules were checked on ftmo.com on 2026-11-17.
- **MT5 adapter:** typed errors, timeouts, retries only on transient retcodes, startup reconciliation, execution-quality monitor.
- **Kill switch:** GUI button (flag ON) + `KILL_SWITCH.json`. The EA side needs **v9.70**, which is compiled but **not deployed**; the terminal runs v9.60.

## 7. Tests and quality
- 121 tests pass (`python -m pytest`), including:
  - a golden-hash regression test;
  - chaos tests (corrupt JSON, duplicate signal, kill mid-order);
  - a proof that the vectorised engine is bar-by-bar identical to `engine_60`.
- `ruff check` is clean on all new and changed files. Older files still have lint issues and were left untouched.

## 8. Known limitations
1. **Libraries not installed:** LightGBM, CatBoost, SHAP and hmmlearn. Module 9 uses sklearn HGB and GBM, and Module 10 uses a GMM forward filter instead of a full HMM.
2. **No news calendar.** The FTMO Standard funded news rule is not enforced in code.
3. **M1 tie-break:** the ledger was built before M1 history was available, so same-bar ties (about 0.25% of trades) count as SL. This is conservative.
4. **Live risk fixes not wired in yet:** the Python-side risk fixes (audit R-1 to R-3) exist in `position_sizer.py` but are not wired into the live loop. The EA v9.60 floors are the active backstop.
5. **Live database not migrated to UTC:** the research lake is UTC.
6. **EA v9.70 is not deployed.**
7. **Other bots share the account.** The FTMO account also runs non-AI bots (magic 903xxx/907xxx). Their losses count toward the same FTMO daily floor; most of the 2026-11-16 drawdown (4.69% of 5%) came from them. The AI EA's floor can block AI entries but cannot stop other EAs.
8. **Single broker:** results use FTMO-Demo prices and costs; retail profiles are unverified.

## 9. Next 3 things
1. **Do not trade these signals live.** Set the platform to SHADOW (`shadow_signal_logging` ON) and leave it there. Separately, review the non-AI bots on the FTMO account, because they caused the near-breach.
2. **Validate the one lead properly.** Module 9 beats cost-matched filters in 3 of 4 folds but fades in the latest fold (§4.2a). Re-run it on all 28 pairs with de-duplicated (symbol, bar) trades, then require a PASS from the promotion gate on development data. Only after that, open the holdout **once** for the final yes/no.
3. **Research new edge sources rather than tuning these 60 rules.** Gross expectancy is ≤ 0 for every family, so exits, weights and regimes cannot fix them. Candidates:
   - fewer, longer-horizon trades (H4/D1) where costs are a smaller share of risk;
   - carry/swap-aware FX;
   - cross-sectional currency momentum.

   Each one starts at BACKTEST in `config/deployment_ladder.yaml`.
