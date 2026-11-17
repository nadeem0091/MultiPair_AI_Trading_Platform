# Phases 0-B to 4 Report: Data, Validation, AI, Risk, Operations

**Date:** 2026-11-17 · **Data:** FTMO-Demo history 2010 → now, 28 FX pairs, M15 + H1, UTC, closed bars only
**Development period:** 2010-01-04 → 2026-04-30 · **Holdout (2026-05-01 →): not used.** The ledger tags holdout rows as `period = holdout`, and every study filters to `period = 'dev'`. `holdout_window()` has never been called (`database/research/holdout_access.jsonl` does not exist).
**Ledger:** 25.4 M candidate trades (all 60 rules × 28 pairs × 2 TFs); 13.5 M non-overlapping trades (EA exits). The 8-pair preview is kept in `reports/*_preview8.json`.

## 1. Bottom line

**No strategy has a robust edge after costs on 16 years of data, 28 pairs.**

- **Promotion gate:** all 120 strategy × timeframe units are **REJECT** under both the EA and the fixed exit policy.
  - The best unit returns −0.037 R per trade (S24_G04 M15, 90% CI [−0.050, −0.024]); the median unit returns −0.168 R.
- **Gross expectancy:** every family is negative *before* costs, from −0.024 R (G2) to −0.071 R (G4). Costs then add 0.11 R on H1 and 0.25 R on M15.
- **Old top performers:** the 33 cells the old Phase 4 audit picked from about 2 weeks of data (win rate 67–100%, trust weight 2.0–2.9) all lose over the development period.
  - Their net expectancy ranges from −0.058 to −0.519 R per trade.
  - 32 of the 33 have a 90% CI entirely below zero; the 33rd (S09 EURCHF H1) has a CI that touches zero, but its mean is −0.108 R.
- **AI modules:**
  - Module 8 Bayesian weights are the only positive figure: +0.030 R on 1,120 OOS trades. This is not significant (§4.1).
  - Module 9 meta-labelling has 0 of 4 folds with a CI above zero.
  - Module 10 regimes are all negative.
  - Module 11 exits move results by at most +0.014 R.

## 2. Before / after on identical data

### 2.1 Old trust weight vs new promotion gate (EA exits, FTMO costs)

| Old top cell | Old trades | Old win % | Old PF | Old weight | Dev trades | Dev net R | 90% CI |
|---|---|---|---|---|---|---|---|
| S46_C01 CHFJPY H1 | 4 | 100.0 | 11.60 | 2.80 | 1,830 | −0.338 | [−0.395, −0.294] |
| S49_C19 AUDUSD M15 | 3 | 100.0 | 8.83 | 2.00 | 2,194 | −0.243 | [−0.285, −0.202] |
| S46_C01 NZDCHF H1 | 3 | 100.0 | 8.43 | 2.80 | 1,896 | −0.468 | [−0.530, −0.409] |
| S09 EURCHF H1 | 3 | 100.0 | 5.79 | 2.50 | 1,911 | −0.108 | [−0.193, +0.006] |
| S51_I02 USDCHF M15 | 7 | 85.7 | 16.72 | 2.86 | 8,828 | −0.185 | [−0.205, −0.164] |
| S04 CHFJPY M15 | 5 | 80.0 | 9.32 | 2.60 | 13,777 | −0.448 | [−0.477, −0.415] |
| S45_C15 GBPUSD M15 | 5 | 80.0 | 9.50 | 2.80 | 10,562 | −0.169 | [−0.186, −0.148] |
| S08 CHFJPY M15 | 7 | 71.4 | 5.59 | 2.51 | 20,072 | −0.439 | [−0.467, −0.409] |
| S18 NZDCAD M15 | 6 | 66.7 | 4.58 | 2.47 | 15,217 | −0.519 | [−0.549, −0.491] |
| S44_C17 EURJPY H1 (best) | 3 | 66.7 | 5.80 | 2.47 | 2,505 | −0.058 | [−0.090, −0.020] |

The full list of 33 cells is in `reports/phase1_promotion_report.json → old_method_top25_on_dev`. The two AI-synthesised cells (S61_AI_*) are not reproducible from the ledger.

| Promotion gate | EA exits | Fixed 1:3 exits |
|---|---|---|
| Non-overlapping dev trades | 13,522,033 | 12,873,323 |
| PASS / WATCH / REJECT | 0 / 0 / **120** | 0 / 0 / **120** |
| Units with OOS expectancy > 0 | 0 | 0 |
| Median unit | −0.168 R | −0.170 R |
| Best unit | S24_G04 M15 −0.037 R [−0.050, −0.024] | S24_G04 M15 −0.039 R [−0.051, −0.024] |
| OOS start | 2015-06-14 | 2015-06-10 |
| Trials counted for DSR | 8,771 | 8,771 |
| PBO | 0.0 | 0.0 |

