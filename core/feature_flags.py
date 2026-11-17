"""Feature flags for the institutional upgrade.

Flags live in ``config/features.yaml``. Any flag missing from the file falls back
to :data:`DEFAULT_FLAGS`. Flags exist so that every upgrade change can be switched
off to reproduce the previous behaviour.

Phase 0-A safety flags default to ``True`` because they fix defects that can lose
money on the live/demo bridge (see ``docs/UPGRADE_AUDIT.md`` §0). Flags added in
later phases default to ``False``.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, Optional

logger = logging.getLogger("AI_Trading_Platform.FeatureFlags")

DEFAULT_FLAGS_PATH = os.path.join("config", "features.yaml")

DEFAULT_FLAGS: Dict[str, bool] = {
    # --- Phase 0-A: bridge safety (default ON, see module docstring) ---
    "bridge_v2_schema": True,           # add schema_version, expiry_epoch, checksum to each packet
    "bridge_prune_expired": True,       # drop expired signals from the outbox on every write
    "bridge_atomic_retry": True,        # fsync + retry os.replace on Windows sharing violations
    "bridge_persist_sent_ids": True,    # remember published signal_ids across restarts
    "bridge_heartbeat_staleness": True, # report the EA as disconnected when its heartbeat is stale
    # --- Phase 0-B: live data path (default OFF; research uses the clean lake regardless) ---
    "data_closed_bars_only": True,      # collector skips the forming bar 0
    "features_long_warmup": True,       # load 1,500-2,000 bars so EMA/ATR/ADX warm-up converges
    # --- Phase 1.3 ---
    "shadow_signal_logging": True,      # log every candidate + gate decisions to live_state.sqlite
    "module7_position_aggregation": True,   # learn from one net R per MT5 position, not per deal
    # --- Phase 3.5 (safety, default ON like Phase 0-A: the button only writes KILL_SWITCH.json) ---
    "gui_kill_switch": True,
    # --- Live risk (audit R-1..R-3): Phase 3 sizer on every published signal ---
    "live_position_sizer": True,
}

_cache: Optional[Dict[str, bool]] = None
_cache_path: Optional[str] = None


def load_flags(path: str = DEFAULT_FLAGS_PATH, *, reload: bool = False) -> Dict[str, bool]:
    """Return the merged flag dictionary (defaults overlaid with the YAML file).

    The file is optional. A missing file, a missing PyYAML install or a parse
    error all fall back to the defaults and log a warning; they never raise.
    """
    global _cache, _cache_path
    if _cache is not None and not reload and _cache_path == path:
        return dict(_cache)

    flags = dict(DEFAULT_FLAGS)
    if os.path.isfile(path):
        try:
            import yaml  # PyYAML, pinned in requirements.txt

            with open(path, "r", encoding="utf-8-sig") as f:
                raw: Any = yaml.safe_load(f) or {}
            if not isinstance(raw, dict):
                raise ValueError("features.yaml must contain a mapping at the top level")
            for key, value in raw.items():
                if key not in DEFAULT_FLAGS:
                    logger.warning("Unknown feature flag ignored: %s", key)
                    continue
                flags[key] = bool(value)
        except Exception as exc:  # noqa: BLE001 - flags must never crash the platform
            logger.warning("Could not read %s (%s); using default flags.", path, exc)

    _cache, _cache_path = flags, path
    return dict(flags)


def is_enabled(name: str, path: str = DEFAULT_FLAGS_PATH) -> bool:
    """Return whether flag ``name`` is on. Unknown names are treated as off."""
    return bool(load_flags(path).get(name, False))
