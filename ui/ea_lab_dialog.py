"""EA Lab window: every MT5/EA, EA filter (GUARD / COPY), your own EAs, Strategy Lab, EA self-improvement.

Jobs run in the main account's background engine (``execution/lab_jobs.py``); this window only
writes settings / commands and shows results. All files are read from the main folder.
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List

from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QTabWidget, QTextEdit, QVBoxLayout, QWidget,
)

from core import profiles
from core.ea_lab_config import EALabConfig
from execution.engine import send_command
from execution.lab_jobs import due_jobs, job_improve, job_lab, job_monitor  # noqa: F401 - re-exported for tests


def _root(*parts: str) -> str:
    return os.path.join(profiles.root_dir(), *parts)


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
            item = QTableWidgetItem(str(v))
            txt = str(v).strip()
            if txt in ("BUY", "EDGE") or "SHADOW_PASS" in txt or (txt[:1] == "+" and txt[1:2].isdigit()):
                item.setForeground(QColor("#3DBE84"))
            elif txt in ("SELL",) or txt.startswith("LOSING") or (txt[:1] == "-" and txt[1:2].isdigit()):
                item.setForeground(QColor("#E0524D"))
            t.setItem(i, j, item)
    return t


def _note(text: str) -> QLabel:
    """Explanation text that wraps (a long unwrapped label would widen the whole window)."""
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    lbl.setStyleSheet("color: #A8A39A;")
    return lbl


def _fmt(x: Any, nd: int = 3) -> str:
    return f"{x:+.{nd}f}" if isinstance(x, (int, float)) else str(x)


def account_terminals() -> Dict[int, str]:
    """login -> terminal path, from the EA monitor database."""
    p = _root("database", "ea_performance.sqlite")
    if not os.path.isfile(p):
        return {}
    with sqlite3.connect(p) as c:
        return {int(a): str(t) for a, t in c.execute("SELECT login, terminal FROM accounts")}


def profile_for_login(login: int, create: bool = False) -> str | None:
    term = account_terminals().get(int(login))
    if not term:
        return None
    name = profiles.profile_for_terminal(term)
    if name is None and os.path.normcase(term).endswith(os.path.normcase(r"FTMO Global Markets MT5 Terminal\terminal64.exe")):
        name = profiles.DEFAULT_PROFILE
    if name is None and create:
        name = profiles.create_profile(f"acct{login}", term)["name"]
    return name


def set_filter(login: int, magic: int, ea_name: str, **values: Any) -> str:
    """Write the EA filter of (login, magic) into its account's profile (creating the profile if needed)."""
    from execution.ea_guard import load_filter, save_filter, source_defaults
    name = profile_for_login(login, create=True)
    if name is None:
        raise ValueError(f"terminal of account {login} unknown: run 'Scan all MT5 now' first")
    path = os.path.join(profiles.profile_dir(name), "config", "ea_filter.json")
    d = load_filter(path)
    src = d["sources"].setdefault(str(magic), source_defaults(ea_name))
    src.update(values)
    save_filter(d, path)
    return name


def get_filter(login: int, magic: int) -> Dict[str, Any]:
    from execution.ea_guard import load_filter
    name = profile_for_login(login)
    if name is None:
        return {}
    return load_filter(os.path.join(profiles.profile_dir(name), "config", "ea_filter.json"))["sources"].get(str(magic), {})


class _Worker(QThread):
    done = Signal(object)

    def __init__(self, fn: Callable[[], Any]) -> None:
        super().__init__()
        self.fn = fn

    def run(self) -> None:
        try:
            self.done.emit(self.fn())
        except Exception as exc:  # noqa: BLE001
            self.done.emit({"status": "ERROR", "error": f"{type(exc).__name__}: {exc}"})