PBO 0.0 means the *ranking* of units is stable over time: the least-bad units stay least bad. It does not mean they are profitable.

**By family (EA exits):**

| Family | Units | Mean net R | Best unit | Mean gross R (all candidates) |
|---|---|---|---|---|
| G1 MEGAMATRIX | 40 | −0.179 | −0.060 | −0.049 |
| G2 GANN / time cycle | 18 | −0.110 | −0.037 | −0.024 |
| G3 VSA / Wyckoff | 20 | −0.200 | −0.101 | −0.038 |
| G4 Candlestick | 20 | −0.266 | −0.125 | −0.071 |
| G5 ICT / SMC | 16 | −0.212 | −0.099 | −0.052 |
| G6 Core breakout | 6 | −0.143 | −0.055 | −0.032 |

### 2.2 Gross edge vs cost (all dev candidates, fixed exits)

| TF | Candidates | Gross R | Cost R | Net R | TP exits | SL exits | Same-bar ties |
|---|---|---|---|---|---|---|---|
| H1 | 4.48 M | −0.023 | 0.114 | −0.137 | 11.1% | 54.7% | 0.22% |
| M15 | 20.04 M | −0.054 | 0.252 | −0.306 | 10.9% | 54.1% | 0.28% |

**The old simulator understated costs.** It assumed a commission of 3.50 USD per lot round-turn; the measured FTMO figure is **5.00 USD**. It also ignored entry spread, rollover widening and swap.

### 2.3 Data and time fixes that changed the numbers
- **Server time → UTC uses the NY_CLOSE rule.** Session features used to be shifted by 2–3 hours.
- **The live engine used to read the still-forming candle.** Flag `data_closed_bars_only` fixes this and is now ON.
- **pandas 3 microsecond epochs:** the old conversion gave epochs 1000× too small. All code now uses `to_epoch_seconds()`, and results from before the fix were discarded.
- **Live stale-candle bug (found 2026-11-17):** the live scan never refreshed candles. Orders were built on bars about 19 h old. The autopilot and scan now refresh closed candles first, and stale signals are refused.

## 3. Phase 1: validation stack
- Purged walk-forward, CPCV, PSR/DSR, PBO, block bootstrap, Monte Carlo breach and the promotion gate are implemented and tested. Results are in §2.1.
- At 0.5% risk per trade, the median unit has P(breach within 30 days) = 1.0.

## 4. Phase 2: AI modules (28 pairs, walk-forward OOS)

### 4.1 Module 8: Bayesian strategy weights
Refit every 180 days and applied to the next window.

| Weighting | OOS trades with weight > 0 | Net R per trade |
|---|---|---|
| Equal weight | 12,242,914 | −0.261 |
| Legacy TP-rate rule (max weight 2.8×) | 142,206 | −0.096 |
| Bayesian 10th-percentile (11 cells, max 1.41×) | **1,120** | **+0.030** |

This is the only positive figure in the study, but it is not evidence of an edge. With about 1,100 trades and a per-trade standard deviation of about 1.2 R, the standard error is about 0.035 R, so +0.030 R is within noise. Its main value is that the Bayesian rule switches off almost everything, where the legacy rule allocated 142k losing trades at up to 2.8×.

### 4.2 Module 9: meta-labelling
HGB, 600k sample, 4 purged folds; LightGBM is now available, see §8.

| | HGB | GBM |
|---|---|---|
| All candidates | −0.253 R | −0.256 R |
| Taken (take rate about 0.7%) | +0.008 R | −0.030 R |
| Per fold, taken | +0.080, −0.114, +0.056, +0.008 | −0.049, −0.094, +0.058, −0.033 |
| AUC | 0.556–0.569 | 0.551–0.570 |
| ECE | 0.008 | 0.011 |

**Robustness check** (`reports/module9_robustness.json`): HGB vs same-take-rate filters, thresholds fitted on the training fold only.

| Fold | All | Model [90% CI] | Widest stop (pips) | Widest stop (ATR) | Random | Model excl. wide-pip |
|---|---|---|---|---|---|---|
| 2015-06 → 2018-02 | −0.268 | +0.067 [−0.007, +0.163] | −0.109 | −0.070 | −0.271 | +0.114 |
| 2018-02 → 2020-12 | −0.255 | −0.133 [−0.209, −0.056] | −0.188 | −0.058 | −0.258 | −0.098 |
| 2020-12 → 2023-08 | −0.201 | +0.016 [−0.081, +0.104] | −0.085 | −0.018 | −0.208 | +0.036 |
| 2023-08 → 2026-04 | −0.287 | −0.006 [−0.063, +0.049] | −0.109 | −0.053 | −0.292 | −0.016 |

