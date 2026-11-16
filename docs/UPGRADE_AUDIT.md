# UPGRADE AUDIT — MultiPair AI Trading Platform

**Date:** 2026-11-16 · **Scope:** every source file in `C:\MultiPair_AI_Trading_Platform` (6,315 lines of Python + MQL5), the 4 JSON configs, the model registry, the 5 phase reports, `market_data.duckdb`, the bridge folder in MT5 Common Files, and the logs.
**Status:** audit only. No code changed for this upgrade. Waiting for approval before Phase 0 or Phase 1 coding.

Severity: **S0** = can lose money or break a prop rule *today* · **S1** = invalidates research results · **S2** = correctness or robustness defect · **S3** = hygiene.

---

## 0. URGENT: live demo execution is unsafe right now (S0)

The platform is executing orders on FTMO demo account `1515250040` right now. The UI is in `LIMITED_DEMO_AUTO_EXECUTION` mode, the EA has `demo_execution_enabled: true`, and 5 positions are open. The bridge state shows these confirmed defects:

| # | Defect | Evidence |
|---|---|---|
| U1 | **The EA executes expired signals.** It never reads `expiry_utc`. | `SIG_NZDCAD_SELL_1794836291_3dfaca` was created at 13:38:11 UTC and expired at 13:41:11 UTC. It was **EXECUTED at 15:02:56 UTC**, 81 minutes later, with its original 6.6-pip SL/TP (`execution_feedback.json`). |
| U2 | **The EA only ever reads the *first* `signal_id` in the outbox.** `ExtractJsonString` uses the first `StringFind` match. Python appends new signals at the end and keeps 25. So the EA executes the **oldest** queued signal each time the 25-signal window rolls, and ignores the new ones. | `AI_Execution_Bridge_EA.mq5:79,239`, `bridge_server.py:144`. The execution above came 1 s after a new publish (15:02:55) pushed the queue forward. |
| U3 | **Stale signals look fresh.** The UI timer rewrites `python_heartbeat_epoch` every 3 s and keeps the old signal list, so the EA's heartbeat-age check never blocks them. If the epoch is missing (`pyEpoch == 0`), the check passes. | `main_window.py:243`, `bridge_server.py:70-81`, `EA:235` |
| U4 | **Duplicates after a restart.** Processed signal IDs and partial-close tickets live only in memory, on both the Python and EA sides. An EA restart re-executes the first queued signal and can partial-close the same position again. | `EA:41-71`, `bridge_server.py:60` |
| U5 | **The EA has no demo-account check** and `InpAllowDemoAutoExecution` defaults to `true`. Attached to a live account, it would trade live. | `EA:29` |
| U6 | **The EA forces min lot even when that exceeds the risk cap** (`MathMax(LotsMin, …)`). | `EA:287` |
| U7 | **Basket TP closes *every* position on the account, including manual or non-AI ones** (no magic filter). | `EA:114-120` |
| U8 | **No daily-loss or FTMO-floor guard in the EA.** The only guard is an "8% below *current balance*" floor, which moves down as the balance falls. `max_spread_pips` is sent but never checked. | `EA:262` |
| U9 | **The "atomic" outbox write fails on Windows.** 9 orphan `signals_outbox.json.tmp.*` files are in the bridge folder. `os.replace` fails while MT5 has the target open, and the exception is swallowed in the Qt timer. | Bridge folder listing |
| U10 | The EA derives 1R as `TP distance / 3`, but Module 6 promoted `rr_ratio: 2.5` for GBPUSD. On those trades, break-even and partials fire at the wrong R levels. | `EA:138`, `config/strategy_genomes.json` |

**Recommended now, before any upgrade work (your call):** switch the UI's Execution Monitor to `SHADOW_VALIDATION_ONLY` **and** set the EA input `InpAllowDemoAutoExecution = false` until the Phase 3.4 bridge fixes are in. I have not changed either setting.

---

## 1. Executive verdict

1. **There is no statistically demonstrated edge yet, and the current data can't demonstrate one.** Each symbol/timeframe holds exactly **1,000 bars**:
   - M15 covers 2 Nov – 16 Nov 2026, **two weeks**.
   - H1 covers about **8 weeks**.

   The headline Phase 6 portfolio result (257 OOS trades, PF 1.22) has a per-trade t-statistic of **1.37**. That is not significant at 90% even *before* any multiple-testing correction, and roughly 10⁴–10⁵ configurations were tried (§6).
