# Phase 0-A Report: Bridge & EA Safety Hotfix

**Date:** 2026-11-16 · **Baseline commit:** `7b1ed77` · **Scope:** audit items U1–U10 (`docs/UPGRADE_AUDIT.md` §0)

## 1. What changed
See `CHANGELOG.md`. In short: the EA (v9.60) now processes every queued signal and rejects expired, corrupted, duplicate, oversized and wide-spread signals. It refuses real accounts and has its own loss floors. The Python bridge (schema v2) prunes expired signals, writes reliably on Windows, and remembers what it sent across restarts.

## 2. Before / after on identical data
The input is the **71 real publishes** in `logs/bridge_audit.jsonl` (2026-11-16 10:12 → 15:02 UTC). They were replayed through the v9.50 and v9.60 outbox-polling logic (replay script kept outside the repo; no market simulation).

| | v9.50 (old) | v9.60 (new) |
|---|---|---|
| Publishes in LIMITED mode | 31 | 31 |
| Order attempts | **26** | 31, before spread, position-limit and floor guards |
| …of which **after expiry** | **26 of 26** (21–110 min late) | **0** |
| Signals never looked at | 25 | 0 |
| Replay matches real broker record? | Yes: the replay's `SIG_NZDCAD_SELL_…_3dfaca` executes 82 min after expiry; the real `execution_feedback.json` shows the same order 81 min late | n/a (not deployed yet) |

The new column will be lower in practice. The max-1-per-symbol and max-5-concurrent limits will reject many of the 31: the logged batches contain repeated EURUSD/GBPUSD signals within seconds of each other.

What the old numbers mean: **no order the old EA placed in this period was the trade the AI decided on.** Each one used a stop and target computed for a price 21–110 minutes earlier. Any P/L on these demo trades says nothing about the strategy.

## 3. Tests
- 35/35 pass (`python -m pytest tests`). 18 are new: schema v2 + checksum, legacy v1 format with flags off, expiry pruning (v1 ISO and v2 epoch), queue pruning on publish, sent-ID persistence across restart, corrupt state file, replace retry on sharing violation, failed write reported without burning the ID, orphan tmp cleanup, heartbeat staleness, and the flag loader.
- The EA compiles with MetaEditor (FTMO terminal build): **0 errors, 0 warnings**.
- `ruff check` on the new and changed Python files: clean.

## 4. Known limitations (honest list)
1. **The EA's checksum and expiry handling have not been exercised in MT5 yet.** They are verified by compilation and by a Python test of the canonical string, not by a running terminal. The first-deployment check in §5 covers this.
2. The broker-duplicate check matches on the order comment. Some brokers truncate or replace comments, so the persisted ID file is the primary protection and the comment check is a secondary one.
3. The daily floor reconstructs the Prague-midnight balance as *current balance − today's closed P/L*. Deposits and withdrawals made today are excluded by deal type. FTMO's own figure is authoritative; this guard is a conservative internal backstop only.
4. The floors only **block new entries**. They do not flatten. Flatten-on-breach is a Phase 3.3/3.5 decision (circuit breaker + kill switch).
5. Positions opened before v9.60 whose SL was already moved to break-even fall back to the old TP/3 estimate of 1R (no way to recover the original SL).
6. The Python-side sizing and risk pipeline is unchanged (audit R-1 to R-3). The EA guards are a backstop, not the fix.

## 5. Deployment steps (not done; needs your go-ahead)
1. Copy `mql5_bridge/AI_Execution_Bridge_EA.mq5` to the terminal's `MQL5\Experts\` folder (terminal data folder `81A933A9…`) and compile it, or let me do it.
2. On the chart, set **`InpInitialCapital = 100000`** to turn the loss floors on. Leave the other new inputs at their defaults.
3. Restart the desktop app with the rebuilt `.exe`. It starts in `SHADOW_VALIDATION_ONLY`.
4. First-deployment check, in SHADOW mode: publish once and confirm `execution_feedback.jsonl` shows `SHADOW_VALIDATED_NO_ORDER` and **not** `CHECKSUM_MISMATCH`. Confirm `ea_heartbeat.json` shows `"ea_version": "9.60-0A"`.
5. Only then decide whether to switch back to `LIMITED_DEMO_AUTO_EXECUTION`.

## 6. Next 3 things
1. **Phase 0-B time and data integrity.** Convert server time to UTC with a DST test, use closed bars only, fix indicator warm-up, and backfill several years of history. Every later statistic depends on this.
2. **Phase 0-C one simulator.** The live decision path and the backtest call the same code, including EA management, so a backtest number means something about live trading.
3. **Phase 3.2 floor-aware sizer, moved early.** Live equity, real open positions, and the distance to the floor passed into the Python risk check. That fixes R-1 to R-3 at the source.
