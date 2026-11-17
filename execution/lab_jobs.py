"""EA Lab jobs (monitor, Strategy Lab, EA improvement) and their schedule. No GUI imports."""
from __future__ import annotations

import os
from datetime import datetime
from typing import Callable, Dict, List

from core.ea_lab_config import EALabConfig


def job_monitor() -> str:
    from ai_engine import ea_analyzer
    from execution.terminal_monitor import scan_all
    cfg = EALabConfig.load()
    scan = scan_all(cfg.history_days)
    res = ea_analyzer.run()
    bad = [t for t in scan["terminals"] if "error" in t]
    return (f"Monitor: {len(scan['terminals'])} terminals ({len(bad)} errors), {len(res['eas'])} EAs, "
            f"{len(res['avoid_cells'])} avoid cells")


def job_lab() -> str:
    from ai_engine import strategy_lab
    rep = strategy_lab.run_daily(EALabConfig.load().max_new_per_day)
    made = ", ".join(f"{t['key']} -> {t['status']}" for t in rep["created_today"]) or "none"
    return f"Strategy Lab: {rep['hypotheses_tested']} ideas tested, created: {made}"


def job_improve() -> str:
    from ai_engine import ea_optimizer
    r = ea_optimizer.run(deploy=True)
    dep = "; ".join(f"{os.path.basename(d['terminal'])}: {d['status']}" for d in r.get("deploy", []))
    return f"EA improve: {r['action']} {r.get('version', '')} {dep}".strip()


def job_my_eas() -> str:
    from execution.ea_shadow_tester import job_test_new_eas
    return job_test_new_eas()


JOBS: Dict[str, Callable[[], str]] = {"monitor": job_monitor, "lab": job_lab, "improve": job_improve,
                                      "my_eas": job_my_eas}


def due_jobs(cfg: EALabConfig, now: datetime) -> List[Callable[[], str]]:
    """What the scheduler should run now (and updates cfg's last-run markers)."""
    today = now.strftime("%Y-%m-%d")
    if cfg.lab_enabled and now.hour >= cfg.lab_hour_utc and cfg.last_lab_date != today:
        cfg.last_lab_date = today
        cfg.last_monitor_utc = now.timestamp()
        return [job_monitor, job_my_eas, job_lab] + ([job_improve] if cfg.ea_auto_improve else [])
    if cfg.monitor_enabled and now.timestamp() - cfg.last_monitor_utc >= cfg.monitor_every_min * 60:
        cfg.last_monitor_utc = now.timestamp()
        return [job_monitor, job_my_eas] + ([job_improve] if cfg.ea_auto_improve and cfg.last_lab_date is None else [])
    return []