2. **The live system is not what was backtested.** The Phase 6 backtester runs only the 60 rule strategies with walk-forward weights. Live adds:
   - AI-synthesised strategies
   - the ML blend
   - HTF/CSM multipliers
   - a different weighting rule
   - Module 5 sizing
   - EA break-even, partials and basket TP

   None of these are in the backtest.
3. **Several "OOS" numbers are in-sample.** Module 7 "oos_*" stats, Module 6 champion/challenger and the trust weights are all measured on the same data they were selected on.
4. **Timestamps are broker server time labelled as UTC (+2 h on FTMO), and the forming bar is stored and traded on.**

Bottom line: Phase 0 (data and time integrity, a backtest that matches live) and the S0 bridge fixes have to come **before** any Phase 1 statistics, otherwise those statistics would be computed on wrong data.

---

## 2. Corrections to the project context in the upgrade prompt

| Prompt says | Code actually does |
|---|---|
| Module 4 uses ~90 features | **8 features** (`module4_trade_predictor.py:53`). Only for the **7 majors on M15**. Crosses and all H1 predictions fall back to a hard-coded base rate of 0.30 (or the M15 model for majors on H1). |
| Strategies evaluated "across 6 market regimes (G1–G6)" | G1–G6 are **strategy families**, not regimes. Module 1 outputs 6 regime labels, but no performance is tracked per regime. Module 3 (`StrategyIntelligence`) is a **stub**: the loop body is `pass` and the `strategy_regime_matrix` table is never created or filled. |
| 96 AI-generated combinations | All 96 are *searched* per pair/TF and **one winner** is kept (19 currently). These count as trials (§6). |
| Weights: <38% muted, boosted 1.3x–2.8x | There are **three different weighting rules**: Phase 4 (`strategy_manager.py:174-185`), walk-forward (`walk_forward.py:60-71`, a different rule) and Module 7 live feedback (`module7:165-170`, 2.5 / 1.85 / 0). Each overwrites the others. |
| Module 7 learns from closed trades | The `live_trade_feedback` table has **0 rows**. When it does run, the logic is wrong (§5, L-12). |
| Risk: H1 correlation matrix with 0.75 threshold | The matrix is computed and shown in the UI, but `check_correlation_conflict` is **never called** in the live pipeline. |
| FTMO buffers 3.8% / 8.0% | Enforced only if the caller passes the loss %. The live pipeline **never passes it** (always 0.0, `run_phase5:205-211`). `FTMORiskGuard` and its emergency-lock file are written but **read by nothing**. |
| 28 FX pairs + XAUUSD where enabled | Metals are disabled. The `SymbolSpecification` lacks swap, commission, freeze level and margin currency. |
| Scheduler | **None exists.** The scan runs only when the GUI button is pressed. |
| Event-driven backtester | Bar-by-bar, per symbol. There is no portfolio-level simulation: the "portfolio" result just concatenates per-symbol trade lists, with no shared equity, exposure or concurrency limits. |

---

## 3. Module map

```
main.py ─► ui/main_window.py (15 tabs; reads reports/*.json; buttons call run_phase5 + bridge)
           └─ ui/setup_wizard.py (edits config/settings.json, config/ftmo_rules.json)

PHASE 1  core/mt5_connector.py        MT5 init, AccountSnapshot, readiness checks
PHASE 2  core/symbol_discovery.py     classify symbols, SymbolSpecification, pip size, spread filter
         run_phase2_audit.py          → reports/phase2_broker_audit.json (account + 28 eligible specs)
PHASE 3  data_center/collector_ohlc.py, collector_ticks.py, data_validator.py,
         duckdb_store.py, feature_engineer.py
         run_phase3_datacenter.py     → DuckDB ohlc_bars/tick_data/data_coverage_log + flat parquet
PHASE 4  strategies/engine_60.py (60 rules, consensus), strategy_manager.py (trust weights)
         run_phase4_strategies.py     → strategy_performance table, phase4 report
PHASE 5  ai_engine/module1 regime · module2 price action · module3 (stub) · module4 GBM predictor
         module5 sizing/exposure · module6 champion/challenger · module7 synth + live feedback
         institutional_filters (CSM, HTF bias, session — session not implemented)
         run_phase5_ai_engine.py      → phase5 report (opportunities, lots, AUTHORIZED flags)
PHASE 6  backtester/engine.py, walk_forward.py, cost_simulator.py
PHASE 7  risk_engine/ftmo_guard.py, portfolio_exposure.py
         run_phase6_7_audit.py        → phase6_7 report
PHASE 8  core/bridge_server.py  ⇄  mql5_bridge/AI_Execution_Bridge_EA.mq5 (Common\Files\AI_Trading_Bridge)
PHASE 9-10 ui/*, build_exe.spec (PyInstaller one-file)
```