class BacktestDialog(QDialog):
    def __init__(self, parent, name: str) -> None:
        super().__init__(parent)
        from execution.ea_tester import idle_terminals
        self.setWindowTitle(f"Backtest {name} (MT5 Strategy Tester)")
        form = QFormLayout(self)
        self.term = QComboBox()
        self.terms = idle_terminals()
        self.term.addItems([t["install_dir"] for t in self.terms])
        self.symbol, self.period = QLineEdit("EURUSD"), QComboBox()
        self.period.addItems(["M5", "M15", "M30", "H1", "H4", "D1"])
        self.period.setCurrentText("H1")
        self.date_from, self.date_to = QLineEdit("2024.01.01"), QLineEdit("2026.04.30")
        self.deposit = QDoubleSpinBox()
        self.deposit.setRange(100, 10_000_000)
        self.deposit.setValue(10000)
        form.addRow(QLabel("Runs on a terminal that is NOT open (MT5 allows one instance per install).\n"
                           "That terminal must have been logged in once so it can download history."))
        for label, w in (("Idle terminal", self.term), ("Symbol", self.symbol), ("Timeframe", self.period),
                         ("From (YYYY.MM.DD)", self.date_from), ("To", self.date_to), ("Deposit", self.deposit)):
            form.addRow(label, w)
        b = QPushButton("Run backtest")
        b.clicked.connect(self.accept)
        form.addRow(b)

    def params(self) -> Dict[str, Any]:
        return {"terminal": self.terms[self.term.currentIndex()], "symbol": self.symbol.text().strip(),
                "period": self.period.currentText(), "date_from": self.date_from.text().strip(),
                "date_to": self.date_to.text().strip(), "deposit": float(self.deposit.value())}


