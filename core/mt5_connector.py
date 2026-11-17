from __future__ import annotations
import logging
import os
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List

try:
    import MetaTrader5 as mt5
except ImportError as exc:
    raise ImportError(
        "MetaTrader5 package is not installed. Run: pip install MetaTrader5"
    ) from exc

logger = logging.getLogger("AI_Trading_Platform.MT5Connector")


@dataclass
class AccountSnapshot:
    login: int
    server: str
    name: str
    currency: str
    balance: float
    equity: float
    margin: float
    margin_free: float
    margin_level: float
    leverage: int
    trade_allowed: bool
    trade_expert: bool
    is_demo: bool
    company: str
    timestamp_utc: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class MT5Connector:
    COMMON_MT5_PATHS: List[str] = [
        r"C:\Program Files\FTMO Global Markets MT5 Terminal\terminal64.exe",
        r"C:\Program Files\MetaTrader 5\terminal64.exe",
        r"C:\Program Files\MetaTrader 5 Exness\terminal64.exe",
        r"C:\Program Files (x86)\MetaTrader 5\terminal64.exe",
    ]

    def __init__(self, terminal_path: str = "AUTO_DETECT") -> None:
        self.terminal_path = terminal_path
        self.connected: bool = False

    def _find_terminal_executable(self) -> Optional[str]:
        if self.terminal_path and self.terminal_path != "AUTO_DETECT":
            if os.path.isfile(self.terminal_path):
                return self.terminal_path
            logger.warning("Configured MT5 path not found: %s", self.terminal_path)

        for candidate in self.COMMON_MT5_PATHS:
            if os.path.isfile(candidate):
                return candidate
        return None

    def connect(self) -> bool:
        if self.terminal_path and self.terminal_path != "AUTO_DETECT" and not os.path.isfile(self.terminal_path):
            # Never fall back to another terminal: with several brokers that would trade the wrong account
            logger.error("Configured MT5 terminal not found: %s (fix it in the Setup Wizard)", self.terminal_path)
            self.connected = False
            return False
        exe_path = self._find_terminal_executable()
        if exe_path:
            logger.info("Connecting to MT5 terminal at: %s", exe_path)
            init_ok = mt5.initialize(path=exe_path)
        else:
            logger.info("Connecting to default active MT5 terminal...")
            init_ok = mt5.initialize()

        if not init_ok:
            err_code, err_desc = mt5.last_error()
            logger.error(
                "MT5 initialization failed! Error code: %s (%s). "
                "Ensure MetaTrader 5 is open and logged in on Windows.",
                err_code,
                err_desc,
            )
            self.connected = False
            return False

        self.connected = True
        term_info = mt5.terminal_info()
        if term_info is not None:
            logger.info(
                "Connected to MT5: %s | Build: %d | Connected to broker: %s | Algo Trading button: %s",
                term_info.name,
                term_info.build,
                term_info.connected,
                term_info.trade_allowed,
            )
        return True

    def disconnect(self) -> None:
        if self.connected:
            mt5.shutdown()
            self.connected = False
            logger.info("Disconnected from MetaTrader 5 terminal.")

    def get_account_snapshot(self) -> Optional[AccountSnapshot]:
        if not self.connected and not self.connect():
            return None

        info = mt5.account_info()
        if info is None:
            err_code, err_desc = mt5.last_error()
            logger.error("Failed to read MT5 account_info(): %s (%s)", err_code, err_desc)
            return None

        is_demo_account = info.trade_mode in (
            mt5.ACCOUNT_TRADE_MODE_DEMO,
            mt5.ACCOUNT_TRADE_MODE_CONTEST,
        )

        return AccountSnapshot(
            login=int(info.login),
            server=str(info.server),
            name=str(info.name),
            currency=str(info.currency),
            balance=float(info.balance),
            equity=float(info.equity),
            margin=float(info.margin),
            margin_free=float(info.margin_free),
            margin_level=float(info.margin_level),
            leverage=int(info.leverage),
            trade_allowed=bool(info.trade_allowed),
            trade_expert=bool(info.trade_expert),
            is_demo=is_demo_account,
            company=str(info.company),
            timestamp_utc=datetime.now(timezone.utc).isoformat(),
        )

    def verify_ftmo_readiness(self, expected_currency: str = "USD") -> Dict[str, Any]:
        snap = self.get_account_snapshot()
        if snap is None:
            return {"ready": False, "reason": "Cannot read MT5 account info."}

        term = mt5.terminal_info()
        broker_connected = bool(term.connected) if term else False

        checks = {
            "mt5_terminal_connected": broker_connected,
            "is_demo_account": snap.is_demo,
            "currency_matches": snap.currency.upper() == expected_currency.upper(),
            "positive_balance": snap.balance > 0,
            "account_trading_enabled": snap.trade_allowed,
        }
        all_ok = all(checks.values())
        return {
            "ready": all_ok,
            "account": snap.to_dict(),
            "checks": checks,
        }