## 4. Data flow (as built)

```
MT5 terminal ──copy_rates_from_pos(pos=0, 1000 bars)──► DataFrame (server time mislabelled UTC; last bar still forming)
   │                                                     └─► validator (drop invalid, count gaps) ─► DuckDB ohlc_bars (INSERT OR REPLACE)
   │                                                                                                └─► parquet/<SYM>_<TF>.parquet (flat, full rewrite)
   └─copy_ticks_from(last 30 min, 1000)──► tick_data (no PK)

[GUI button] run_phase5:
  phase2 JSON snapshot (balance, spreads — stale) ──┐
  DuckDB last 1000 bars ─► FeatureEngineer ─► 60 rules @ last bar (+ synth rules) ─► consensus
                                         ├─► Module4 (M15 majors only) ─► blended "probability"
                                         ├─► HTF/CSM multipliers ─► grade A+/A/REJECT
                                         └─► Module5 sizing (in-memory state, starts empty every run)
  ─► reports/phase5_ai_intelligence_report.json

[GUI button] "Publish" ─► bridge outbox (25-deep list) ─► EA reads FIRST signal_id ─► PositionOpen
EA every 1 s: heartbeat, BE at +1R, 50% partial at +1.5R, basket TP, writes 1-entry feedback file (Python never reads it)
```

---

## 5. Look-ahead, leakage and timezone findings

| ID | Sev | Finding | Location |
|---|---|---|---|
| L-1 | S1 | **Broker server time stored as UTC.** MT5 `time` and `time_msc` are server-time epochs. Proof: the newest M15 bar is stamped `11:30 "UTC"` but was written at `09:44` real UTC, so the offset is +2 h (FTMO winter). This breaks every session filter, rollover window, FTMO Prague-midnight calculation and cross-source join. The offset also changes with DST. | `collector_ohlc.py:53`, `collector_ticks.py:41`, `module7:145` |
| L-2 | S1 | **The forming bar is stored and traded.** `copy_rates_from_pos(…, 0, n)` includes bar 0, which is still open. Live signals, regime, ML features and CSM all use `iloc[-1]`, so live decisions run on an unclosed candle that the backtest never saw (backtest bars are closed). | `collector_ohlc.py:48`, `strategy_manager.py:83`, `run_phase5:113`, `module4:164`, `institutional_filters.py:44` |
| L-3 | S1 | **EMA/ATR/ADX warm-up depends on the window start.** `ewm(adjust=False)` is seeded at the first loaded row. Live loads 300 or 1,000 rows, the backtest loads 1,000, so the same bar gets different indicator values. EMA-200 needs about 1,000 bars to converge, which is the entire window. | `feature_engineer.py:22-49`, `strategy_manager.py:74` |
| L-4 | S1 | **Module 4 label/trade mismatch and direction leak.** Labels describe a generic "trade in the EMA50 direction, 1.5×ATR SL, 3R TP" trade, not the strategy's actual trade. At prediction time that probability is applied to whatever direction consensus chose, including the opposite one. | `module4:96-120` |
| L-5 | S1 | **Module 4 has no purge or embargo.** The last 24 training labels look into the OOS window. `CalibratedClassifierCV(cv=3)` uses unshuffled K-fold inside the training set, so calibration folds train on the future of other folds. | `module4:127,141` |
| L-6 | S1 | **The "calibrated" probability is overwritten twice:** first `0.75·p + 0.25·base + vote_edge`, clamped to [0.15, 0.72], then in the runner `0.65·in-sample TP% + 0.35·p`, multiplied by a factor of up to 1.4 and capped at 0.75. The final number is a heuristic score, not a probability. Grading and E[R] use it. | `module4:182`, `run_phase5:166-178` |
| L-7 | S1 | **Module 7 "OOS" is in-sample.** 96 combinations are searched on all bars and the best is kept. Its stats are stored as `oos_*` and turned into trust weights up to 2.8×. The UI's #1 strategy (5/5 wins, PF 14.66) is a selection artefact. | `module7:296-405` |
| L-8 | S1 | **Module 6 selects on its own "OOS".** Champion and 4 challengers are compared on the last 40% and the winner is promoted on that same window, with **no costs**. It then **writes the live genome automatically**. | `module6:124-157` |
| L-9 | S1 | **The Phase 6 walk-forward OOS is contaminated.** Module 6 tuned the majors' M15 parameters on the last 40% of the same 1,000 bars, which is exactly the walk-forward OOS window. | `walk_forward.py:88` vs `module6:124` |
| L-10 | S1 | **Trust weights are in-sample and never refreshed.** They are fitted on the last ~520 bars and used live on the same data. They are recomputed only if the symbol has fewer than 100 rows (`existing_cnt < 100`), so in practice they are frozen after the first run. | `strategy_manager.py:136`, `run_phase5:95` |
| L-11 | S1 | **Survivorship in the strategy stats.** Same-bar SL+TP ties and time-outs (neither hit within 28 bars) are **silently dropped**, not counted. This inflates win rate and PF. The same applies to Module 7 synth stats. | `strategy_manager.py:156-161`, `module7:340-345` |
| L-12 | S1 | **Module 7 live feedback double-counts.** It counts per-deal rather than per-position: a partial close counts as a win, a break-even with commission counts as a loss. It updates both M15 and H1 rows regardless of the timeframe traded, and every `S61_AI_*` row for the symbol. It also applies a fourth weighting rule. | `module7:128-173` |
| L-13 | S2 | `np.roll` wraps the end of the arrays into the first bars. Harmless today because evaluation starts at bar 160; it would break if that changes. | `module7:183-205` |
| L-14 | S2 | **The spread cost is a single snapshot** taken at Phase 2 time and applied to every historical bar. Historical bar spread is stored but never used. No swap, no rollover widening. | `backtester/engine.py:178`, `strategy_manager.py:118` |
| L-15 | S2 | Labels and stats use overlapping windows (step of 2–4 bars, 24–28-bar horizon) without any adjustment for overlap. Effective sample sizes are much smaller than the reported counts. | `strategy_manager.py:138`, `walk_forward.py:41`, `module4:94` |