class EALabDialog(QDialog):
    def __init__(self, parent, run_jobs: Callable[[List[str]], bool]) -> None:
        super().__init__(parent)
        self.setWindowTitle("EA Lab: all MT5 terminals, EA filter, your EAs, Strategy Lab, EA self-improvement")
        self.resize(1300, 760)
        self.run_jobs = run_jobs
        self.workers: List[QThread] = []
        lay = QVBoxLayout(self)
        self.cfg_path = _root("config", "ea_lab.json")
        self.cfg = EALabConfig.load(self.cfg_path)
        row = QHBoxLayout()
        for name, label in (("monitor_enabled", "Scan all MT5 hourly"), ("lab_enabled", "Daily Strategy Lab"),
                            ("ea_auto_improve", "Auto-improve + redeploy AI EA"),
                            ("apply_insight_filter", "Cross-EA filter"), ("lab_auto_live", "Lab strategies trade live"),
                            ("news_filter_enabled", "News filter")):
            cb = QCheckBox(label)
            cb.setChecked(bool(getattr(self.cfg, name)))
            cb.stateChanged.connect(lambda _s, n=name, c=cb: self._set(n, c.isChecked()))
            row.addWidget(cb)
        row.addStretch()
        lay.addLayout(row)
        btns = QHBoxLayout()
        for text, jobs in (("Scan all MT5 now", ["monitor"]), ("Run Strategy Lab now", ["lab"]),
                           ("Improve + deploy AI EA now", ["improve"]), ("Run everything now", ["monitor", "lab", "improve"])):
            b = QPushButton(text)
            b.clicked.connect(lambda _c=False, j=jobs: self._run(j))
            btns.addWidget(b)
        r = QPushButton("Refresh")
        r.clicked.connect(self.refresh)
        btns.addWidget(r)
        btns.addStretch()
        lay.addLayout(btns)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs)
        self.refresh()

    # -- settings / jobs
    def _set(self, name: str, value: bool) -> None:
        self.cfg = EALabConfig.load(self.cfg_path)
        setattr(self.cfg, name, value)
        self.cfg.save(self.cfg_path)

    def _run(self, jobs: List[str]) -> None:
        self.run_jobs(jobs)
        self.status.setText(f"Requested {', '.join(jobs)} from the main engine. Results: logs/ea_lab.jsonl "
                            "(press Refresh in a minute).")

    def show_results(self, lines: List[str]) -> None:
        self.status.setText(" | ".join(lines))
        self.refresh()

    # -- tabs
    def refresh(self) -> None:
        cur = self.tabs.currentIndex()
        self.tabs.clear()
        a = _load(_root("reports", "ea_analysis.json"))
        self.tabs.addTab(self._tab_eas(a), "EAs")
        self.tabs.addTab(self._tab_filter(a), "EA Filter (GUARD / COPY)")
        self.tabs.addTab(self._tab_my_eas(), "My EAs")
        txt = QTextEdit()
        txt.setReadOnly(True)
        last = ""
        try:
            with open(_root("logs", "ea_lab.jsonl"), "r", encoding="utf-8") as f:
                last = f.readlines()[-1]
        except (OSError, IndexError):
            pass
        txt.setText("\n".join(a.get("insights", [])) + ("\n\nLast job: " + last if last else "")
                    or "No analysis yet: press 'Scan all MT5 now'.")
        self.tabs.addTab(txt, "Insights")
        self.tabs.addTab(self._tab_lab(), "Strategy Lab")
        self.tabs.addTab(self._tab_versions(), "AI EA versions")
        self.tabs.addTab(self._tab_guard_log(), "Guard log")
        if 0 <= cur < self.tabs.count():
            self.tabs.setCurrentIndex(cur)

    def _tab_eas(self, a: Dict[str, Any]) -> QWidget:
        rows = []
        for e in a.get("eas", []):
            s, r = e["all"], e["last_30d"]
            ci = s.get("ci90_pct", [0, 0])
            rows.append([e["ea_name"], e["login"], e["server"], e["magic"], s.get("trades", 0),
                         f"{s.get('win_rate', 0) * 100:.1f}%", _fmt(s.get("expectancy_pct")),
                         f"[{_fmt(ci[0])}, {_fmt(ci[1])}]", f"{s.get('profit_factor', 0):.2f}", _fmt(s.get("net_pct"), 2),
                         _fmt(s.get("max_dd_pct"), 2), _fmt(r.get("expectancy_pct")), s.get("verdict", "")])
        return _table(["EA", "Login", "Server", "Magic", "Trades", "Win", "Exp %/trade", "90% CI", "PF", "Net %",
                       "Max DD %", "Last 30d exp %", "Verdict"], rows)

    def _tab_filter(self, a: Dict[str, Any]) -> QWidget:
        from execution.ea_guard import MODES
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(_note(
            "Choose what the platform does with each EA's NEW trades (checked every 2 s, no AI EA needed):\n"
            "GUARD = close / reduce trades that fail the filters (news, avoid cells, losing EA, risk, circuit breaker, "
            "kill switch) on the same account.  COPY = leave the source alone; copy approved trades to the 'Copy to' "
            "account.  GUARD+COPY = both."))
        eas = [e for e in a.get("eas", []) if e["ea_name"] != "AI_Execution_Bridge"]
        accts = [p["name"] for p in profiles.list_profiles()]
        t = QTableWidget(len(eas), 8)
        t.setHorizontalHeaderLabels(["EA", "Login", "Magic", "Trades", "Verdict", "Mode", "Copy to", "Copy risk %"])
        t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        for i, e in enumerate(eas):
            cur = get_filter(e["login"], e["magic"])
            for j, v in enumerate((e["ea_name"], e["login"], e["magic"], e["all"].get("trades", 0), e["all"].get("verdict", ""))):
                item = QTableWidgetItem(str(v))
            txt = str(v).strip()
            if txt in ("BUY", "EDGE") or "SHADOW_PASS" in txt or (txt[:1] == "+" and txt[1:2].isdigit()):
                item.setForeground(QColor("#3DBE84"))
            elif txt in ("SELL",) or txt.startswith("LOSING") or (txt[:1] == "-" and txt[1:2].isdigit()):
                item.setForeground(QColor("#E0524D"))
            t.setItem(i, j, item)
            mode = QComboBox()
            mode.addItems(list(MODES))
            mode.setCurrentText(cur.get("mode", "OFF"))
            tgt = QComboBox()
            tgt.addItems(accts)
            tgt.setCurrentText(cur.get("copy_to", profiles.DEFAULT_PROFILE))
            risk = QDoubleSpinBox()
            risk.setRange(0.05, 5.0)
            risk.setSingleStep(0.05)
            risk.setValue(float(cur.get("copy_risk_pct", 0.5)))

            def save(_x=None, e=e, mode=mode, tgt=tgt, risk=risk) -> None:
                try:
                    acct = set_filter(e["login"], e["magic"], e["ea_name"], mode=mode.currentText(),
                                      copy_to=tgt.currentText(), copy_risk_pct=float(risk.value()))
                    self.status.setText(f"{e['ea_name']} ({e['login']}/{e['magic']}): {mode.currentText()} "
                                        f"- guard runs on account '{acct}'")
                except (ValueError, OSError) as exc:
                    QMessageBox.warning(self, "EA filter", str(exc))
            mode.currentTextChanged.connect(save)
            tgt.currentTextChanged.connect(save)
            risk.valueChanged.connect(save)
            t.setCellWidget(i, 5, mode)
            t.setCellWidget(i, 6, tgt)
            t.setCellWidget(i, 7, risk)
        lay.addWidget(t)
        return w

    def _tab_my_eas(self) -> QWidget:
        from execution.ea_shadow_tester import BT_REPORT
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(_note(
            "Upload your EA (.mq5 or .ex5). It does NOT need to be attached in any MT5: the platform backtests it on "
            "each account's own broker data (FTMO, Exness, ...) in a separate tester copy of that account's terminal "
            "(the live terminal keeps trading). Every trade goes into shadow validation: per strategy the same "
            "statistics and verdict as live EAs (EDGE -> SHADOW_PASS, LOSING -> BLOCK, else WATCH). The trades feed "
            "the EA analysis and the AI EA's learned rules, and the EA guard uses the verdicts when this EA trades live. "
            "Strategies with SHADOW_PASS are routed into the AI execution bridge of that account: a routed copy of "
            "your EA runs in a signal terminal with AutoTrading off and the AI bridge EA executes its entries."))
        row = QHBoxLayout()
        add = QPushButton("Upload my EA (tests on all accounts)...")
        add.setObjectName("primary")
        add.clicked.connect(self._add_ea)
        row.addWidget(add)
        again = QPushButton("Re-test selected EA")
        row.addWidget(again)
        row.addStretch()
        lay.addLayout(row)
        rep = _load(_root(BT_REPORT)).get("eas", {})
        rows, files = [], []
        for name, run in rep.items():
            for prof, acc in run.get("accounts", {}).items():
                base = [name, prof, f"{run.get('period')} {run.get('from')}-{run.get('to')}"]
                if acc.get("status") != "OK":
                    rows.append(base + ["ALL", "", acc.get("status"), "", "", "", "", acc.get("error", "")[:80]])
                    files.append(run.get("file"))
                    continue
                for strat, st in [("ALL", acc.get("all", {}))] + sorted(acc.get("strategies", {}).items()):
                    rows.append(base + [strat, st.get("magic") or "", st.get("trades", 0),
                                        "--" if st.get("win_rate") is None else f"{st['win_rate'] * 100:.0f}%",
                                        _fmt(st.get("net_pct"), 2) + "%" if st.get("net_pct") is not None else "--",
                                        _fmt(st.get("expectancy_pct")) + "%" if st.get("expectancy_pct") is not None else "--",
                                        "--" if st.get("profit_factor") is None else f"{st['profit_factor']:.2f}",
                                        f"{st.get('verdict', '')} {st.get('shadow', '')}".strip()])
                    files.append(run.get("file"))
        t = _table(["EA", "Account", "Test", "Strategy", "Magic", "Trades", "Win%", "Net % dep", "Avg/trade",
                    "PF", "Verdict / shadow"], rows)
        t.setSelectionBehavior(QTableWidget.SelectRows)
        again.clicked.connect(lambda: self._validate(files[t.currentRow()]) if 0 <= t.currentRow() < len(files)
                              else QMessageBox.information(self, "Re-test", "Select a row first."))
        lay.addWidget(t)
        return w

    def _add_ea(self) -> None:
        """Copy the EA into <root>/my_eas; the main engine backtests it on every account and routes what passes."""
        import shutil
        from execution.ea_shadow_tester import UPLOAD_DIR, forget
        path, _ = QFileDialog.getOpenFileName(self, "Your EA", "", "MT5 Expert (*.mq5 *.ex5)")
        if not path:
            return
        d = _root(UPLOAD_DIR)
        os.makedirs(d, exist_ok=True)
        dst = os.path.join(d, os.path.basename(path))
        if os.path.normcase(os.path.abspath(path)) != os.path.normcase(dst):
            shutil.copyfile(path, dst)
            src_dir = os.path.dirname(os.path.abspath(path))
            for f in os.listdir(src_dir):              # include files the EA may need
                if f.lower().endswith(".mqh"):
                    shutil.copyfile(os.path.join(src_dir, f), os.path.join(d, f))
        forget(dst)
        self._queue_test(os.path.basename(path))

    def _validate(self, path) -> None:
        """Re-test: forget the file's last test and queue it for the engine."""
        from execution.ea_shadow_tester import forget
        if not path or not os.path.isfile(path):
            QMessageBox.warning(self, "EA", f"File not found: {path}")
            return
        forget(path)
        self._queue_test(os.path.basename(path))

    def _queue_test(self, name: str) -> None:
        send_command(profiles.root_dir(), lab_jobs=["my_eas"])
        self.status.setText(
            f"{name}: queued. The main engine backtests it on every account ({', '.join(p['name'] for p in profiles.list_profiles())}) "
            "with each broker's own data, then routes the strategies that pass into the AI bridge. This takes a while "
            "(also when this window or the app is closed and reopened); results appear here. New or changed EAs "
            f"in {_root('my_eas')}, in any MT5's MQL5\Experts\MyEAs and attached in your accounts are re-tested by "
            "themselves every hour.")

    @staticmethod
    def _validate_summary(r: Dict[str, Any]) -> str:
        if r.get("status") == "ERROR":
            return f"Backtest failed: {r.get('error')}"
        parts = []
        for prof, acc in r.get("accounts", {}).items():
            a = acc.get("all", {})
            parts.append(f"{prof}: {acc.get('status')} {a.get('trades', 0)} trades, {a.get('verdict', acc.get('error', ''))}")
        routing = r.get("routing", {})
        if routing:
            parts.append("AI bridge: " + "; ".join(f"{k}: {v}" for k, v in routing.items()))
        return f"{r.get('ea')}: " + " | ".join(parts)

    def _backtest(self, name) -> None:
        from execution.ea_tester import backtest
        if not name:
            QMessageBox.information(self, "Backtest", "Select an EA row first.")
            return
        d = BacktestDialog(self, name)
        if not d.terms:
            QMessageBox.warning(self, "Backtest", "No idle MT5 terminal: close one terminal (not the trading ones) first.")
            return
        if not d.exec():
            return
        p = d.params()
        self.status.setText(f"Backtesting {name} on {p['terminal']['install_dir']} ({p['symbol']} {p['period']})... "
                            "the terminal opens, tests and closes by itself.")
        self._start(lambda: backtest(name, **p),
                    lambda r: (self.status.setText(f"Backtest {name}: {r.get('status')} {r.get('metrics', r.get('error', ''))}"),
                               self.refresh()))

    def _start(self, fn, on_done) -> None:
        wk = _Worker(fn)
        wk.done.connect(on_done)
        self.workers.append(wk)
        wk.start()

    def _tab_lab(self) -> QWidget:
        from ai_engine.strategy_lab import _read_log
        lab = list(reversed(_read_log(_root("database", "research", "strategy_lab.jsonl"))))[:300]
        return _table(
            ["Date", "Strategy", "Today n", "Today R", "Dev OOS trades", "OOS exp R", "CI lo", "DSR", "Decision", "Status"],
            [[h.get("date"), h["key"], h.get("today_n"), _fmt(h.get("today_mean_r")),
              int(h["dev"].get("oos_trades", 0)), _fmt(h["dev"].get("net_expectancy_r")), _fmt(h["dev"].get("ci_lo")),
              f"{h['dev'].get('dsr', float('nan')):.3f}", h["decision"], h.get("status")] for h in lab])

    def _tab_versions(self) -> QWidget:
        st = _load(_root("config", "ea_learned_state.json"))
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
        return w

    def _tab_guard_log(self) -> QWidget:
        rows = []
        for p in profiles.list_profiles():
            f = os.path.join(p["dir"], "logs", "ea_guard.jsonl")
            if not os.path.isfile(f):
                continue
            with open(f, "r", encoding="utf-8") as fh:
                for line in fh.readlines()[-200:]:
                    r = json.loads(line)
                    rows.append([r["utc"][:19], p["name"], r.get("ea"), r.get("magic"), r.get("symbol"),
                                 r.get("direction"), r.get("volume"), r.get("mode"), r.get("decision"),
                                 "; ".join(r.get("reasons", [])), r.get("result", ""), r.get("copy", "")])
        rows.sort(key=lambda x: x[0], reverse=True)
        return _table(["UTC", "Account", "EA", "Magic", "Symbol", "Dir", "Lots", "Mode", "Decision", "Reasons",
                       "Result", "Copy"], rows)
