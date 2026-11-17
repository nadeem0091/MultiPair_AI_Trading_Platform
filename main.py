from __future__ import annotations
import os
import sys
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

# Lock working directory so .exe always reads/writes live DuckDB, AI models & configs
PLATFORM_ROOT = r"C:\MultiPair_AI_Trading_Platform"
if os.path.isdir(PLATFORM_ROOT):
    os.chdir(PLATFORM_ROOT)
    if PLATFORM_ROOT not in sys.path:
        sys.path.insert(0, PLATFORM_ROOT)

from core import profiles  # noqa: E402

# Multi-broker: "--profile <name>" runs this instance in profiles/<name> with its own bridge folder
_profile = profiles.activate(sys.argv)

# Headless background processes started by the GUI (no window)
if "--engine" in sys.argv:
    from execution.engine import main as _engine_main  # noqa: E402
    raise SystemExit(_engine_main(_profile))
if "--guard" in sys.argv:
    from execution.ea_guard import main as _guard_main  # noqa: E402
    raise SystemExit(_guard_main(_profile))

from ui.main_window import MultiPairAITradingMainWindow  # noqa: E402


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("MULTI-PAIR AI TRADING PLATFORM")
    app.setFont(QFont("Segoe UI", 10))
    win = MultiPairAITradingMainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())