## 6. Statistical validity (multiple testing)

- **Trials actually run (lower bound):**
  - 60 rules × 28 pairs × 2 TFs = 3,360
  - plus 96 synth combos × 56 = 5,376
  - plus 5 genomes × 7 majors

  That is ≈ **8,800+ trials**, before the earlier phase iterations. None are logged.
- `strategy_performance`: 3,379 rows, **median 1 trade per row**. 72 rows have weight ≥ 2.0×, and **68 of those have fewer than 10 trades**.
- The `Sharpe` reported in `backtester/engine.py:113` is `mean/std·√N`, a per-trade t-statistic. It is not an annualised Sharpe and should not be read as one.
- The Phase 4 report hard-codes `"total_strategy_pair_evaluations": 1708` (`run_phase5:259`).
- **Data required:** by the prompt's own promotion gate (≥100 OOS trades per strategy, DSR, PBO), the platform needs **years** of M15/H1 history per pair. MT5 can serve this from the broker (`copy_rates_range`). A one-time history backfill is a hard prerequisite for Phase 1.

## 7. Risk and sizing findings

| ID | Sev | Finding | Location |
|---|---|---|---|
| R-1 | S0 | Daily and overall loss % are **never passed** to Module 5 in the live pipeline, so the 3.8% / 8.0% stops never trigger. | `run_phase5:205-211` |
| R-2 | S0 | Sizing uses `balance` from the **stale Phase 2 JSON snapshot**, not live equity or the distance to the floor. | `run_phase5:45` |
| R-3 | S0 | Module 5 portfolio state **starts empty on every run**. It ignores the 5 positions already open, so each scan can re-authorise the same symbols. | `module5:51`, `run_phase5:53` |
| R-4 | S1 | `FTMORiskGuard` uses `day_start_balance = current balance`, so the "daily loss" is just floating P/L. `initial_capital` is guessed (`100k if bal > 50k else 10k`). `ftmo_rules.json` says $10,000 while the account is $100k. The emergency lock file is never read. | `run_phase6_7:88-93`, `config/ftmo_rules.json` |
| R-5 | S1 | Small-account tiers **raise** risk to 1.5% per trade (cap 3%) and 0.8% respectively, which is the "compensate for small balance" pattern the prompt forbids. Lots below `volume_min` are rounded **up** to `volume_min` (only rejected afterwards by the tier cap). | `module5:60,121` |
| R-6 | S1 | When a structural SL is wider than `max_sl_pips`, the stop is **tightened to the cap** instead of the trade being rejected. | `engine_60.py:241,258` |
| R-7 | S2 | Currency exposure is tracked as risk-% points with ±1 per leg, not as factor exposure or notional. The correlation check is unused (§2). No ES, no stress testing. | `module5:180-205` |
| R-8 | S2 | The backtest risks a fixed % of *initial* capital with no compounding or floor awareness, and does not model the EA's break-even, partials or basket TP (U-list), gaps through stops, or swaps. | `backtester/engine.py:193` |
| R-9 | S2 | `rollback_to_previous_version()` pops the registry entry but **does not restore the genome parameters**, so rollback is cosmetic. | `module6:196-205` |

