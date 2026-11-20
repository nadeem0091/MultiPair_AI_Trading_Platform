# Changelog

All entries below 0-A are behind feature flags that default **OFF** (`config/features.yaml`), except
`gui_kill_switch` (safety, ON). Research code (lake, ledger, validation) never touches live trading.
Results and before/after numbers: `docs/PHASE_0B_TO_4_REPORT.md`.

## [Daily trade limit + luxury terminal UI] 2026-11-20
- **Max trades / day per account** (`execution/trade_limit.py`). Set it in the main window's top bar (0 = no limit). It is stored in that account's `config/autopilot.json` as `max_trades_per_day`.
  - Every entry path goes through `autopilot.publish_signals` and counts against it: AI scan, lab strategies, COPY trades and routed EA strategies.
  - The trading day resets at midnight Prague time (FTMO's daily-loss day).
  - Signals over the limit are not sent and are noted in the cycle notes.
  - The top bar shows "today used / limit" in amber when near the limit and red when it is reached.
- **UI**: a Rolls-Royce-inspired luxury identity (`ui/theme.py`), applied to the whole QApplication so every window and dialog uses it.
  - Obsidian black #101113 dominates, with near-black glass panels lit from above.
  - Champagne gold #C6A66B appears only on hairline top edges, the active nav item, section labels and the one primary action (AI Scan Now), as a metallic gradient.
  - The sidebar is a floating black panel and the header is a glass bar with deep shadows. There is no neon or bright gradient.
  - Profit / loss and BUY / SELL stay distinct green / red in every table.
  - Motion is slow and cinematic: the engine status dot breathes (1.6 s), balance / equity / P&L flash green or red when they move, and pages fade in.
- Setup Wizard and EA Lab lost their own colours and use the shared theme. Long explanation labels wrap.
- Claude skill `ultimate-3d-4d-ui-ux-designer` (user skills folder) records the design method.

## [Upload EA -> test on every account -> AI bridge] 2026-11-17
- `execution/ea_shadow_tester.py`: an uploaded EA (.mq5 or .ex5) is backtested on every account's own broker data, with no questions asked.
  - Each account gets a portable tester copy of its terminal (`tester_terminals/<profile>`). The live terminal keeps trading.
  - The copy logs in with the saved login and downloads that broker's M1 history. It has no charts and AutoTrading is off.
  - Report deals are paired FIFO into trades. Strategy names come from the order comment and map to magic numbers from the source.
  - Each strategy gets the same statistics and verdict as live EAs, and a shadow status: EDGE -> SHADOW_PASS, LOSING -> BLOCK, otherwise WATCH.
  - Trades are stored in `database/ea_backtest.sqlite` as login `-<login>`. The EA analysis (and so the AI EA optimizer) includes them.
  - The EA guard uses the backtest verdict until there are enough live trades.
- `execution/ea_router.py` and `mql5_bridge/AI_Route.mqh`: SHADOW_PASS strategies are routed into the AI execution bridge.
  - A routed build `<EA>_AI` replaces `CTrade`/`OrderSend`, so the EA never trades. It writes a request per entry of a validated strategy to `<bridge>/ea_requests`.
  - The routed build runs in a signal terminal copy with AutoTrading off. Nothing needs to be attached in the live terminal.
  - The account's engine sizes each request (strategy risk %, account specs), drops stale ones, and publishes it through the normal path (news filter, kill switch, live sizer).
  - The AI bridge EA opens the trade with a routed AI magic (967000-967999). Decisions are logged in `logs/ea_routes.jsonl`.
- EA Lab -> My EAs: one "Upload my EA" button. It shows per account and per strategy: trades, win %, net, PF, verdict and shadow status.
- **Automatic (re)testing**: the main engine's hourly EA Lab run (and an upload) runs `my_eas`.
  - It tests every new or changed EA (by SHA-1) in `<root>/my_eas`, in any MT5's `MQL5\Experts\MyEAs`, and attached in an account (its real source). An updated EA is re-tested and re-routed.
  - Upload copies the file into `my_eas` and queues the job; the GUI does not have to stay open.
  - State is kept in `config/ea_watch.json`. Platform build copies go into `MyEAs\_platform`, which is not watched.
- Routed copies switch off the EA's own basket / close-all and loss-limit inputs. The AI side owns account risk; otherwise those inputs block entries and retry closes on every tick.
- When an account has no AI bridge EA running, its signal terminal also runs the AI bridge EA (`executor`) with AutoTrading on. This is set for Exness.
- `ea_deployer.compile_ea`: `/compile:"path"` quoting, so EA file names with spaces compile.

## [Attached-EA adoption & GUI fit] 2026-11-17
- `execution/ea_discovery.py`: reads the EA attached in an account's MT5 terminal from the terminal's own files.
  - Chart profiles (`MQL5/Profiles/Charts/*/*.chr`) give the symbol, timeframe, EA name and inputs.
  - Every `*Magic*` input is one strategy. When the EA has no magic inputs, the range in its `.mq5` source (`#define ... MAGIC ...` plus `magic >= X + a && magic <= X + b`) is used.
  - The source gives the strategy names (the order comment used with each magic) and the header description.
- The supervisor syncs every account every 2 minutes. New magics are added to that account's `config/ea_filter.json` in GUARD mode (`auto: true`); a strategy switched off in the EA becomes OFF. Existing entries are never changed. The guard then starts on its own.
- The terminal monitor names every EA strategy in the EA analysis from the attached EAs (user labels still win).
- Overview: on an account without AI signals, the table shows the attached EA's strategies (90-day trades, win rate, net % of balance, PF, verdict, guard decisions), and the text box shows the EA's description and risk settings plus the last guard decisions.
- Top bar split into two rows with shorter button names, so it fits a 1536 px screen.
- Autopilot: a missing AI EA heartbeat now says "AI bridge EA not attached" instead of a huge age.

## [EA Lab & self-improvement] 2026-11-17
- **Multi-broker** (`core/profiles.py`, Accounts window). Each account runs in its own window with its own working folder (`profiles/<name>`), MT5 terminal and bridge folder (EA input `InpBridgeFolder`).
  - Bridge folders and terminals must be unique per account.
  - The autopilot refuses to publish when the EA heartbeat belongs to another account login.
  - The MT5 connector never falls back to another terminal when a path is configured.
  - An `exness` profile is created for `MetaTrader 5 EXNESS`.
- **Monitor of every MT5 terminal and EA** (`execution/terminal_monitor.py`). Runs hourly and only reads: accounts, open positions and closed deals, folded into one row per position.
  - An EA is identified by (login, magic).
  - The AI EA is recognised only on accounts whose bridge heartbeat shows it: another EA on an Exness account also uses 96xxxx magics.
- **EA analysis** (`ai_engine/ea_analyzer.py`). Per EA:
  - expectancy with a 90% CI, profit factor, drawdown and last 30 days;
  - breakdown by symbol and by FX session;
  - cross-EA "avoid" cells.
- **Daily Strategy Lab** (`ai_engine/strategy_lab.py`). Ideas come from the last 48 h of live candles: a rule × timeframe plus session, volatility, trend and direction conditions.
  - Each idea is validated on the development ledger with the Phase 1 gate, and DSR counts every trial ever run.
  - 1–2 strategies are created per day, with their status.
  - PASS strategies trade live through the autopilot (`execution/lab_live.py`, magic 965001+).
- **EA self-improvement** (`ai_engine/ea_optimizer.py`, `execution/ea_deployer.py`, EA **v9.80**). The platform learns `AI_EA_Learned.mqh` from its own trades, every other EA's trades and Module 11:
  - per-pair and per-session blocks;
  - risk multipliers and spread caps;
  - break-even and partial-close levels.

  Each time the rules change, the platform:
  1. backs up the current EA files;
  2. compiles with each terminal's MetaEditor;
  3. rolls back on a compile error;
  4. restarts the terminals whose chart runs the EA, so v9.80 loads.

  It also rolls back to the previous learned version when the AI's trades since the deploy are clearly worse. Deployed to all 7 terminals with 0 errors and 0 warnings; the FTMO EA now reports `9.80-learn`.
- **Live position sizer** (`execution/live_sizer.py`, flag `live_position_sizer`). Fixes audit R-1 to R-3 on every published signal:
  - equity from this cycle's refresh;
  - today's loss from the Prague-midnight balance;
  - the real open risk to SL of every position, from `order_calc_profit`;
  - Kelly ceiling.

  The circuit breaker stops new entries, or engages the flattening kill switch. The policy's initial capital is 100,000; `ftmo_rules.json` says 10,000.
- **News filter** (`execution/news_filter.py`): no new entries within ±2 min of high-impact news for either currency of the pair.
- **Models**: LightGBM meta-labeller (`MetaLabeler("lgbm")`) and an hmmlearn Gaussian HMM regime filter (`HMMLearnFilter`, causal forward filter). Pinned: `lightgbm==4.6.0` (4.5.0 fails with sklearn 1.9) and `hmmlearn==0.3.3`.
- **Flags switched ON**: `data_closed_bars_only`, `features_long_warmup`, `shadow_signal_logging`, `module7_position_aggregation`, `live_position_sizer`. The cross-EA filter and lab auto-live are ON in `config/ea_lab.json`.
- **Research**: `research/ledger_io.py` reads the 25 M-row ledger one series at a time, so Phase 1–4 run on 8 GB of RAM.
- 154+ tests pass.

## [Autopilot] 2026-11-17: Hands-free scan + publish, and a stale-candle fix
- **Bug fixed (live).** "Run Live AI Scan Now" never refreshed market data or the account balance; it re-used the bars from the last Phase 3 run. On 2026-11-17 at 06:36 UTC, 4 orders were built on M15 bars from 2026-11-16 11:30 server time, about 19 h old. NZDCAD was rejected with "invalid stops" because price had already passed its SL.
  - The scan button now refreshes the account and the latest **closed** M15/H1/H4 candles first.
  - The publish button only sends signals built on the most recent closed candle. It also refuses when the kill switch is on.
- `execution/autopilot.py` + **Start Autopilot** button. One cycle runs per closed M15 candle (+20 s): refresh → AI scan → publish up to 3 fresh AUTHORIZED signals, skipping symbols that already have an open AI position.
  - A cycle is skipped when the kill switch is on, the EA heartbeat is older than 60 s, the EA loss floor is active, or the market is closed.
  - The kill switch is checked in Python, so it also works with EA v9.60.
  - The scan runs in a worker thread, so the GUI stays responsive.
  - Each cycle is logged to `logs/autopilot.jsonl`.
  - The autopilot never changes the execution mode. Its on/off state and the mode it was started with persist in `config/autopilot.json` across restarts. It is **OFF** until the button is pressed.
- The server-time offset is measured from live ticks, so freshness checks work for any broker (FTMO UTC+2/+3, Exness UTC+0).
- `MultiPairOHLCCollector.collect_*` gain `closed_only`; `None` keeps the flag behaviour.
- Tests: `tests/test_autopilot.py` (11), including the exact 19-hour-old-candle case. 133/133 pass.

## [Phase 4] 2026-11-17: Exits, monitoring, operations
- `ai_engine/module11_exit_optimizer.py`: 10 exit policies vs the fixed 1:3 baseline on identical entries. EA and fixed policies reproduce the simulator to 1e-12.
- `ai_engine/module12_model_drift_monitor.py`: PSI, Brier, log loss, ECE, PF, expectancy, drawdown, slippage and live-vs-backtest divergence, escalating OK → REDUCE_WEIGHT → PAUSE → DISABLE. No automatic retraining.
- `execution/scheduler.py`: exactly-once evaluation per closed candle, persisted in SQLite.
- `execution/deployment.py` + `config/deployment_ladder.yaml`: BACKTEST → SHADOW → DEMO → LIMITED_LIVE → FULL, with written criteria and rollback triggers. `ConfigVersionStore` restores parameters exactly (fixes audit R-9).
- Audit log: append-only `audit_log` table, enforced by SQLite triggers (`execution/state_store.py`).
- Tests: a regression test (frozen data + seed → golden hash) and chaos tests (corrupt JSON, duplicate signal, process killed mid-order → reconciliation).

## [Phase 3] 2026-11-17: Institutional risk & execution
- `risk_engine/portfolio_expected_shortfall.py`: currency-factor exposures (incl. XAU), historical and filtered-historical ES and incremental ES, currency-cluster risk cap, 10 stress scenarios.
- `risk_engine/position_sizer.py`: sizes from equity and the nearest floor, with official and internal floors tracked separately. Drawdown deleveraging at 50%, halt at 75%. Rounds lots down; rejects when min lot exceeds risk. Fractional-Kelly ceiling. Daily circuit breaker.
- `config/account_policies/*.yaml`: Profile A (retail small) and Profile B (FTMO 2-Step Challenge / Verification, Funded Standard / Swing). FTMO rules verified on ftmo.com on 2026-11-17.
- `execution/mt5_adapter.py`: typed exceptions, timeouts, retry on transient retcodes only, health check, startup reconciliation (adopt-and-alert by default), execution-quality monitor.
- `execution/kill_switch.py` + GUI button + **EA v9.70** (compiled, **not deployed**): `KILL_SWITCH.json` blocks entries even when Python is dead; `flatten: true` closes AI positions. Protective-stop guarantee: an AI position without SL gets its stored SL back, or is closed.
- `execution/kill_switch.alert`: alerts always go to `logs/alerts.jsonl`; Telegram and e-mail are sent only if `config/alerts.yaml` is filled in (no credentials stored).

## [Phase 2] 2026-11-17: Strategy & AI intelligence
- `ai_engine/module8_bayesian_strategy_intelligence.py`: Beta-Binomial P(win) with family-level shrinkage, shrunk average win and loss, exponential decay, and weight from the 10th-percentile posterior expectancy (max 1.5x). A calibrated deterioration test replaces Page-Hinkley, which false-alarmed. The legacy 38% rule is kept for comparison.
- `ai_engine/module9_meta_labeling.py`: triple-barrier labels from the real exits, HGB champion vs GBM, calibration inside training folds only, abstention (expected R, ensemble disagreement, out-of-support check), permutation-importance stability. LightGBM, CatBoost and SHAP are not installed.
- `ai_engine/module10_regime_transition.py`: transition features (ADX slope, ATR percentile and acceleration, EMA convergence, BB width, Kaufman ER, CUSUM change points, FX sessions); regime + confidence + stability; a regime risk multiplier for sizing only; a GMM-emission HMM forward filter refitted weekly on a rolling window.

## [Phase 1] 2026-11-17: Research reliability
- `backtester/advanced_validation.py`: purged walk-forward, CPCV, PSR/DSR, PBO (CSCV), block bootstrap CI, Monte Carlo breach probability, PASS/WATCH/REJECT promotion gate.
- `research/run_phase1_validation.py`: Strategy Promotion Report on the development period. DSR uses the platform's real number of trials. Trials are logged.
- `execution/shadow_log.py`: every candidate, including rejected ones, with each gate decision and a counterfactual outcome (flag `shadow_signal_logging`).
- `ai_engine/position_aggregator.py` + Module 7 path: one trade per MT5 position with one net R (flag `module7_position_aggregation`; fixes audit L-12).

## [Phase 0-B / 0-C] 2026-11-17: Data integrity & one simulator
- `data_center/time_utils.py`: server-time → UTC with the NY_CLOSE rule. Verified empirically: 52 of 53 US/EU-DST-mismatch weeks open Monday 00:00 server time, and the weekly-open consistency is 98.6%. Includes `to_epoch_seconds()` (safe for us/ns data).
- `data_center/quality.py`: duplicates, invalid OHLC, negative spread, bad-tick spikes (not news bars or weekend gaps), weekend bars and stale runs are quarantined. Zero spread is flagged.
- `data_center/lake.py` + `history_backfill.py`: Hive-partitioned Parquet (UTC, closed bars only), backfilled from 2010 for H1/M15 (M1 from 2018 when the download completes).
- `core/symbol_registry.py`: full SymbolSpec incl. swaps, triple-swap day, freeze level and margin currency. Suffix resolution. XAUUSD is a METAL.
- `backtester/cost_model.py` + `config/cost_profiles.yaml`: Cost_R from the entry-bar spread, rollover widening, slippage, commission (FTMO **5 USD/lot RT, measured**; the old simulator assumed 3.50) and swap.
- `research/manifest.py`: experiment manifest (git hash, data hash, versions, periods, seed), trials log, holdout access log. `config/research.yaml` holdout = 2026-05-01 onward.
- `execution/state_store.py`: SQLite live state (orders + transitions, snapshots, audit log), single locked writer, WAL.
- `strategies/engine_60_vectorized.py`: all 60 rules for every bar at once. **Bar-by-bar identical** to `engine_60` on real EURUSD M15, GBPJPY H1 and USDJPY M15 data.
- `research/trade_simulator.py`: next-bar-open fills, gap-through-stop fills, M1 same-bar tie-break (else SL), EA break-even and partial management.
- `research/build_ledger.py`: candidate ledger with outcomes, Cost_R, features and a dev/holdout tag.
- Live-path flags (OFF): `data_closed_bars_only`, `features_long_warmup`.

## [Phase 0-A] 2026-11-16: Bridge & EA safety hotfix

Fixes the S0 execution defects in `docs/UPGRADE_AUDIT.md` §0 (U1–U10). Details and before/after numbers: `docs/PHASE_0A_REPORT.md`.

### EA `AI_Execution_Bridge_EA.mq5` v9.50 → v9.60
New input group **"4. Phase 0-A Safety"**. Each input set to `false` (or `0`) restores v9.50 behaviour.
- Processes **every** queued signal. v9.50 only read the first `signal_id` in the file (U2).
- Rejects expired signals, using `expiry_epoch` or, for the legacy format, `expiry_utc` (U1).
- Ignores the outbox when `python_heartbeat_epoch` is missing (U3).
- Verifies the v2 SHA-256 checksum. Legacy v1 packets are still accepted unless `InpRejectLegacyFormat = true`.
- Processed signal IDs are persisted in `Common\Files\AI_Trading_Bridge\ea_processed_ids.txt`, and partial-close and 1R state in terminal global variables (`AIB_P_*`, `AIB_R_*`), so a restart can no longer re-execute or re-partial (U4).
- Skips a signal whose ID already appears on an open position or on an entry deal from the last 7 days.
- Refuses to execute on a REAL account (`InpRequireDemoAccount`, U5).
- Rejects a signal when the broker's minimum lot exceeds the risk cap, instead of forcing min lot (U6).
- Basket TP sums and closes AI-magic positions only (U7).
- Enforces `max_spread_pips`, max 1 AI position per symbol and max 5 concurrent AI positions (U8, and an EA-side backstop for audit R-3).
- Adds independent loss floors: daily loss from the **Prague-midnight** balance, and an overall floor on initial capital. They block new entries only; nothing is flattened. **They stay OFF until `InpInitialCapital` is set** (U8, R-1).
- 1R is the original SL distance, stored at entry. v9.50 assumed TP/3, which is wrong for RR 2.5 (U10).
- The heartbeat is written atomically and now reports `ea_version`, `is_demo`, `open_ai_positions`, `floor_guard` and the processed-ID count.
- Every execution result is also appended to `execution_feedback.jsonl`. The single-entry `.json` file is kept.
- Removed the "Structural Trailing SL at +2.0R" claim from the header; it was never implemented.

### Python
- New `core/feature_flags.py` and `config/features.yaml`. **The Phase 0-A flags default to ON**; this is an explicit exception to the default-OFF rule, because these flags fix live-money defects.
- `core/bridge_server.py`:
  - Bridge schema v2: `schema_version`, `expiry_epoch` and `checksum` are additional fields, so the v9.50 EA keeps working.
  - Expired signals are pruned on every heartbeat and publish.
  - Writes are tmp → flush → fsync → `os.replace`, retried for up to 1 s on Windows sharing violations. A failed write returns `published: False` and leaves no tmp file (U9).
  - Orphan tmp files older than 60 s are deleted at startup.
  - Published signal IDs persist in `python_sent_ids.json`.
  - The EA heartbeat is reported as disconnected when it is older than 30 s.
- `requirements.txt` is pinned to the tested versions and adds `PyYAML==6.0.3`. New `requirements-dev.txt` (pytest, ruff, pyinstaller).
- `build_exe.spec`: added `yaml` and `core.feature_flags` to `hiddenimports`.
- Tests: +18 (`tests/test_bridge_phase0a.py`, `tests/test_feature_flags.py`). 35/35 pass. New files are ruff-clean.

### Not changed in this phase
Strategy, AI, backtest and data code are unchanged. The Python-side risk pipeline defects (audit R-1 to R-3: stale balance, loss % never passed, open positions ignored) are backstopped by the new EA guards. They get their real fix in Phase 3.2.
