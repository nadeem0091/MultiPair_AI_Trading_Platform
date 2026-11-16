from __future__ import annotations
import json
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QComboBox, QDoubleSpinBox, QCheckBox, QPushButton, QMessageBox
)


class PlatformSetupWizard(QDialog):
    """
    Graphical First-Run & Configuration Setup Wizard:
    Detects MT5 installation, configures FTMO 2-Step capital profile,
    spread limits, and safe demo execution defaults.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Multi-Pair AI Trading Platform — Setup Wizard")
        self.resize(540, 420)
        self.setStyleSheet("background-color: #111827; color: #F9FAFB; font-family: Segoe UI; font-size: 13px;")

        with open("config/settings.json", "r", encoding="utf-8-sig") as f:
            self.settings = json.load(f)
        with open("config/ftmo_rules.json", "r", encoding="utf-8-sig") as f:
            self.ftmo_rules = json.load(f)

        layout = QVBoxLayout(self)
        title = QLabel("<h2>Platform & FTMO Account Setup Wizard</h2>")
        title.setStyleSheet("color: #38BDF8;")
        layout.addWidget(title)

        # MT5 Path
        layout.addWidget(QLabel("1. MetaTrader 5 Terminal Path (or AUTO_DETECT):"))
        self.mt5_path_edit = QLineEdit(self.settings["environment"].get("mt5_terminal_path", "AUTO_DETECT"))
        self.mt5_path_edit.setStyleSheet("background:#1F2937; padding:6px; border:1px solid #374151;")
        layout.addWidget(self.mt5_path_edit)

        # FTMO Capital
        layout.addWidget(QLabel("2. FTMO 2-Step Account Initial Capital (USD):"))
        self.cap_spin = QDoubleSpinBox()
        self.cap_spin.setRange(1000.0, 2000000.0)
        self.cap_spin.setSingleStep(10000.0)
        self.cap_spin.setValue(float(self.ftmo_rules.get("initial_capital_usd", 10000.0)))
        self.cap_spin.setStyleSheet("background:#1F2937; padding:6px; border:1px solid #374151;")
        layout.addWidget(self.cap_spin)

        # Risk Per Trade %
        layout.addWidget(QLabel("3. Internal Risk Per Trade (% of Capital):"))
        self.risk_spin = QDoubleSpinBox()
        self.risk_spin.setRange(0.10, 2.50)
        self.risk_spin.setSingleStep(0.05)
        self.risk_spin.setValue(float(self.ftmo_rules["internal_hard_safety_limits"].get("max_risk_per_trade_pct", 0.50)))
        self.risk_spin.setStyleSheet("background:#1F2937; padding:6px; border:1px solid #374151;")
        layout.addWidget(self.risk_spin)

        # Forex Majors & Crosses checkboxes
        self.chk_majors = QCheckBox("Enable Forex Majors (EURUSD, GBPUSD, USDJPY, AUDUSD, NZDUSD, USDCAD, USDCHF)")
        self.chk_majors.setChecked(bool(self.settings["symbol_filters"].get("enable_forex_majors", True)))
        layout.addWidget(self.chk_majors)

        self.chk_crosses = QCheckBox("Enable Forex Minor & Cross Pairs (EURJPY, GBPJPY, EURGBP, AUDCAD, etc.)")
        self.chk_crosses.setChecked(bool(self.settings["symbol_filters"].get("enable_forex_crosses", True)))
        layout.addWidget(self.chk_crosses)

        btn_row = QHBoxLayout()
        save_btn = QPushButton("Save Configuration & Verify")
        save_btn.setStyleSheet("background-color: #10B981; color: #FFFFFF; font-weight: bold; padding: 8px 16px; border-radius: 4px;")
        save_btn.clicked.connect(self.save_and_close)
        cancel_btn = QPushButton("Close")
        cancel_btn.setStyleSheet("background-color: #374151; color: #FFFFFF; padding: 8px 16px; border-radius: 4px;")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(save_btn)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

    def save_and_close(self) -> None:
        self.settings["environment"]["mt5_terminal_path"] = self.mt5_path_edit.text().strip() or "AUTO_DETECT"
        self.settings["symbol_filters"]["enable_forex_majors"] = self.chk_majors.isChecked()
        self.settings["symbol_filters"]["enable_forex_crosses"] = self.chk_crosses.isChecked()

        cap = float(self.cap_spin.value())
        self.ftmo_rules["initial_capital_usd"] = cap
        self.ftmo_rules["official_rules"]["max_daily_loss_usd"] = round(cap * 0.05, 2)
        self.ftmo_rules["official_rules"]["max_overall_loss_usd"] = round(cap * 0.10, 2)
        self.ftmo_rules["official_rules"]["minimum_equity_floor_usd"] = round(cap * 0.90, 2)
        self.ftmo_rules["internal_hard_safety_limits"]["max_risk_per_trade_pct"] = float(self.risk_spin.value())

        with open("config/settings.json", "w", encoding="utf-8") as f:
            json.dump(self.settings, f, indent=2)
        with open("config/ftmo_rules.json", "w", encoding="utf-8") as f:
            json.dump(self.ftmo_rules, f, indent=2)

        QMessageBox.information(self, "Configuration Saved", "Platform & FTMO 2-Step settings saved successfully.")
        self.accept()