## 8. Other defects

- **S2** The Phase 4 standalone runner and the Phase 5 runner both overwrite `reports/phase4_strategy_audit.json`, with different contents.
- **S2** `tick_data` has no primary key, so re-running the collector duplicates ticks (none yet: 7,000 of 7,000 are distinct).
- **S2** `classify_symbol_name` checks INDEX keywords (`CASH`, `INDEX`) in the MT5 path *before* FX detection. On some brokers this misclassifies FX symbols. Metal detection is name-substring-based.
- **S2** The "Supertrend" strategies (S06, S11, S12, S16) use a stateless band (`hl2 ± 3·ATR` of the previous bar), not a real Supertrend. That is a different, untested rule.
- **S2** The EA header advertises "Structural Trailing SL at +2.0R", but the code doesn't implement it.
- **S2** The EA feedback file holds one entry and is overwritten each time. Python never reads it (`read_execution_feedback` is unused).
- **S3** `requirements.txt` uses only `>=`, nothing is pinned. The installed versions (pandas 3.0.5, numpy 2.4.6, duckdb 2.0.0, sklearn 1.9.1) are not recorded anywhere.
- **S3** The project is **not a git repository**, so the experiment manifest's `code_version (git hash)` is impossible (see Q1).
- **S3** `ruff`, `lightgbm`, `catboost`, `numba` and `shap` are not installed. `PyYAML 6.0.3` is present (needed for `features.yaml`).
- **S3** Tests: 17 tests, none covering sizing edge cases, FTMO floor math, DST, the bridge or the EA. One test had an invalid escape sequence (fixed earlier today).

---

## 9. Upgrade-item coverage matrix

✅ exists · 🟡 partial or present but wrong · ❌ missing

| Item | Status | Notes |
|---|---|---|
| **P0** UTC time discipline + closed-bar test | ❌ | L-1, L-2 |
| P0 look-ahead audit | 🟡 | Strategy rules are clean (no forward indexing found in `engine_60.py`). Pipeline-level leaks: L-2 to L-11 |
| P0 SymbolSpec registry | 🟡 | `SymbolSpecification` exists. Missing swap, commission, freeze level, margin currency, persisted registry |
| P0 ingest quality checks / quarantine | 🟡 | OHLC sanity checks and gap counting exist. Bad bars are *deleted*. No spike, zero-spread, stale or weekend checks |
| P0 per-broker cost model | 🟡 | Flat spread snapshot + 0.15-pip slippage + $3.50/lot commission. No time-of-day, swap or news effects |
| P0 Hive Parquet + SQLite live state | ❌ | Flat parquet per symbol/TF. All state is in one DuckDB file, single connection |
| P0 experiment manifest | ❌ | |
| **P1.1** purged WF / CPCV / DSR / PBO / bootstrap / MC breach | ❌ | Single 60/40 split only |
| P1.1 trials table | ❌ | |
| P1.1 promotion report | ❌ | |
| P1.2 tick-realistic same-bar resolution | 🟡 | Backtester resolves SL first (conservative ✅). Stats engines drop ties (L-11) |
| P1.2 EA management in the simulation | ❌ | |
| P1.3 shadow signal logging (all candidates + gates) | 🟡 | The Phase 5 report has rejected candidates, overwritten each run. No counterfactual outcomes |
| P1.3 position_id aggregation | ❌ | L-12 |
| **P2.1** Bayesian expectancy weighting | ❌ | Three inconsistent ad-hoc rules |
| P2.2 meta-labeling / triple barrier / abstention | 🟡 | Module 4 is a start, but its labels don't match the traded strategy (L-4) |
| P2.3 regime transitions / HMM / FX inputs | 🟡 | Module 1 gives level-based labels with a heuristic confidence. CSM exists. No session feature, rates or DXY |
| P2.4 family honesty checks | ❌ | VSA uses tick volume without labelling it as such |
| **P3.1** factor exposure / ES / stress | 🟡 | Naive currency exposure only |
| P3.2 floor-aware sizer | 🟡 | Rounds down to step ✅. Rounds up to min ❌. Uses stale balance ❌. Not floor-aware ❌ |
| P3.3 account policy profiles | 🟡 | Hard-coded balance tiers in Module 5. FTMO config is wrong for the $100k account |
| P3.4 order state machine / reconciliation / idempotency / EA guards / MT5Adapter | ❌ | U1–U10 |
| P3.5 kill switch + alerts | ❌ | |
| **P4.1** exit optimiser | ❌ | |
| P4.2 drift monitor | ❌ | |
| P4.3 append-only audit log | 🟡 | `logs/bridge_audit.jsonl` records publishes only (66 so far) |
| P4.4 closed-candle idempotent scheduler / off-GUI-thread work | ❌ | The scan runs synchronously on the GUI thread |
| P4.5 tests (sizing, FTMO DST, chaos, regression) | ❌ | |
| P4.6 deployment ladder | 🟡 | A SHADOW/LIMITED mode exists. No criteria or rollback |

