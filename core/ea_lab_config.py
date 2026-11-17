"""Settings of the EA monitor / Strategy Lab (``config/ea_lab.json``), editable from the EA Lab window."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields
from typing import Optional

PATH = os.path.join("config", "ea_lab.json")


@dataclass
class EALabConfig:
    monitor_enabled: bool = True          # read-only scan of every running MT5 terminal
    monitor_every_min: int = 60
    history_days: int = 90
    lab_enabled: bool = True              # daily: 1-2 new strategies from the day's experience
    lab_hour_utc: int = 22                # after the New York close
    max_new_per_day: int = 2
    apply_insight_filter: bool = True     # AI skips (symbol, session) cells where every EA loses
    lab_auto_live: bool = True            # lab strategies at lab_live_min_status trade via the autopilot
    lab_live_min_status: str = "PASS"     # PASS, or WATCH to also trade WATCH-level strategies
    ea_auto_improve: bool = True          # learn AI_EA_Learned.mqh daily, recompile + redeploy the EA
    news_filter_enabled: bool = True      # no new entries +/- news_window_min around high-impact news
    news_window_min: int = 2
    news_impacts: tuple = ("High",)
    last_monitor_utc: float = 0.0
    last_lab_date: Optional[str] = None

    @classmethod
    def load(cls, path: str = PATH) -> "EALabConfig":
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                raw = json.load(f)
            names = {f.name for f in fields(cls)}
            return cls(**{k: v for k, v in raw.items() if k in names})
        except (OSError, ValueError, TypeError):
            return cls()

    def save(self, path: str = PATH) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(asdict(self), f, indent=2)
        os.replace(path + ".tmp", path)