- **The model filters better than cost-matched rules.** It is above both wide-stop filters in 3 of 4 folds, and far above random in every fold.
- **It is not an edge:** 0 of 4 folds have a CI above zero. The 8-pair preview looked better (1 of 4), and that did not hold on 28 pairs.
- **Verdict: REJECT as a standalone edge.** It is still useful as a loss-reducing filter.
- **A leak was found and fixed in this check:** realised Cost_R depends on the trade's outcome, so it must never be used as a filter.

### 4.3 Module 10: regimes (from 2018-07)

| Regime | Trades | Net R |
|---|---|---|
| RANGE | 832,695 | −0.218 |
| TREND_STABLE | 131,121 | −0.174 |
| TREND_EXHAUSTING | 110,089 | −0.199 |
| HIGH_VOL_SHOCK | 33,302 | −0.092 |
| BREAKOUT_FORMING | 12,793 | −0.216 |

Unweighted −0.207 R; with the regime risk multiplier −0.211 R. **No benefit.**

## 5. Phase 4: Module 11 exits
Identical entries, from 2018-07, change vs the fixed 1:3 exit with a 90% CI.

| Policy | Net R | vs baseline | 90% CI |
|---|---|---|---|
| FIXED_RR3 (baseline) | −0.214 | 0 | – |
| FIXED_RR2 | −0.211 | +0.003 | [+0.002, +0.004] |
| FIXED_RR1.5 | −0.209 | +0.005 | [+0.004, +0.007] |
| BE_ONLY | −0.213 | +0.001 | [+0.000, +0.002] |
| PARTIAL_ONLY | −0.214 | +0.000 | [−0.001, +0.001] |
| EA_BE_PARTIAL (current EA) | −0.212 | +0.002 | [+0.000, +0.003] |
| TRAIL_1.0R | −0.218 | −0.004 | [−0.006, −0.003] |
| TRAIL_1.5R | −0.225 | −0.011 | [−0.012, −0.010] |
| **TIME_8** | **−0.200** | **+0.014** | [+0.012, +0.016] |
| TIME_16 | −0.206 | +0.008 | [+0.006, +0.009] |

Shorter holding helps slightly and consistently, but no exit makes the strategies positive. The EA optimizer only switches the exit policy when another policy beats the current one with non-overlapping CIs. Within the EA's choices (none, BE, partial, BE+partial) that has not happened.

## 6. Built after the research (live platform)
- **Autopilot:** one cycle per closed M15 candle: refresh → AI scan → publish fresh signals.
- **Multi-broker profiles:** one window, terminal and bridge folder per account, with an account-login guard.
- **EA Lab:** hourly read-only monitor of every MT5 terminal and EA, cross-EA analysis, and a daily Strategy Lab (1–2 strategies per day, gate-validated; PASS strategies trade).
- **EA self-improvement (v9.80):** the platform learns `AI_EA_Learned.mqh`, compiles it per terminal, deploys it, restarts the terminal and rolls back when needed. Deployed to 7 terminals with 0 errors.
- **Live position sizer:** audit R-1..R-3 fixed, with a circuit breaker.
- **News filter (±2 min), LightGBM and hmmlearn.**

Details are in `CHANGELOG.md`.

## 7. Tests and quality
- 160+ tests pass, including the golden-hash regression test, chaos tests, the proof that the vectorised engine matches the live one, and real MetaEditor compile / deploy / rollback tests.
- New and changed files are ruff-clean.

## 8. Known limitations
1. **Module 9 LightGBM was not in this research run:** the study process started before LightGBM was added. HGB and GBM results are above; the next run will include `lgbm`.
2. **CatBoost and SHAP are not installed.** Module 9 uses permutation importance.
3. **M1 tie-break:** the ledger was built without M1 tie resolution, so same-bar ties (0.22–0.28%) count as SL. This is conservative.
4. **The live DuckDB still stores server time.** The live path converts it explicitly to UTC.
5. **Other bots share the FTMO account.** The EA floor can block AI entries only; the sizer counts all positions' open risk.
6. **Single data source:** results use FTMO prices and costs.

## 9. Next 3 things
1. **Let the EA Lab collect evidence.** With only 6 AI trades so far, the EA optimizer keeps neutral rules; blocks and risk multipliers appear as trades accumulate.
2. **Use Module 9 as a loss filter, not as an edge.** Also consider TIME_8 exits (+0.014 R, consistent), and re-run the study with LightGBM.
3. **Look for edge outside these 60 rules.** Gross R is ≤ 0 for every family. Candidates: H4/D1 horizons, carry, and cross-sectional currency momentum. The Strategy Lab validates every new idea on the development data before it trades.
