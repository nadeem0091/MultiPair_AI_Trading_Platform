# Changelog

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
