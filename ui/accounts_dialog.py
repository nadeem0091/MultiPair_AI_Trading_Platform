"""Accounts window: create / open broker profiles and run broker setup for this window's account."""
from __future__ import annotations

from typing import List, Tuple

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from core import profiles


class _SetupWorker(QThread):
    """Broker setup for the current profile: symbol discovery, data center, strategy audit."""

    done = Signal(list)

    def run(self) -> None:
        steps: List[Tuple[str, str]] = [("Broker & symbol discovery", "run_phase2_audit"),
                                        ("Data center (candles)", "run_phase3_datacenter"),
                                        ("Strategy audit", "run_phase4_strategies")]
        from core.mt5_session import MT5_LOCK
        out = []
        MT5_LOCK.acquire()
        try:
            self._steps(steps, out)
        finally:
            MT5_LOCK.release()
        self.done.emit(out)

    def _steps(self, steps, out) -> None:
        for label, mod in steps:
            try:
                rc = __import__(mod).main()
                out.append(f"{label}: {'OK' if rc == 0 else f'FAILED (code {rc})'}")
                if rc != 0:
                    break
            except Exception as exc:  # noqa: BLE001 - show the error instead of crashing the GUI
                out.append(f"{label}: ERROR {type(exc).__name__}: {exc}")
                break


class NewAccountDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("New broker account")
        self.resize(640, 220)
        form = QFormLayout(self)
        self.name = QLineEdit()
        self.name.setPlaceholderText("e.g. exness")
        self.name.textChanged.connect(lambda t: self.bridge.setText(f"{profiles.DEFAULT_BRIDGE_FOLDER}_{t}" if t else ""))
        self.terminal = QLineEdit()
        self.terminal.setPlaceholderText(r"C:\Program Files\MetaTrader 5 EXNESS\terminal64.exe")
        browse = QPushButton("Browse...")
        browse.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.terminal)
        row.addWidget(browse)
        self.bridge = QLineEdit()
        form.addRow("Account name", self.name)
        form.addRow("MT5 terminal64.exe", row)
        form.addRow("Bridge folder", self.bridge)
        btns = QHBoxLayout()
        ok, cancel = QPushButton("Create"), QPushButton("Cancel")
        ok.clicked.connect(self._create)
        cancel.clicked.connect(self.reject)
        btns.addStretch()
        btns.addWidget(ok)
        btns.addWidget(cancel)
        form.addRow(btns)
        self.created = None

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select terminal64.exe", r"C:\Program Files",
                                              "MT5 terminal (terminal64.exe)")
        if path:
            self.terminal.setText(path.replace("/", "\\"))

    def _create(self) -> None:
        try:
            self.created = profiles.create_profile(self.name.text().strip(), self.terminal.text().strip(),
                                                   self.bridge.text().strip() or None)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Cannot create account", str(exc))
            return
        self.accept()


class AccountsDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Broker accounts (this window: {profiles.active_profile()})")
        self.resize(900, 380)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Every account runs in the background with its own MT5 terminal and bridge folder.\n"
                             "'Show Selected' switches this window to that account (same as the Account dropdown)."))
        self.table = QTableWidget()
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(["Account", "MT5 terminal", "Bridge folder (EA InpBridgeFolder)"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        lay.addWidget(self.table)
        row = QHBoxLayout()
        for text, fn in (("New Account...", self._new), ("Show Selected", self._open),
                         ("Run Broker Setup (shown account)", self._setup)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
            if fn == self._setup:
                self.btn_setup = b
        row.addStretch()
        lay.addLayout(row)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.worker = None
        self._fill()

    def _fill(self) -> None:
        rows = profiles.list_profiles()
        self.table.setRowCount(len(rows))
        for i, p in enumerate(rows):
            name = p["name"] + ("  (shown)" if p["name"] == profiles.active_profile() else "")
            for j, v in enumerate((name, p["terminal_path"], p["bridge_folder"])):
                self.table.setItem(i, j, QTableWidgetItem(v))
        self._rows = rows

    def _new(self) -> None:
        d = NewAccountDialog(self)
        if d.exec() and d.created:
            self._fill()
            QMessageBox.information(
                self, "Account created",
                f"Account '{d.created['name']}' created.\n\nNext:\n"
                f"1. In that MT5 terminal, attach AI_Execution_Bridge_EA and set\n"
                f"   InpBridgeFolder = {d.created['bridge_folder']}\n"
                f"   InpInitialCapital = the account's starting balance\n"
                f"2. Select it here and press 'Show Selected' (or pick it in the Account dropdown).\n"
                f"3. Press 'Run Broker Setup (shown account)'.\n"
                f"4. Optional: edit {d.created['dir']}\\config\\ftmo_rules.json (capital, loss limits).")

    def _selected(self):
        r = self.table.currentRow()
        return self._rows[r] if 0 <= r < len(self._rows) else None

    def _open(self) -> None:
        p = self._selected()
        if p is None:
            return
        parent = self.parent()
        if parent is not None and hasattr(parent, "switch_profile"):
            parent.switch_profile(p["name"])
        self._fill()
        self.status.setText(f"Showing account '{p['name']}'.")

    def _setup(self) -> None:
        if self.worker is not None:
            return
        if QMessageBox.question(self, "Broker setup",
                                f"Connect to this window's terminal ({profiles.configured_terminal_path()}),\n"
                                "discover symbols, download candles and audit strategies?\n\n"
                                "Takes a few minutes. No orders are placed.") != QMessageBox.Yes:
            return
        import os
        import time
        from execution.engine import send_command
        send_command(os.getcwd(), pause_until=time.time() + 1800)   # the engine must not write DuckDB meanwhile
        self.btn_setup.setEnabled(False)
        self.status.setText("Broker setup running...")
        self.worker = _SetupWorker()
        self.worker.done.connect(self._setup_done)
        self.worker.start()

    def _setup_done(self, lines: list) -> None:
        import os
        from execution.engine import send_command
        send_command(os.getcwd(), pause_until=0)
        self.worker = None
        self.btn_setup.setEnabled(True)
        self.status.setText(" | ".join(lines))
        if self.parent() is not None and hasattr(self.parent(), "refresh_all_views"):
            self.parent().refresh_all_views()
