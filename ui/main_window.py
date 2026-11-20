from __future__ import annotations
import json
import os
import re
from datetime import datetime, timezone
from typing import Dict, List, Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QSpinBox
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QListWidget, QStackedWidget, QLabel, QPushButton, QTableWidget,
    QTableWidgetItem, QHeaderView, QTextEdit, QComboBox, QMessageBox, QFrame
)

from core import profiles
from core.bridge_server import AtomicMQL5Bridge
from core.feature_flags import is_enabled
from execution import autopilot, kill_switch
from execution.engine import read_json, send_command
from ui.accounts_dialog import AccountsDialog
from ui import ea_lab_dialog
from ui.setup_wizard import PlatformSetupWizard
from ui.supervisor import Supervisor
from ui import theme


class MultiPairAITradingMainWindow(QMainWindow):
    """
    PHASE 9 & 10: PROFESSIONAL 15-SECTION WINDOWS DESKTOP APPLICATION
    Application Name: MULTI-PAIR AI TRADING PLATFORM
    """

    SECTION_TITLES = [
        "1. Overview",
        "2. Live Market",
        "3. Currency Pair Scanner",
        "4. AI Intelligence",
        "5. Strategy Manager",
        "6. Portfolio Risk",
        "7. Active Trades",
        "8. Trade History",
        "9. Historical Data Center",
        "10. Backtesting",
        "11. Model Training",
        "12. Model Performance",
        "13. Execution Monitor",
        "14. FTMO Account Settings",
        "15. General Settings",
    ]

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("MULTI-PAIR AI TRADING PLATFORM — v9.10 Autonomous FTMO Edition")
        self.resize(1480, 880)
        self.base_title = self.windowTitle()
        # Every account runs in a background engine (no window); this window views / controls one of them
        self.supervisor = Supervisor()
        self.bridge = AtomicMQL5Bridge(profiles.current_bridge_dir())
        self.ap_state = autopilot.AutopilotState.load()
        self.lab_dialog = None
        self._switching = False

        self._apply_dark_theme()
        self._build_ui()
        self._sync_profile_widgets()
        self.refresh_all_views()
        self.supervisor.ensure()

        # 3-second UI refresh + engine supervision
        self.ui_timer = QTimer(self)
        self.ui_timer.timeout.connect(self._on_timer_tick)
        self.ui_timer.start(3000)

    def _apply_dark_theme(self) -> None:
        # Luxury terminal identity (obsidian + champagne gold) on every window and dialog: ui/theme.py
        theme.apply()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QHBoxLayout(central)
        main_layout.setContentsMargins(12, 12, 0, 12)
        main_layout.setSpacing(0)

        # Left Navigation Sidebar (15 Sections) under the brand
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(226)
        theme.depth(sidebar, 3)
        sb = QVBoxLayout(sidebar)
        sb.setContentsMargins(12, 22, 8, 14)
        sb.setSpacing(2)
        brand = QLabel("MULTI-PAIR AI")
        brand.setObjectName("brand")
        brand_sub = QLabel("TRADING PLATFORM")
        brand_sub.setObjectName("brandSub")
        sb.addWidget(brand)
        sb.addWidget(brand_sub)
        sb.addSpacing(12)
        rule = QFrame()
        rule.setObjectName("brandRule")
        sb.addWidget(rule)
        sb.addSpacing(10)
        self.nav_list = QListWidget()
        self.nav_list.setObjectName("nav")
        for title in self.SECTION_TITLES:
            self.nav_list.addItem(title)
        sb.addWidget(self.nav_list, stretch=1)

        # Right Content Area
        right_container = QWidget()
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(16, 14, 16, 12)
        right_layout.setSpacing(10)

        # Hero bar (raised): account + live status, then the actions and your daily trade limit
        hero = QFrame()
        hero.setObjectName("hero")
        theme.depth(hero, 3)
        hl = QVBoxLayout(hero)
        hl.setContentsMargins(16, 12, 16, 12)
        hl.setSpacing(10)
        head_row = QHBoxLayout()
        acc_lbl = QLabel("ACCOUNT")
        acc_lbl.setObjectName("fieldLabel")
        head_row.addWidget(acc_lbl)
        self.acct_combo = QComboBox()
        self.acct_combo.setMinimumWidth(140)
        self._fill_account_combo()
        self.acct_combo.currentTextChanged.connect(self.switch_profile)
        head_row.addWidget(self.acct_combo)
        head_row.addSpacing(10)
        self.lbl_top_banner = QLabel("MULTI-PAIR AI TRADING PLATFORM")
        self.lbl_top_banner.setObjectName("banner")
        self.lbl_top_banner.setMinimumWidth(10)
        head_row.addWidget(self.lbl_top_banner, stretch=1)
        self.dot_engine = QLabel("●")
        self.pulse = theme.Pulse(self.dot_engine, self)
        head_row.addWidget(self.dot_engine)
        self.lbl_autopilot = QLabel("")
        self.lbl_autopilot.setObjectName("status")
        self.lbl_autopilot.setMinimumWidth(10)
        self.lbl_autopilot.setWordWrap(True)
        self.lbl_autopilot.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        head_row.addWidget(self.lbl_autopilot, stretch=2)
        hl.addLayout(head_row)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)

        btn_accounts = QPushButton("Accounts")
        btn_accounts.clicked.connect(self.open_accounts)
        top_bar.addWidget(btn_accounts)

        btn_lab = QPushButton("EA Lab")
        btn_lab.setObjectName("lab")
        btn_lab.clicked.connect(self.open_ea_lab)
        top_bar.addWidget(btn_lab)

        btn_wizard = QPushButton("Setup Wizard")
        btn_wizard.clicked.connect(self.open_setup_wizard)
        top_bar.addWidget(btn_wizard)

        btn_scan = QPushButton("AI Scan Now")
        btn_scan.setObjectName("scan")
        btn_scan.setToolTip("Run one full cycle now: fresh candles -> AI scan -> publish fresh AUTHORIZED signals")
        btn_scan.clicked.connect(self.run_live_ai_scan_pipeline)
        top_bar.addWidget(btn_scan)

        btn_publish = QPushButton("Publish Signals")
        btn_publish.setObjectName("publish")
        btn_publish.setToolTip("Publish AUTHORIZED signals to this account's bridge (runs a fresh cycle)")
        btn_publish.clicked.connect(self.publish_authorized_signals_to_mql5)
        top_bar.addWidget(btn_publish)

        self.btn_autopilot = QPushButton()
        self.btn_autopilot.setObjectName("autopilot")
        self.btn_autopilot.clicked.connect(self.toggle_autopilot)
        top_bar.addWidget(self.btn_autopilot)
        top_bar.addStretch()

        # Your daily trade limit for this account (AI, lab, copy and routed EA entries all count)
        lim_lbl = QLabel("MAX TRADES / DAY")
        lim_lbl.setObjectName("fieldLabel")
        top_bar.addWidget(lim_lbl)
        self.spin_trades = QSpinBox()
        self.spin_trades.setRange(0, 500)
        self.spin_trades.setSpecialValueText("No limit")
        self.spin_trades.setToolTip("Most new trades this account may open per trading day (resets at midnight "
                                    "Prague time, like FTMO's daily loss). 0 = no limit. Counts AI scan, lab, "
                                    "COPY and routed EA entries.")
        self.spin_trades.setMinimumWidth(96)
        self.spin_trades.valueChanged.connect(self._on_trade_limit_changed)
        top_bar.addWidget(self.spin_trades)
        self.lbl_trades_used = QLabel("")
        self.lbl_trades_used.setObjectName("limitUsed")
        top_bar.addWidget(self.lbl_trades_used)
        top_bar.addSpacing(8)

        if is_enabled("gui_kill_switch"):
            self.btn_kill = QPushButton()
            self.btn_kill.setObjectName("kill")
            self.btn_kill.clicked.connect(self.toggle_kill_switch)
            top_bar.addWidget(self.btn_kill)
            self._refresh_kill_button()

        hl.addLayout(top_bar)
        right_layout.addWidget(hero)

        self.stack = QStackedWidget()
        right_layout.addWidget(self.stack)

        # Create all 15 Section Pages
        self.pages: List[QWidget] = []
        self.tables: Dict[int, QTableWidget] = {}
        self.text_views: Dict[int, QTextEdit] = {}

        for idx, sec_title in enumerate(self.SECTION_TITLES):
            page = QWidget()
            p_layout = QVBoxLayout(page)

            kicker = QLabel(f"SECTION {idx + 1:02d}")
            kicker.setObjectName("pageKicker")
            p_layout.addWidget(kicker)
            hdr = QLabel(sec_title.split(". ", 1)[-1])
            hdr.setObjectName("pageTitle")
            p_layout.addWidget(hdr)

            if idx == 0:
                # 1. Overview Dashboard Cards + Summary Table
                self.overview_grid = QGridLayout()
                self.card_labels: Dict[str, QLabel] = {}
                card_keys = [
                    ("broker", "Connected Broker"),
                    ("account", "Account Login & Type"),
                    ("balance", "Balance (USD)"),
                    ("equity", "Equity (USD)"),
                    ("floating", "Floating P/L"),
                    ("margin", "Margin / Free Margin"),
                    ("daily_dd", "FTMO Daily Drawdown"),
                    ("max_dd", "FTMO Max Drawdown"),
                    ("pairs", "Discovered Forex Pairs"),
                    ("ai_status", "AI Engine & Bridge Status"),
                ]
                for c_idx, (k, title_txt) in enumerate(card_keys):
                    frame = QFrame()
                    frame.setObjectName("card")
                    theme.depth(frame, 2)
                    fl = QVBoxLayout(frame)
                    fl.setContentsMargins(14, 10, 14, 12)
                    fl.setSpacing(4)
                    t_lbl = QLabel(title_txt.upper())
                    t_lbl.setObjectName("cardTitle")
                    v_lbl = QLabel("--")
                    v_lbl.setObjectName("cardValue")
                    v_lbl.setMinimumWidth(10)
                    if k in ("broker", "account", "ai_status", "pairs"):
                        v_lbl.setProperty("accent", "true")
                    fl.addWidget(t_lbl)
                    fl.addWidget(v_lbl)
                    self.card_labels[k] = v_lbl
                    self.overview_grid.addWidget(frame, c_idx // 5, c_idx % 5)
                self.overview_grid.setSpacing(12)
                p_layout.addLayout(self.overview_grid)

            if idx == 12:
                # 13. Execution Monitor controls
                ctrl_row = QHBoxLayout()
                ctrl_row.addWidget(QLabel("Execution Authority Mode:"))
                self.mode_combo = QComboBox()
                self.mode_combo.addItems(["SHADOW_VALIDATION_ONLY", "LIMITED_DEMO_AUTO_EXECUTION"])
                self.mode_combo.currentTextChanged.connect(self._on_execution_mode_changed)
                ctrl_row.addWidget(self.mode_combo)
                ctrl_row.addStretch()
                p_layout.addLayout(ctrl_row)

            tbl = QTableWidget()
            tbl.setAlternatingRowColors(True)
            tbl.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
            p_layout.addWidget(tbl, stretch=3)
            self.tables[idx] = tbl

            log_box = QTextEdit()
            log_box.setReadOnly(True)
            log_box.setMaximumHeight(165)
            p_layout.addWidget(log_box, stretch=1)
            self.text_views[idx] = log_box

            self.stack.addWidget(page)
            self.pages.append(page)

        self.nav_list.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.nav_list.currentRowChanged.connect(lambda i: theme.fade_in(self.stack.widget(i)))
        self.nav_list.setCurrentRow(0)

        main_layout.addWidget(sidebar)
        main_layout.addWidget(right_container, stretch=1)

    # ------------------------------------------------------------------ accounts (one window, many engines)

    def _fill_account_combo(self) -> None:
        names = [p["name"] for p in profiles.list_profiles()]
        self.acct_combo.blockSignals(True)
        self.acct_combo.clear()
        self.acct_combo.addItems(names)
        self.acct_combo.setCurrentText(profiles.active_profile())
        self.acct_combo.blockSignals(False)

    def open_accounts(self) -> None:
        AccountsDialog(self).exec()
        self._fill_account_combo()
        self.supervisor.ensure()

    def switch_profile(self, name: str) -> None:
        """View / control another account in this window (its engine keeps running in the background)."""
        if not name or name == profiles.active_profile():
            return
        profiles.activate(["--profile", name])
        self.bridge = AtomicMQL5Bridge(profiles.current_bridge_dir())
        self.ap_state = autopilot.AutopilotState.load()
        self._sync_profile_widgets()
        self.refresh_all_views()
        self.supervisor.ensure()

    def _sync_profile_widgets(self) -> None:
        name = profiles.active_profile()
        env = read_json(os.path.join("config", "settings.json")).get("environment", {})
        self.setWindowTitle(f"{self.base_title}  [Account: {name}]")
        self.bridge.execution_mode = self.ap_state.execution_mode
        if hasattr(self, "mode_combo"):
            self.mode_combo.blockSignals(True)
            self.mode_combo.setCurrentText(self.ap_state.execution_mode)
            self.mode_combo.blockSignals(False)
        self.lbl_top_banner.setText(f"{name.upper()} | {os.path.basename(os.path.dirname(env.get('mt5_terminal_path', '')))} | "
                                    f"Mode: {self.ap_state.execution_mode}")
        if hasattr(self, "acct_combo") and self.acct_combo.currentText() != name:
            self.acct_combo.blockSignals(True)
            self.acct_combo.setCurrentText(name)
            self.acct_combo.blockSignals(False)
        self._refresh_autopilot_widgets()
        if hasattr(self, "btn_kill"):
            self._refresh_kill_button()

    def _on_execution_mode_changed(self, new_mode: str) -> None:
        # The account's engine reads the mode from its autopilot.json every second
        self.ap_state = autopilot.AutopilotState.load()
        self.ap_state.execution_mode = new_mode
        self.ap_state.save()
        self.bridge.execution_mode = new_mode
        self._sync_profile_widgets()

    def _on_timer_tick(self) -> None:
        self.supervisor.ensure()
        self.ap_state = autopilot.AutopilotState.load()
        self._refresh_autopilot_widgets()
        if hasattr(self, "btn_kill"):
            self._refresh_kill_button()

    # ------------------------------------------------------------------ EA Lab (runs in the main account's engine)

    def open_ea_lab(self) -> None:
        self.lab_dialog = ea_lab_dialog.EALabDialog(self, self.start_lab_jobs)
        self.lab_dialog.show()

    def start_lab_jobs(self, job_names) -> bool:
        send_command(profiles.root_dir(), lab_jobs=list(job_names))
        return True

    # ------------------------------------------------------------------ autopilot (state file; the engine runs it)

    def _refresh_autopilot_widgets(self) -> None:
        if not hasattr(self, "btn_autopilot"):
            return
        stat = read_json(os.path.join("logs", "engine_status.json"))
        running = self.supervisor.running(profiles.active_profile(), "engine")
        last = stat.get("last_cycle") or {}
        if last:
            t = str(last.get("started_utc", ""))[11:16]
            last_txt = (f"{t} UTC: {last.get('authorized', 0)} authorized, {last.get('published', 0)} published"
                        if last.get("status") == "OK" else f"{t} UTC: {last.get('status')} {last.get('reason', '')[:60]}")
            notes = last.get("notes") or []
            if notes:
                last_txt += f" ({notes[0]})"
        else:
            last_txt = "no cycle yet"
        eng = "engine OK" if running else "engine starting..."
        if stat.get("cycle_running"):
            eng = "scanning..."
        self.pulse.set_state("busy" if stat.get("cycle_running") else "running" if running else "stopped")
        self._refresh_trade_limit()
        if self.ap_state.enabled:
            self.btn_autopilot.setText("Autopilot ON (Stop)")
            theme.set_prop(self.btn_autopilot, "state", "on")
            nxt = datetime.fromtimestamp(autopilot.next_cycle_epoch(datetime.now(timezone.utc).timestamp())).strftime("%H:%M:%S")
            self.lbl_autopilot.setText(f"{eng} | next {nxt} | last {last_txt}")
        else:
            self.btn_autopilot.setText("Start Autopilot")
            theme.set_prop(self.btn_autopilot, "state", "off")
            self.lbl_autopilot.setText(f"{eng} | last {last_txt}")

    def _set_live_card(self, key: str, text: str, value: float) -> None:
        """4D: a value that moved flashes green / red for a moment (not on an account switch)."""
        lbl = self.card_labels[key]
        prev = getattr(self, "_card_prev", {}).get((profiles.active_profile(), key))
        lbl.setText(text)
        if prev is not None and abs(value - prev) > 1e-9:
            theme.flash(lbl, "up" if value > prev else "down")
        self.__dict__.setdefault("_card_prev", {})[(profiles.active_profile(), key)] = value

    def _refresh_trade_limit(self) -> None:
        from execution import trade_limit
        lim = int(self.ap_state.max_trades_per_day or 0)
        if not self.spin_trades.hasFocus() and self.spin_trades.value() != lim:
            self.spin_trades.blockSignals(True)
            self.spin_trades.setValue(lim)
            self.spin_trades.blockSignals(False)
        used = trade_limit.used_today()
        self.lbl_trades_used.setText(f"today {used} / {lim if lim else 'no limit'}")
        theme.set_prop(self.lbl_trades_used, "state",
                       "full" if lim and used >= lim else "near" if lim and used >= 0.8 * lim else "")

    def _on_trade_limit_changed(self, value: int) -> None:
        # Saved in this account's config/autopilot.json; its engine reads it before every publish
        self.ap_state = autopilot.AutopilotState.load()
        self.ap_state.max_trades_per_day = int(value)
        self.ap_state.save()
        self._refresh_trade_limit()

    def toggle_autopilot(self) -> None:
        self.ap_state = autopilot.AutopilotState.load()
        if self.ap_state.enabled:
            self.ap_state.enabled = False
        else:
            mode = self.ap_state.execution_mode
            msg = (f"Account: {profiles.active_profile()}\nExecution mode: {mode}\n\n"
                   "Every 15 minutes, just after each M15 candle closes, this account's engine will:\n"
                   "  1. refresh account + closed candles from MT5,\n"
                   "  2. run the AI scan,\n"
                   f"  3. publish up to {self.ap_state.max_signals_per_cycle} AUTHORIZED signals built on the latest candle.\n\n"
                   "It skips when the kill switch is on, the EA heartbeat is stale, the EA loss floor is active, "
                   "or the market is closed. It keeps running after an app restart until you press Stop.")
            if mode != "SHADOW_VALIDATION_ONLY":
                msg += "\n\nLIMITED mode: the EA WILL open real orders on this account."
            if QMessageBox.question(self, "Start Autopilot", msg) != QMessageBox.Yes:
                return
            self.ap_state.enabled = True
        self.ap_state.save()
        self._refresh_autopilot_widgets()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        # App closed = no trading: stop every account engine and EA guard
        self.ui_timer.stop()
        self.supervisor.stop_all()
        super().closeEvent(event)

    def _refresh_kill_button(self) -> None:
        st = kill_switch.status(self.bridge.bridge_dir)
        if st.get("block_entries"):
            self.btn_kill.setText("KILL ON (Release)")
            theme.set_prop(self.btn_kill, "state", "on")
        else:
            self.btn_kill.setText("Kill Switch")
            theme.set_prop(self.btn_kill, "state", "off")

    def toggle_kill_switch(self) -> None:
        """Phase 3.5: block new entries (optionally flatten) via KILL_SWITCH.json, honoured by EA v9.70+."""
        if kill_switch.status(self.bridge.bridge_dir).get("block_entries"):
            if QMessageBox.question(self, "Release kill switch", "Allow new entries again?") == QMessageBox.Yes:
                kill_switch.release(self.bridge.bridge_dir)
        else:
            box = QMessageBox(self)
            box.setWindowTitle("Kill switch")
            box.setText("Block all new entries?\n\n"
                        "'Block + Flatten' also closes every AI position (magic 960000-969999).")
            block = box.addButton("Block entries", QMessageBox.AcceptRole)
            flat = box.addButton("Block + Flatten", QMessageBox.DestructiveRole)
            box.addButton(QMessageBox.Cancel)
            box.exec()
            if box.clickedButton() in (block, flat):
                kill_switch.engage("GUI button", flatten=box.clickedButton() is flat, bridge_dir=self.bridge.bridge_dir)
        self._refresh_kill_button()

    @staticmethod
    def _load_json(path: str) -> Dict[str, Any]:
        if not os.path.isfile(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                return json.load(f)
        except Exception:
            return {}

    @staticmethod
    def _populate_table(tbl: QTableWidget, headers: List[str], rows: List[List[Any]]) -> None:
        tbl.clear()
        tbl.setColumnCount(len(headers))
        tbl.setHorizontalHeaderLabels(headers)
        tbl.setRowCount(len(rows))
        for r_idx, r_data in enumerate(rows):
            for c_idx, val in enumerate(r_data):
                item = QTableWidgetItem(str(val))
                item.setFlags(item.flags() ^ Qt.ItemIsEditable)
                txt = str(val).strip()
                # Bullish / bearish stay unmistakable: green and red, never gold
                if txt in ("BUY", "LONG") or re.match(r"^\+\$?\d", txt):
                    item.setForeground(QColor(theme.PROFIT))
                elif txt in ("SELL", "SHORT") or re.match(r"^-\$?\d", txt):
                    item.setForeground(QColor(theme.LOSS))
                elif txt.startswith("REJECT"):
                    item.setForeground(QColor(theme.MUTED))
                tbl.setItem(r_idx, c_idx, item)

    def _attached_ea_view(self, attached: List[Dict[str, Any]], acct: Dict[str, Any]):
        """Per-strategy table of the EAs attached in this account's terminal + guard activity."""
        from execution.ea_guard import LOG_FILE, load_filter
        login = int(acct.get("login", 0) or 0)
        ana = self._load_json(os.path.join(profiles.root_dir(), "reports", "ea_analysis.json"))
        stats = {int(e["magic"]): e for e in ana.get("eas", []) if int(e.get("login", 0)) == login}
        sources = load_filter().get("sources", {})
        guard: Dict[int, Dict[str, int]] = {}
        recent: List[Dict[str, Any]] = []
        try:
            with open(LOG_FILE, "r", encoding="utf-8") as f:
                for line in f.readlines()[-2000:]:
                    rec = json.loads(line)
                    g = guard.setdefault(int(rec.get("magic", 0)), {})
                    g[rec.get("decision", "?")] = g.get(rec.get("decision", "?"), 0) + 1
                    recent.append(rec)
        except (OSError, ValueError):
            pass

        def pct(v, nd=2):
            return "--" if v is None else f"{v:+.{nd}f}%"

        rows = []
        for ea in attached:
            for s in ea["strategies"]:
                st = (stats.get(s["magic"]) or {}).get("all", {})
                g = guard.get(s["magic"], {})
                pf = st.get("profit_factor")
                rows.append([
                    s["label"], s["magic"], sources.get(str(s["magic"]), {}).get("mode", "OFF"),
                    st.get("trades", 0), "--" if st.get("win_rate") is None else f"{st['win_rate'] * 100:.0f}%",
                    pct(st.get("net_pct")), pct(st.get("expectancy_pct"), 3),
                    "--" if pf is None else ("inf" if pf == float("inf") else f"{pf:.2f}"),
                    st.get("verdict", "no closed trades yet"),
                    f"{g.get('ALLOW', 0)} / {g.get('CLOSE', 0)} / {g.get('REDUCE', 0)}"])
        lines = []
        for ea in attached:
            lines.append(f"EA '{ea['name']}' on {ea['symbol']} {ea['timeframe']} (terminal: {os.path.basename(os.path.dirname(self._load_json('config/settings.json').get('environment', {}).get('mt5_terminal_path', '')))})")
            lines += ["  " + d for d in ea.get("description", [])[:12]]
            keys = [k for k in ea.get("inputs", {}) if re.search(r"risk|lot|loss|basket|reward|symbols", k, re.I)]
            if keys:
                lines.append("  Settings: " + ", ".join(f"{k}={ea['inputs'][k]}" for k in keys[:14]))
            lines.append("  Source: " + (ea.get("source") or "only .ex5 found (compiled)"))
        lines.append("")
        lines.append("Every new trade of these strategies is checked by the EA guard (news, kill switch, daily loss, "
                      "risk per trade, losing-strategy verdict). Change a strategy's mode in EA Lab -> EA Filter.")
        if recent:
            lines.append("Last guard decisions:")
            for r in recent[-8:][::-1]:
                lines.append(f"  {str(r.get('utc', ''))[:19]}  {r.get('ea', r.get('magic'))}  {r.get('symbol')} "
                             f"{r.get('direction')} {r.get('volume')}  -> {r.get('decision')} {', '.join(r.get('reasons', []))}")
        headers = ["Strategy", "Magic", "Guard", "Trades 90d", "Win%", "Net % bal", "Avg/trade", "PF", "Verdict", "Guard ok/close/cut"]
        return headers, rows, "\n".join(lines)

    def open_setup_wizard(self) -> None:
        wiz = PlatformSetupWizard(self)
        if wiz.exec():
            self.refresh_all_views()

    def run_live_ai_scan_pipeline(self) -> None:
        """Ask this account's engine to run one full cycle now (refresh, scan, publish fresh signals)."""
        send_command(os.getcwd(), run_now=True)
        QMessageBox.information(self, "Scan requested",
                                f"The {profiles.active_profile()} engine is running a cycle now "
                                "(fresh candles -> AI scan -> publish fresh AUTHORIZED signals).\n"
                                "The result appears next to the Autopilot button in about 2 minutes.")

    def publish_authorized_signals_to_mql5(self) -> None:
        if kill_switch.status(self.bridge.bridge_dir).get("block_entries"):
            QMessageBox.warning(self, "Kill switch", "Kill switch is ON - nothing published.")
            return
        # Publishing is part of the cycle: signals are only valid on the candle they were built on
        self.run_live_ai_scan_pipeline()

    def refresh_all_views(self) -> None:
        p2 = self._load_json("reports/phase2_broker_audit.json")
        p3 = self._load_json("reports/phase3_datacenter_report.json")
        p4 = self._load_json("reports/phase4_strategy_audit.json")
        p5 = self._load_json("reports/phase5_ai_intelligence_report.json")
        p67 = self._load_json("reports/phase6_7_backtest_and_risk_report.json")
        reg = self._load_json("models/model_registry.json")
        ftmo_cfg = self._load_json("config/ftmo_rules.json")
        settings_cfg = self._load_json("config/settings.json")

        acct = p2.get("readiness", {}).get("account", {})
        ftmo_st = p67.get("ftmo_cest_status", {})
        eligible_syms = p2.get("eligible_forex_symbols", [])
        opps = p5.get("evaluated_opportunities", [])

        # --- TAB 0: 1. OVERVIEW ---
        if hasattr(self, "card_labels"):
            bal = float(acct.get("balance", 0.0))
            eq = float(acct.get("equity", 0.0))
            flt = eq - bal
            self.card_labels["broker"].setText(str(acct.get("company", "FTMO Global Markets")))
            self.card_labels["account"].setText(f"{acct.get('login', '--')} ({'DEMO' if acct.get('is_demo', True) else 'LIVE'})")
            self._set_live_card("balance", f"${bal:,.2f}", bal)
            self._set_live_card("equity", f"${eq:,.2f}", eq)
            self._set_live_card("floating", f"${flt:+,.2f}", flt)
            theme.set_prop(self.card_labels["floating"], "sign", "up" if flt > 0 else "down" if flt < 0 else "")
            self.card_labels["margin"].setText(f"${acct.get('margin', 0.0):,.0f} / ${acct.get('margin_free', 0.0):,.0f}")
            self.card_labels["daily_dd"].setText(f"{ftmo_st.get('daily_loss_pct', 0.0):.2f}% / {ftmo_st.get('internal_daily_stop_pct', 3.8):.1f}%")
            self.card_labels["max_dd"].setText(f"{ftmo_st.get('overall_loss_pct', 0.0):.2f}% / {ftmo_st.get('internal_max_stop_pct', 8.0):.1f}%")
            self.card_labels["pairs"].setText(f"{len(eligible_syms)} Active Forex Pairs")
            self.card_labels["ai_status"].setText(f"ONLINE ({reg.get('active_version', 'v1.0')})")

        ov_rows = []
        for item in opps[:12]:
            c = item.get("consensus", {})
            pr = item.get("prediction", {})
            rg = item.get("regime", {})
            ov_rows.append([
                c.get("symbol"), c.get("timeframe"), c.get("final_action"),
                f"{c.get('buy_votes', 0)}B / {c.get('sell_votes', 0)}S",
                rg.get("primary_regime"), f"{pr.get('calibrated_win_prob', 0.0)*100:.1f}%",
                f"{pr.get('expected_return_r', 0.0):+.2f}R", pr.get("signal_quality_grade"),
                item.get("authorized_lots", 0.0), item.get("portfolio_status")
            ])
        attached = self._load_json("reports/attached_eas.json").get("eas", [])
        if attached and not ov_rows:
            # No AI scan on this account: show the user's own EA, read from its terminal, and its analysis
            headers, rows, text = self._attached_ea_view(attached, acct)
            self._populate_table(self.tables[0], headers, rows)
            self.text_views[0].setText(text)
            if hasattr(self, "card_labels"):
                self.card_labels["ai_status"].setText("Guarding: " + ", ".join(e["name"] for e in attached)[:40])
        else:
            self._populate_table(
                self.tables[0],
                ["Symbol", "TF", "Direction", "Votes", "Regime", "WinProb", "Exp(R)", "Grade", "Lots", "Portfolio Auth"],
                ov_rows,
            )
            self.text_views[0].setText(json.dumps(ftmo_st, indent=2))

        # --- TAB 1: 2. LIVE MARKET ---
        lm_rows = [
            [
                s["broker_symbol"], s["canonical_pair"], s["asset_class"], s["digits"],
                s["bid"], s["ask"], f"{s['spread_pips']:.2f}", s["tick_size"],
                f"${s['tick_value']:.2f}", s["volume_min"], s["filter_reason"]
            ]
            for s in eligible_syms
        ]
        self._populate_table(
            self.tables[1],
            ["BrokerSym", "Pair", "Class", "Digits", "Bid", "Ask", "Spread(Pips)", "TickSize", "TickVal", "MinLot", "Status"],
            lm_rows,
        )
        self.text_views[1].setText(f"Total Broker Symbols Audited: {sum(p2.get('asset_class_counts', {}).values())} | Eligible Forex Universe: {len(eligible_syms)}")

        # --- TAB 2: 3. CURRENCY PAIR SCANNER ---
        sc_rows = []
        for item in opps:
            c = item.get("consensus", {})
            rg = item.get("regime", {})
            pr = item.get("prediction", {})
            sc_rows.append([
                c.get("symbol"), c.get("timeframe"), c.get("final_action"),
                rg.get("primary_regime"), c.get("lead_strategy_id"),
                c.get("entry_price"), c.get("original_sl_price"), c.get("tp_price"),
                f"{pr.get('calibrated_win_prob', 0.0)*100:.1f}%", pr.get("signal_quality_grade"),
                item.get("portfolio_status")
            ])
        self._populate_table(
            self.tables[2],
            ["Symbol", "TF", "Direction", "Regime", "Lead Strategy", "Entry", "Orig SL", "TP (1:3)", "AI WinProb", "Grade", "Eligibility"],
            sc_rows,
        )
        self.text_views[2].setText("Scanner evaluates all 60 strategies across all 28 Forex pairs on every closed M15 and H1 bar.")

        # --- TAB 3: 4. AI INTELLIGENCE ---
        ai_rows = []
        for item in opps:
            c = item.get("consensus", {})
            rg = item.get("regime", {})
            pa = item.get("price_action", {})
            pr = item.get("prediction", {})
            ai_rows.append([
                c.get("symbol"), c.get("timeframe"), rg.get("primary_regime"),
                rg.get("volatility_state"), pa.get("swing_structure"), pa.get("bos_detected"),
                pa.get("liquidity_sweep"), f"{pr.get('calibrated_win_prob', 0.0)*100:.1f}%",
                f"{pr.get('expected_return_r', 0.0):+.2f}R", f"{pr.get('brier_score_oos', 0.0):.4f}",
                pr.get("signal_quality_grade")
            ])
        self._populate_table(
            self.tables[3],
            ["Symbol", "TF", "Regime (M1)", "Volatility", "Swing (M2)", "BOS", "Sweep", "Calib Prob (M4)", "Exp(R)", "OOS Brier", "Grade"],
            ai_rows,
        )
        self.text_views[3].setText(json.dumps(p5.get("self_improvement_results", []), indent=2))

        # --- TAB 4: 5. STRATEGY MANAGER ---
        top_strats = p4.get("top_25_strategy_performers", [])
        sm_rows = [
            [
                r["broker_symbol"], r["timeframe"], r["strategy_id"], r["strategy_name"],
                r["concept_group"], r["total_trades"], f"{r['win_rate_pct']:.1f}%",
                f"{r['profit_factor']:.2f}", f"{r['expectancy_r']:+.3f}R",
                f"{r['net_r']:+.2f}R", f"{r['trust_weight']:.2f}x"
            ]
            for r in top_strats
        ]
        self._populate_table(
            self.tables[4],
            ["Symbol", "TF", "Strat ID", "Strategy Name", "Concept Group", "Trades", "Win%", "PF", "Expectancy", "Net(R)", "Trust Weight"],
            sm_rows,
        )
        self.text_views[4].setText(f"Total Strategy-Pair Combinations Audited: {p4.get('total_strategy_pair_evaluations', 840)} | Profitable Setups: {p4.get('profitable_strategy_pair_count', 0)}")

        # --- TAB 5: 6. PORTFOLIO RISK ---
        ccy_exp = p5.get("net_currency_exposure_pct", {})
        pr_rows = [[ccy, f"{exp:+.3f}%", "1.500%", "OK" if abs(exp) <= 1.5 else "CAPPED"] for ccy, exp in ccy_exp.items()]
        self._populate_table(
            self.tables[5],
            ["Currency", "Net Open Exposure (%)", "Internal Max Currency Cap (%)", "Status"],
            pr_rows,
        )
        self.text_views[5].setText("H1 Empirical Return Correlation Matrix:\n" + json.dumps(p67.get("h1_correlation_matrix", {}), indent=2))

        # --- TAB 6: 7. ACTIVE TRADES ---
        auth_trades = [item for item in opps if item.get("portfolio_status") == "AUTHORIZED"]
        at_rows = [
            [
                t["consensus"]["symbol"], t["consensus"]["timeframe"], t["consensus"]["lead_strategy_id"],
                t["consensus"]["final_action"], t["consensus"]["entry_price"],
                t["consensus"]["original_sl_price"], t["consensus"]["tp_price"],
                t["authorized_lots"], f"${t['authorized_risk_usd']:.2f}",
                t["portfolio_status"], t["consensus"]["decision_reason"]
            ]
            for t in auth_trades
        ]
        self._populate_table(
            self.tables[6],
            ["Symbol", "TF", "Strategy", "Dir", "Entry", "Original SL", "TP", "Lots", "Open Risk($)", "Status", "AI Decision Reason"],
            at_rows,
        )
        self.text_views[6].setText(json.dumps(self.bridge.read_ea_heartbeat(), indent=2))

        # --- TAB 7: 8. TRADE HISTORY ---
        wf_port = p67.get("portfolio_walk_forward_oos", {})
        sample_hist = []
        for pair_wf in p67.get("per_pair_walk_forward", []):
            sample_hist.extend(pair_wf.get("oos_trades", [])[:4])
        th_rows = [
            [
                t["symbol"], t["timeframe"], t["direction"], t["lead_strategy"],
                t["entry_time_utc"][:19], t["exit_time_utc"][:19],
                t["lots"], t["sl_pips"], f"{t['net_r']:+.2f}R", f"${t['cost_usd']:.2f}", f"${t['net_pnl_usd']:+.2f}"
            ]
            for t in sample_hist
        ]
        self._populate_table(
            self.tables[7],
            ["Symbol", "TF", "Dir", "Strategy", "Entry Time", "Exit Time", "Lots", "SL Pips", "Net(R)", "Cost($)", "Net P/L($)"],
            th_rows,
        )
        self.text_views[7].setText(f"Total Walk-Forward OOS Verified Trades: {wf_port.get('total_trades', 0)} | Net Profit: ${wf_port.get('net_profit_usd', 0.0):+.2f}")

        # --- TAB 8: 9. HISTORICAL DATA CENTER ---
        cov = p3.get("coverage_sample", [])
        dc_rows = [
            [
                c["broker_symbol"], c["instrument_type"], c["timeframe"],
                c["valid_bars"], c["dropped_bars"], c["gaps_detected"],
                c["oldest_bar_utc"][:19], c["newest_bar_utc"][:19]
            ]
            for c in cov
        ]
        self._populate_table(
            self.tables[8],
            ["Symbol", "Asset Class", "TF", "Valid Bars", "Dropped", "Gaps", "Oldest Bar (UTC)", "Newest Bar (UTC)"],
            dc_rows,
        )
        self.text_views[8].setText(f"Total Validated OHLC Bars in DuckDB + Parquet: {p3.get('total_ohlc_bars_stored', 0):,} | Validated Ticks: {p3.get('total_ticks_stored', 0):,}")

        # --- TAB 9: 10. BACKTESTING ---
        bt_rows = []
        for pair_wf in p67.get("per_pair_walk_forward", []):
            m = pair_wf.get("oos_metrics", {})
            bt_rows.append([
                m.get("scope_name"), m.get("timeframe"), m.get("total_trades"),
                f"{m.get('win_rate_pct', 0.0):.1f}%", f"{m.get('profit_factor', 0.0):.2f}",
                f"${m.get('net_profit_usd', 0.0):+.2f}", f"{m.get('net_profit_r', 0.0):+.2f}R",
                f"{m.get('max_drawdown_pct', 0.0):.2f}%", f"{m.get('sharpe_ratio', 0.0):.2f}",
                f"{m.get('sortino_ratio', 0.0):.2f}", f"${m.get('total_trading_costs_usd', 0.0):.2f}"
            ])
        self._populate_table(
            self.tables[9],
            ["Symbol", "TF", "OOS Trades", "Win%", "PF", "Net Profit($)", "Net(R)", "Max DD%", "Sharpe", "Sortino", "Costs($)"],
            bt_rows,
        )
        self.text_views[9].setText("Combined Multi-Pair Portfolio Walk-Forward Summary:\n" + json.dumps(wf_port, indent=2))

        # --- TAB 10: 11. MODEL TRAINING ---
        cal_m = p5.get("calibration_metrics", {})
        mt_rows = [
            [
                sym, m.get("train_samples", 0), m.get("oos_samples", 0),
                f"{m.get('base_rate', 0.0)*100:.1f}%", f"{m.get('brier_oos', 0.0):.4f}",
                f"{m.get('brier_baseline_oos', 0.0):.4f}", "CALIBRATED"
            ]
            for sym, m in cal_m.items()
        ]
        self._populate_table(
            self.tables[10],
            ["Symbol", "Train Samples", "OOS Samples", "Base Win Rate", "Model OOS Brier", "Baseline Brier", "Status"],
            mt_rows,
        )
        self.text_views[10].setText("Chronological 70/30 Out-of-Sample Platt/Sigmoid Calibration & Champion/Challenger Gate Active.")

        # --- TAB 11: 12. MODEL PERFORMANCE ---
        hist_vers = reg.get("history", [])
        mp_rows = [
            [
                h.get("version"), h.get("symbol", "ALL"), h.get("status"),
                h.get("old_champion_net_r", 0.0), h.get("new_challenger_net_r", 0.0),
                h.get("timestamp_utc", "")[:19]
            ]
            for h in hist_vers
        ]
        self._populate_table(
            self.tables[11],
            ["Model/Genome Version", "Target Symbol", "Deployment Gate Status", "Old Champion R", "New Challenger R", "Timestamp (UTC)"],
            mp_rows,
        )
        self.text_views[11].setText(json.dumps(reg, indent=2))

        # --- TAB 12: 13. EXECUTION MONITOR ---
        outbox = self.bridge.read_outbox()
        queued_sigs = outbox.get("signals", [])
        em_rows = [
            [
                s.get("signal_id"), s.get("symbol"), s.get("direction"),
                s.get("strategy_id"), s.get("entry_price"), s.get("stop_loss"),
                s.get("take_profit"), s.get("lots"), s.get("expiry_utc", "")[:19],
                outbox.get("execution_mode", self.bridge.execution_mode)
            ]
            for s in queued_sigs
        ]
        self._populate_table(
            self.tables[12],
            ["Signal ID", "Symbol", "Dir", "Strategy", "Entry", "Orig SL", "TP", "Lots", "Expiry (UTC)", "Bridge Mode"],
            em_rows,
        )
        self.text_views[12].setText(f"Bridge Directory: {self.bridge.bridge_dir}\n" + json.dumps(outbox, indent=2))

        # --- TAB 13: 14. FTMO ACCOUNT SETTINGS ---
        off = ftmo_cfg.get("official_rules", {})
        hard = ftmo_cfg.get("internal_hard_safety_limits", {})
        ft_rows = [
            ["Programme", ftmo_cfg.get("programme", "FTMO_2_STEP"), "Configurable in Setup Wizard"],
            ["Initial Capital (USD)", f"${ftmo_cfg.get('initial_capital_usd', 10000.0):,.2f}", "Auto-scales to $10k / $100k"],
            ["Daily Reset Timezone", off.get("daily_reset_timezone", "Europe/Prague"), "Official CE(S)T Midnight Reset"],
            ["Official Max Daily Loss", f"{off.get('max_daily_loss_pct', 5.0):.2f}%", "FTMO Official Rule"],
            ["Internal Hard Daily Stop", f"{hard.get('internal_daily_loss_stop_pct', 3.8):.2f}%", "Stricter Internal Safety Buffer"],
            ["Official Max Overall Loss", f"{off.get('max_overall_loss_pct', 10.0):.2f}%", "FTMO Official Rule"],
            ["Internal Hard Overall Stop", f"{hard.get('internal_overall_loss_stop_pct', 8.0):.2f}%", "Stricter Internal Safety Buffer"],
            ["Max Single-Currency Exposure", f"{hard.get('max_single_currency_exposure_pct', 1.5):.2f}%", "Prevents Correlated USD Stacking"],
        ]
        self._populate_table(self.tables[13], ["FTMO Rule / Parameter", "Configured Value", "Notes"], ft_rows)
        self.text_views[13].setText(json.dumps(ftmo_cfg, indent=2))

        # --- TAB 14: 15. GENERAL SETTINGS ---
        sf = settings_cfg.get("symbol_filters", {})
        gs_rows = [
            ["Platform Version", settings_cfg.get("version", "2.0.0"), "Production Multi-Pair Desktop Suite"],
            ["MT5 Terminal Path", settings_cfg.get("environment", {}).get("mt5_terminal_path", "AUTO_DETECT"), "Auto-detected"],
            ["Forex Majors Enabled", str(sf.get("enable_forex_majors", True)), "7 G8 Major Pairs"],
            ["Forex Crosses Enabled", str(sf.get("enable_forex_crosses", True)), "21 Minor/Cross Pairs"],
            ["Max Spread Majors (Pips)", str(sf.get("max_spread_pips_majors", 2.5)), "Spread Filter"],
            ["Max Spread Crosses (Pips)", str(sf.get("max_spread_pips_crosses", 4.0)), "Spread Filter"],
            ["Denylisted Symbols", ", ".join(sf.get("denylist", [])), "Excluded from trading"],
        ]
        self._populate_table(self.tables[14], ["Setting Key", "Current Value", "Description"], gs_rows)
        self.text_views[14].setText(json.dumps(settings_cfg, indent=2))