"""Experiment manifest, trials log and holdout guard (Phase 0-B).

* Every backtest / model fit writes an :class:`ExperimentManifest` (git hash, data
  snapshot hash, versions, periods, seed, cost profile, broker).
* Every configuration evaluated is appended to the ``trials`` table, so the
  Deflated Sharpe Ratio can use the real number of trials.
* :func:`holdout_window` is the only way to get the holdout dates, and it logs the access.
"""
from __future__ import annotations

import json
import os
import subprocess
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional, Tuple

import duckdb

RESEARCH_DIR = os.path.join("database", "research")
RESEARCH_DB = os.path.join(RESEARCH_DIR, "research.duckdb")
RESEARCH_CFG = os.path.join("config", "research.yaml")


def git_version(repo: str = ".") -> str:
    """Current commit hash, with ``-dirty`` when tracked files are modified."""
    try:
        h = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=repo, capture_output=True,
                           text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=repo,
                               capture_output=True, text=True, check=True).stdout.strip()
        return h + ("-dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def load_research_config(path: str = RESEARCH_CFG) -> Dict[str, Any]:
    import yaml

    with open(path, "r", encoding="utf-8-sig") as f:
        return yaml.safe_load(f)


@dataclass
class ExperimentManifest:
    name: str
    data_snapshot_hash: str
    feature_version: str
    strategy_version: str
    model_version: str
    train_period: Tuple[str, str]
    validation_period: Optional[Tuple[str, str]]
    test_period: Optional[Tuple[str, str]]
    random_seed: int
    cost_profile: str
    broker_config: str
    code_version: str = field(default_factory=git_version)
    experiment_id: str = field(default_factory=lambda: datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "_" + uuid.uuid4().hex[:6])
    created_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    notes: str = ""

    def save(self, directory: str = os.path.join(RESEARCH_DIR, "experiments")) -> str:
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, f"{self.experiment_id}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(asdict(self), f, indent=2)
        return path


class TrialsLog:
    """Append-only log of every configuration tested (for DSR / PBO)."""

    def __init__(self, db_path: str = RESEARCH_DB) -> None:
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db_path = db_path
        with duckdb.connect(db_path) as con:
            con.execute("""
                CREATE TABLE IF NOT EXISTS trials (
                    experiment_id VARCHAR, trial_key VARCHAR, strategy_id VARCHAR, symbol VARCHAR,
                    timeframe VARCHAR, params_json VARCHAR, period VARCHAR, n_trades BIGINT,
                    net_expectancy_r DOUBLE, sharpe_per_trade DOUBLE, logged_utc TIMESTAMP
                )""")

    def log(self, experiment_id: str, rows: Iterable[Dict[str, Any]]) -> int:
        recs = []
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        for r in rows:
            recs.append((experiment_id, r["trial_key"], r.get("strategy_id"), r.get("symbol"), r.get("timeframe"),
                         json.dumps(r.get("params", {}), sort_keys=True), r.get("period", ""),
                         int(r.get("n_trades", 0)), float(r.get("net_expectancy_r", float("nan"))),
                         float(r.get("sharpe_per_trade", float("nan"))), now))
        if recs:
            with duckdb.connect(self.db_path) as con:
                con.executemany("INSERT INTO trials VALUES (?,?,?,?,?,?,?,?,?,?,?)", recs)
        return len(recs)

    def count(self, distinct: bool = True) -> int:
        with duckdb.connect(self.db_path) as con:
            q = "SELECT COUNT(DISTINCT trial_key) FROM trials" if distinct else "SELECT COUNT(*) FROM trials"
            return int(con.execute(q).fetchone()[0])


def holdout_window(purpose: str, experiment_id: str, cfg_path: str = RESEARCH_CFG,
                   log_path: str = os.path.join(RESEARCH_DIR, "holdout_access.jsonl")) -> Tuple[str, Optional[str]]:
    """Return (holdout_start, None=open end) and log the access with its purpose."""
    cfg = load_research_config(cfg_path)
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"utc": datetime.now(timezone.utc).isoformat(), "experiment_id": experiment_id,
                            "purpose": purpose, "code_version": git_version()}) + "\n")
    return str(cfg["holdout_start_utc"]), None


def development_window(cfg_path: str = RESEARCH_CFG) -> Tuple[str, str]:
    """(start, end-exclusive) of the development period: everything before the holdout."""
    cfg = load_research_config(cfg_path)
    return str(cfg["development_start_utc"]), str(cfg["holdout_start_utc"])
