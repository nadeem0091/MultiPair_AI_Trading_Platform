"""EA Lab window + background jobs: monitor every MT5/EA, daily Strategy Lab, EA self-improvement."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem,
    QTabWidget, QTextEdit, QVBoxLayout, QWidget,
)

from core.ea_lab_config import EALabConfig


# ---------------------------------------------------------------- jobs

def job_monitor() -> str:
    from ai_engine import ea_analyzer
    from execution.terminal_monitor import scan_all
    cfg = EALabConfig.load()
    scan = scan_all(cfg.history_days)
    res = ea_analyzer.run()
    ok = [t for t in scan["terminals"] if "error" in t]
    return (f"Monitor: {len(scan['terminals'])} terminals ({len(ok)} errors), {len(res['eas'])} EAs, "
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


class JobWorker(QThread):
    done = Signal(list)

    def __init__(self, jobs: List[Callable[[], str]]) -> None:
        super().__init__()
        self.jobs = jobs

    def run(self) -> None:
        out = []
        for j in self.jobs:
            try:
                out.append(j())
            except Exception as exc:  # noqa: BLE001 - report, keep the GUI alive
                out.append(f"{j.__name__}: ERROR {type(exc).__name__}: {exc}")
        log = os.path.join("logs", "ea_lab.jsonl")
        os.makedirs("logs", exist_ok=True)
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"utc": datetime.now(timezone.utc).isoformat(), "results": out}) + "\n")
        self.done.emit(out)


def due_jobs(cfg: EALabConfig, now: datetime) -> List[Callable[[], str]]:
    """What the scheduler should run now (and updates cfg's last-run markers)."""
    today = now.strftime("%Y-%m-%d")
    if cfg.lab_enabled and now.hour >= cfg.lab_hour_utc and cfg.last_lab_date != today:
        cfg.last_lab_date = today
        cfg.last_monitor_utc = now.timestamp()
        return [job_monitor, job_lab] + ([job_improve] if cfg.ea_auto_improve else [])
    if cfg.monitor_enabled and now.timestamp() - cfg.last_monitor_utc >= cfg.monitor_every_min * 60:
        cfg.last_monitor_utc = now.timestamp()
        return [job_monitor] + ([job_improve] if cfg.ea_auto_improve and cfg.last_lab_date is None else [])
    return []


# ---------------------------------------------------------------- window

def _load(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _table(headers: List[str], rows: List[List[Any]]) -> QTableWidget:
    t = QTableWidget(len(rows), len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    for i, r in enumerate(rows):
        for j, v in enumerate(r):
            t.setItem(i, j, QTableWidgetItem(str(v)))
    return t


def _fmt(x: Any, nd: int = 3) -> str:
    return f"{x:+.{nd}f}" if isinstance(x, (int, float)) else str(x)


class EALabDialog(QDialog):
    def __init__(self, parent, run_jobs: Callable[[List[Callable[[], str]]], bool]) -> None:
        super().__init__(parent)
        self.setWindowTitle("EA Lab: all MT5 terminals, Strategy Lab, EA self-improvement")
        self.resize(1250, 720)
        self.run_jobs = run_jobs
        lay = QVBoxLayout(self)
        self.cfg = EALabConfig.load()
        row = QHBoxLayout()
        self.checks = {}
        for name, label in (("monitor_enabled", "Scan all MT5 hourly"), ("lab_enabled", "Daily Strategy Lab"),
                            ("ea_auto_improve", "Auto-improve + redeploy EA"),
                            ("apply_insight_filter", "Apply cross-EA filter to AI"),
                            ("lab_auto_live", "Lab strategies trade live")):
            cb = QCheckBox(label)
            cb.setChecked(bool(getattr(self.cfg, name)))
            cb.stateChanged.connect(lambda _s, n=name, c=cb: self._set(n, c.isChecked()))
            row.addWidget(cb)
            self.checks[name] = cb
        row.addStretch()
        lay.addLayout(row)
        btns = QHBoxLayout()
        for text, jobs in (("Scan all MT5 now", [job_monitor]), ("Run Strategy Lab now", [job_lab]),
                           ("Improve + deploy EA now", [job_improve]),
                           ("Run everything now", [job_monitor, job_lab, job_improve])):
            b = QPushButton(text)
            b.clicked.connect(lambda _c=False, j=jobs: self._run(j))
            btns.addWidget(b)
        btns.addStretch()
        lay.addLayout(btns)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs)
        self.refresh()

    def _set(self, name: str, value: bool) -> None:
        self.cfg = EALabConfig.load()
        setattr(self.cfg, name, value)
        self.cfg.save()

    def _run(self, jobs) -> None:
        if self.run_jobs(jobs):
            self.status.setText("Running in background... results appear here and in logs/ea_lab.jsonl")
        else:
            self.status.setText("Another job is running; try again in a minute.")

    def show_results(self, lines: List[str]) -> None:
        self.status.setText(" | ".join(lines))
        self.refresh()

    def refresh(self) -> None:
        self.tabs.clear()
        a = _load(os.path.join("reports", "ea_analysis.json"))
        rows = []
        for e in a.get("eas", []):
            s, r = e["all"], e["last_30d"]
            rows.append([e["ea_name"], e["login"], e["server"], e["magic"], s.get("trades", 0),
                         f"{s.get('win_rate', 0) * 100:.1f}%", _fmt(s.get("expectancy_pct")),
                         f"[{_fmt(s.get('ci90_pct', [0, 0])[0])}, {_fmt(s.get('ci90_pct', [0, 0])[1])}]",
                         f"{s.get('profit_factor', 0):.2f}", _fmt(s.get("net_pct"), 2), _fmt(s.get("max_dd_pct"), 2),
                         _fmt(r.get("expectancy_pct")), s.get("verdict", "")])
        self.tabs.addTab(_table(["EA", "Login", "Server", "Magic", "Trades", "Win", "Exp %/trade", "90% CI",
                                 "PF", "Net %", "Max DD %", "Last 30d exp %", "Verdict"], rows), "EAs")
        txt = QTextEdit()
        txt.setReadOnly(True)
        txt.setText("\n".join(a.get("insights", [])) or "No analysis yet: press 'Scan all MT5 now'.")
        self.tabs.addTab(txt, "Insights")
        from ai_engine.strategy_lab import _read_log
        lab = list(reversed(_read_log()))[:300]
        self.tabs.addTab(_table(
            ["Date", "Strategy", "Today n", "Today R", "Dev OOS trades", "OOS exp R", "CI lo", "DSR", "Decision", "Status"],
            [[h.get("date"), h["key"], h.get("today_n"), _fmt(h.get("today_mean_r")),
              int(h["dev"].get("oos_trades", 0)), _fmt(h["dev"].get("net_expectancy_r")), _fmt(h["dev"].get("ci_lo")),
              f"{h['dev'].get('dsr', float('nan')):.3f}", h["decision"], h.get("status")] for h in lab]), "Strategy Lab")
        st = _load(os.path.join("config", "ea_learned_state.json"))
        hist = list(reversed(st.get("history", [])))
        w = QWidget()
        wl = QVBoxLayout(w)
        wl.addWidget(_table(["Version", "Deployed (UTC)", "Exit policy", "Rollback of"],
                            [[h["version"], datetime.fromtimestamp(h["deployed_epoch"], timezone.utc).strftime("%Y-%m-%d %H:%M"),
                              h.get("exit_policy"), h.get("rollback_of", "")] for h in hist]))
        cur = QTextEdit()
        cur.setReadOnly(True)
        cur.setText(hist[0]["mqh"] if hist else "No learned version deployed yet.")
        wl.addWidget(cur)
        self.tabs.addTab(w, "EA versions")