---

## 10. Open questions (please answer before or while approving)

1. **Version control:** may I run `git init` and make an initial commit? It's needed for `code_version` in the manifest and for safe rollback of every phase.
2. **FTMO account:** which exact product and phase? The account name says *"$100k FTMO Free Trial Swing 2-Step"*. Is this Challenge, Verification or Funded, and Standard or Swing? Current FTMO rules (news restrictions, weekend holding, daily-loss definition) will be verified against ftmo.com when Phase 3.3 is built, not hard-coded from memory.
3. **Retail broker accounts:** which brokers and account types (Exness Standard / Raw / Zero, IC Markets Raw / Standard)? Commission per lot, and whether account currency is always USD.
4. **History depth:** may I backfill several years of M1/M15/H1 history from MT5 (`copy_rates_range`) for all 28 pairs? Expect a few GB on disk. Is M1 needed, or is M15 + H1 + tick sampling enough?
5. **Live/demo state now:** shall I leave the currently open demo positions alone? Does the immediate move to SHADOW (§0) have your OK?
6. **The "final untouched test period":** which calendar window should be reserved? Proposal: the most recent 6 months after backfill, never touched until final sign-off.
7. **Economic calendar feed:** is there a preferred source for news windows (FTMO's own calendar, Forex Factory export, a paid API)?
8. **Alerting channel:** Telegram bot, email, or both? Any credentials would be stored locally only.
9. **XAUUSD:** in scope for this upgrade or not? It's currently disabled.
10. **New dependencies:** OK to add and pin `ruff` (dev), `numba`, `scipy` (already present), `lightgbm` and/or `catboost` (each only if it packages cleanly with PyInstaller on Windows)?

---

## 11. Proposed sequence

1. **Phase 0-A, safety hotfix (small, behind flags, old format still accepted):**
   - EA: honour `expiry_utc`, process every signal in the list, persist processed IDs (file + order comment check), demo-only guard, never force min lot, magic-filtered basket TP, enforce `max_spread_pips`.
   - Python: stop the heartbeat re-freshening old signals and prune expired ones; add `schema_version` + checksum; retry-safe atomic write.
2. **Phase 0-B, data and time integrity:**
   - server→UTC conversion per broker, with a DST test
   - closed-bar-only ingestion and evaluation
   - indicator warm-up fix
   - SymbolSpec registry
   - quarantine table
   - history backfill
   - Hive Parquet + SQLite live state
   - experiment manifest
   - `config/features.yaml`
3. **Phase 0-C, one simulator.** The live decision path and the backtester call the same function (rules + synth + ML + filters + sizing + EA management), so backtest equals live by construction. Old-vs-new comparison report.
4. Then Phases 1 → 4 as written in the prompt.

**No Phase 0 or Phase 1 code will be written until you approve this audit and the sequence above.**
