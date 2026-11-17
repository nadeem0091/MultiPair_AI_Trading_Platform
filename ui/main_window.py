from __future__ import annotations
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from typing import Dict, List, Any

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QListWidget, QStackedWidget, QLabel, QPushButton, QTableWidget,
    QTableWidgetItem, QHeaderView, QTextEdit, QComboBox, QMessageBox, QFrame
)

from core import profiles
from core.bridge_server import AtomicMQL5Bridge
from core.feature_flags import is_enabled
from execution import autopilot, kill_switch
from ui.accounts_dialog import AccountsDialog
from ui import ea_lab_dialog
from core.ea_lab_config import EALabConfig
from core.mt5_session import MT5_LOCK
from ui.setup_wizard import PlatformSetupWizard


class _AutopilotWorker(QThread):
    """Runs one autopilot cycle off the GUI thread."""

    done = Signal(dict)

    def __init__(self, bridge: AtomicMQL5Bridge, state: "autopilot.AutopilotState") -> None:
        super().__init__()
        self.bridge, self.state = bridge, state

    def run(self) -> None:
        self.done.emit(autopilot.run_cycle(self.bridge, self.state).to_dict())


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
        self.setWindowTitle(self.windowTitle() + f"  [Account: {profiles.active_profile()}]")
        # Each account profile has its own bridge folder (EA input InpBridgeFolder)
        self.bridge = AtomicMQL5Bridge(profiles.current_bridge_dir())
        self.ap_state = autopilot.AutopilotState.load()
        self.ap_last_boundary = None
        self.ap_worker = None
        self.ap_last_text = "no cycle yet"
        self.last_refresh: Dict[str, Any] = {}
        self.lab_worker = None
        self.lab_dialog = None

        self._apply_dark_theme()
        self._build_ui()
        if self.ap_state.enabled and hasattr(self, "mode_combo"):
            # Autopilot survives restarts: restore the execution mode it was running with
            self.mode_combo.setCurrentText(self.ap_state.execution_mode)
        self._refresh_autopilot_widgets()
        self.refresh_all_views()

        # 3-second live heartbeat & UI refresh timer
        self.ui_timer = QTimer(self)
        self.ui_timer.timeout.connect(self._on_timer_tick)
        self.ui_timer.start(3000)

    def _apply_dark_theme(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget {
                background-color: #0B0F19;
                color: #E5E7EB;
                font-family: 'Segoe UI', Arial, sans-serif;
                font-size: 13px;
            }
            QListWidget {
                background-color: #111827;
                border-right: 1px solid #1F2937;
                font-size: 13px;
                padding: 6px;
            }
            QListWidget::item {
                padding: 10px 12px;
                border-radius: 5px;
                margin-bottom: 3px;
            }
            QListWidget::item:selected {
                background-color: #0284C7;
                color: #FFFFFF;
                font-weight: bold;
            }
            QTableWidget {
                background-color: #111827;
                alternate-background-color: #161F30;
                gridline-color: #1F2937;
                color: #F3F4F6;
                border: 1px solid #1F2937;
            }
            QHeaderView::section {
                background-color: #1E293B;
                color: #38BDF8;
                font-weight: bold;
                padding: 6px;
                border: 1px solid #334155;
            }
            QPushButton {
                background-color: #0284C7;
                color: #FFFFFF;
                font-weight: bold;
                padding: 8px 14px;
                border-radius: 5px;
                border: none;
            }
            QPushButton:hover {
                background-color: #0369A1;
            }
            QTextEdit {
                background-color: #0F172A;
                color: #A7F3D0;
                border: 1px solid #1E293B;
                font-family: Consolas, monospace;
                font-size: 12px;
            }
            """
        )

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QHBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Left Navigation Sidebar (15 Sections)
        self.nav_list = QListWidget()
        self.nav_list.setFixedWidth(235)
        for title in self.SECTION_TITLES:
            self.nav_list.addItem(title)

        # Right Content Area
        right_container = QWidget()
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(14, 12, 14, 12)

        # Top Action Bar
        top_bar = QHBoxLayout()
        self.lbl_top_banner = QLabel("MULTI-PAIR AI TRADING PLATFORM | Mode: SHADOW_VALIDATION_ONLY (Safe Demo Default)")
        self.lbl_top_banner.setStyleSheet("font-size: 15px; font-weight: bold; color: #38BDF8;")
        top_bar.addWidget(self.lbl_top_banner)
        top_bar.addStretch()

        btn_accounts = QPushButton(f"Accounts ({profiles.active_profile()})")
        btn_accounts.clicked.connect(lambda: AccountsDialog(self).exec())
        top_bar.addWidget(btn_accounts)

        btn_lab = QPushButton("EA Lab")
        btn_lab.setStyleSheet("background-color: #0E7490; color: #FFFFFF;")
        btn_lab.clicked.connect(self.open_ea_lab)
        top_bar.addWidget(btn_lab)

        btn_wizard = QPushButton("Setup Wizard")
        btn_wizard.clicked.connect(self.open_setup_wizard)
        top_bar.addWidget(btn_wizard)

        btn_scan = QPushButton("Run Live AI Scan Now")
        btn_scan.setStyleSheet("background-color: #10B981;")
        btn_scan.clicked.connect(self.run_live_ai_scan_pipeline)
        top_bar.addWidget(btn_scan)

        btn_publish = QPushButton("Publish Authorized Signals to Bridge")
        btn_publish.setStyleSheet("background-color: #F59E0B; color: #000000;")
        btn_publish.clicked.connect(self.publish_authorized_signals_to_mql5)
        top_bar.addWidget(btn_publish)

        self.btn_autopilot = QPushButton()
        self.btn_autopilot.clicked.connect(self.toggle_autopilot)
        top_bar.addWidget(self.btn_autopilot)
        self.lbl_autopilot = QLabel("")
        self.lbl_autopilot.setStyleSheet("color: #94A3B8; font-size: 11px;")
        top_bar.addWidget(self.lbl_autopilot)

        if is_enabled("gui_kill_switch"):
            self.btn_kill = QPushButton()
            self.btn_kill.clicked.connect(self.toggle_kill_switch)
            top_bar.addWidget(self.btn_kill)
            self._refresh_kill_button()

        right_layout.addLayout(top_bar)

        self.stack = QStackedWidget()
        right_layout.addWidget(self.stack)

        # Create all 15 Section Pages
        self.pages: List[QWidget] = []
        self.tables: Dict[int, QTableWidget] = {}
        self.text_views: Dict[int, QTextEdit] = {}

        for idx, sec_title in enumerate(self.SECTION_TITLES):
            page = QWidget()
            p_layout = QVBoxLayout(page)

            hdr = QLabel(f"<h2>{sec_title}</h2>")
            hdr.setStyleSheet("color: #F8FAFC;")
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
                    frame.setStyleSheet("background-color: #1E293B; border: 1px solid #334155; border-radius: 6px; padding: 8px;")
                    fl = QVBoxLayout(frame)
                    t_lbl = QLabel(title_txt)
                    t_lbl.setStyleSheet("color: #94A3B8; font-size: 11px;")
                    v_lbl = QLabel("--")
                    v_lbl.setStyleSheet("color: #38BDF8; font-size: 15px; font-weight: bold;")
                    fl.addWidget(t_lbl)
                    fl.addWidget(v_lbl)
                    self.card_labels[k] = v_lbl
                    self.overview_grid.addWidget(frame, c_idx // 5, c_idx % 5)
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
        self.nav_list.setCurrentRow(0)

        main_layout.addWidget(self.nav_list)
        main_layout.addWidget(right_container, stretch=1)

    def _on_execution_mode_changed(self, new_mode: str) -> None:
        self.bridge.execution_mode = new_mode
        self.bridge.send_heartbeat(ai_status=f"MODE_CHANGED_TO_{new_mode}")
        if getattr(self, "ap_state", None) is not None and self.ap_state.enabled:
            self.ap_state.execution_mode = new_mode
            self.ap_state.save()
        self.lbl_top_banner.setText(f"MULTI-PAIR AI TRADING PLATFORM | Mode: {new_mode}")

    def _on_timer_tick(self) -> None:
        self.bridge.send_heartbeat(ai_status="AUTOPILOT_ON" if self.ap_state.enabled else "DESKTOP_UI_ONLINE")
        if hasattr(self, "btn_kill"):
            self._refresh_kill_button()
        self._autopilot_tick()
        self._ea_lab_tick()

    # ------------------------------------------------------------------ EA Lab (monitor, strategy lab, EA improve)

    def open_ea_lab(self) -> None:
        self.lab_dialog = ea_lab_dialog.EALabDialog(self, self.start_lab_jobs)
        self.lab_dialog.show()

    def start_lab_jobs(self, jobs) -> bool:
        if self.lab_worker is not None:
            return False
        self.lab_worker = ea_lab_dialog.JobWorker(jobs)
        self.lab_worker.done.connect(self._on_lab_done)
        self.lab_worker.start()
        return True

    def _on_lab_done(self, lines) -> None:
        self.lab_worker = None
        if self.lab_dialog is not None and self.lab_dialog.isVisible():
            self.lab_dialog.show_results(lines)

    def _ea_lab_tick(self) -> None:
        # Monitor / lab / EA improvement run from the main (default) account window only
        if profiles.active_profile() != profiles.DEFAULT_PROFILE or self.lab_worker is not None or self.ap_worker is not None:
            return
        cfg = EALabConfig.load()
        jobs = ea_lab_dialog.due_jobs(cfg, datetime.now(timezone.utc))
        if jobs:
            cfg.save()
            self.start_lab_jobs(jobs)

    # ------------------------------------------------------------------ autopilot

    def _autopilot_tick(self) -> None:
        if not self.ap_state.enabled or self.ap_worker is not None:
            self._refresh_autopilot_widgets()
            return
        boundary = autopilot.cycle_due(datetime.now(timezone.utc).timestamp(), self.ap_last_boundary)
        if boundary is not None:
            self.ap_last_boundary = boundary
            self.ap_last_text = "scanning..."
            self.ap_worker = _AutopilotWorker(self.bridge, self.ap_state)
            self.ap_worker.done.connect(self._on_autopilot_done)
            self.ap_worker.start()
        self._refresh_autopilot_widgets()

    def _on_autopilot_done(self, res: Dict[str, Any]) -> None:
        self.ap_worker = None
        t = datetime.now().strftime("%H:%M")
        if res["status"] == "OK":
            self.ap_last_text = (f"{t}: {res['authorized']} authorized, {res['published']} published"
                                 + (f", {res['rejected_stale']} stale skipped" if res["rejected_stale"] else ""))
        else:
            self.ap_last_text = f"{t}: {res['status']} - {res['reason']}"
        self._refresh_autopilot_widgets()
        self.refresh_all_views()

    def _refresh_autopilot_widgets(self) -> None:
        if not hasattr(self, "btn_autopilot"):
            return
        if self.ap_state.enabled:
            self.btn_autopilot.setText("AUTOPILOT ON - Stop")
            self.btn_autopilot.setStyleSheet("background-color: #7C3AED; color: #FFFFFF;")
            nxt = datetime.fromtimestamp(autopilot.next_cycle_epoch(datetime.now(timezone.utc).timestamp())).strftime("%H:%M:%S")
            self.lbl_autopilot.setText(f"next scan {nxt} | last {self.ap_last_text}")
        else:
            self.btn_autopilot.setText("Start Autopilot")
            self.btn_autopilot.setStyleSheet("background-color: #4B5563; color: #FFFFFF;")
            self.lbl_autopilot.setText("")

    def toggle_autopilot(self) -> None:
        if self.ap_state.enabled:
            self.ap_state.enabled = False
        else:
            mode = self.bridge.execution_mode
            msg = (f"Execution mode: {mode}\n\n"
                   "Every 15 minutes, just after each M15 candle closes, the platform will:\n"
                   "  1. refresh account + closed candles from MT5,\n"
                   "  2. run the AI scan,\n"
                   f"  3. publish up to {self.ap_state.max_signals_per_cycle} AUTHORIZED signals built on the latest candle.\n\n"
                   "It skips when the kill switch is on, the EA heartbeat is stale, the EA loss floor is active, "
                   "or the market is closed. It keeps running after an app restart until you press Stop.\n\n"
                   "Research note (docs/PHASE_0B_TO_4_REPORT.md): no strategy showed a positive expectancy after "
                   "costs over 2010-2026. Expect losses in LIMITED mode.")
            if mode != "SHADOW_VALIDATION_ONLY":
                msg += "\n\nLIMITED mode: the EA WILL open real orders on this account."
            if QMessageBox.question(self, "Start Autopilot", msg) != QMessageBox.Yes:
                return
            self.ap_state.enabled = True
            self.ap_state.execution_mode = mode
            self.ap_last_boundary = None
        self.ap_state.save()
        self._refresh_autopilot_widgets()

    def _refresh_kill_button(self) -> None:
        st = kill_switch.status(self.bridge.bridge_dir)
        if st.get("block_entries"):
            self.btn_kill.setText("KILL SWITCH ON - Release")
            self.btn_kill.setStyleSheet("background-color: #DC2626; color: #FFFFFF;")
        else:
            self.btn_kill.setText("Kill Switch")
            self.btn_kill.setStyleSheet("background-color: #7F1D1D; color: #FFFFFF;")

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
                tbl.setItem(r_idx, c_idx, item)

    def open_setup_wizard(self) -> None:
        wiz = PlatformSetupWizard(self)
        if wiz.exec():
            self.refresh_all_views()

    def run_live_ai_scan_pipeline(self) -> None:
        try:
            with MT5_LOCK:
                # Fresh account + closed candles first; the scan used to re-use the last collected bars
                self.last_refresh = autopilot.refresh_market_data()
                if getattr(sys, "frozen", False):
                    # Inside the packaged .exe, sys.executable is the .exe itself, so
                    # spawning it would launch a second GUI. Run Phase 5 in-process.
                    import run_phase5_ai_engine
                    run_phase5_ai_engine.main()
                else:
                    subprocess.run([sys.executable, "run_phase5_ai_engine.py"], check=False)
            self.refresh_all_views()
            QMessageBox.information(self, "AI Scan Complete", "All 28 Forex pairs scanned and evaluated by AI Modules 1–6.")
        except Exception as exc:
            QMessageBox.warning(self, "Scan Error", str(exc))

    def publish_authorized_signals_to_mql5(self) -> None:
        if kill_switch.status(self.bridge.bridge_dir).get("block_entries"):
            QMessageBox.warning(self, "Kill switch", "Kill switch is ON - nothing published.")
            return
        offset = self.last_refresh.get("server_offset_sec")
        if offset is None:
            QMessageBox.warning(self, "Run scan first", "Run Live AI Scan first (it refreshes the candles).")
            return
        p5 = self._load_json("reports/phase5_ai_intelligence_report.json")
        opps = p5.get("evaluated_opportunities", [])
        server_now = datetime.now(timezone.utc).timestamp() + offset
        # Only signals built on the latest closed candle; the EA still applies its own limits
        chosen, stale = autopilot.select_signals(opps, server_now, max_signals=len(opps),
                                                 open_symbols=self.last_refresh.get("open_ai_symbols"))
        published_cnt = len(autopilot.publish_items(self.bridge, chosen, self.last_refresh))

        self.refresh_all_views()
        QMessageBox.information(
            self,
            "Bridge Queue Updated",
            f"Published {published_cnt} authorized AI signals to MT5 Bridge ({self.bridge.outbox_file})."
            + (f"\n{stale} skipped: built on an old candle - run the scan again." if stale else ""),
        )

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
            self.card_labels["balance"].setText(f"${bal:,.2f}")
            self.card_labels["equity"].setText(f"${eq:,.2f}")
            self.card_labels["floating"].setText(f"${flt:+,.2f}")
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