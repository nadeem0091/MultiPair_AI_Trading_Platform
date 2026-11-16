from __future__ import annotations
import json
import os
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Dict, Any, Optional
from zoneinfo import ZoneInfo


@dataclass
class FTMODrawdownStatus:
    timestamp_utc: str
    prague_time_cest: str
    prague_trading_date: str
    initial_capital_usd: float
    day_start_balance_usd: float
    current_balance_usd: float
    current_equity_usd: float
    closed_pnl_today_usd: float
    floating_pnl_usd: float
    total_daily_pnl_usd: float
    daily_loss_usd: float
    daily_loss_pct: float
    overall_loss_usd: float
    overall_loss_pct: float
    official_daily_limit_pct: float
    internal_daily_stop_pct: float
    official_max_limit_pct: float
    internal_max_stop_pct: float
    emergency_stop_triggered: bool
    trading_allowed: bool
    status_reason: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class FTMORiskGuard:
    """
    PHASE 7: OFFICIAL FTMO 2-STEP RISK ENGINE & CE(S)T DAILY RESET MONITOR
    - Computes exact midnight reset in `Europe/Prague` (CET/CEST).
    - Tracks closed PnL today + floating PnL + commissions + swaps.
    - Enforces internal hard safety buffers (3.8% Daily / 8.0% Max Loss)
      strictly before official FTMO limits (5.0% Daily / 10.0% Max Loss).
    - Persists emergency shutdown state so AI can never override a limit breach.
    """

    def __init__(
        self,
        ftmo_rules: Dict[str, Any],
        lock_file_path: str = "database/ftmo_emergency_lock.json",
    ) -> None:
        self.ftmo_rules = ftmo_rules
        self.lock_file_path = lock_file_path
        os.makedirs(os.path.dirname(self.lock_file_path), exist_ok=True)
        self.prague_tz = ZoneInfo(
            ftmo_rules.get("official_rules", {}).get("daily_reset_timezone", "Europe/Prague")
        )

    @staticmethod
    def get_prague_midnight_utc(reference_utc: Optional[datetime] = None) -> datetime:
        now_utc = reference_utc or datetime.now(timezone.utc)
        now_prague = now_utc.astimezone(ZoneInfo("Europe/Prague"))
        midnight_prague = now_prague.replace(hour=0, minute=0, second=0, microsecond=0)
        return midnight_prague.astimezone(timezone.utc)

    def evaluate_account_safety(
        self,
        initial_capital_usd: float,
        day_start_balance_usd: float,
        current_balance_usd: float,
        current_equity_usd: float,
        reference_utc: Optional[datetime] = None,
    ) -> FTMODrawdownStatus:
        now_utc = reference_utc or datetime.now(timezone.utc)
        now_prague = now_utc.astimezone(self.prague_tz)
        prague_date_str = now_prague.strftime("%Y-%m-%d")

        off_rules = self.ftmo_rules.get("official_rules", {})
        hard_limits = self.ftmo_rules.get("internal_hard_safety_limits", {})

        off_daily_pct = float(off_rules.get("max_daily_loss_pct", 5.0))
        off_max_pct = float(off_rules.get("max_overall_loss_pct", 10.0))
        int_daily_pct = float(hard_limits.get("internal_daily_loss_stop_pct", 3.8))
        int_max_pct = float(hard_limits.get("internal_overall_loss_stop_pct", 8.0))

        closed_pnl_today = round(current_balance_usd - day_start_balance_usd, 2)
        floating_pnl = round(current_equity_usd - current_balance_usd, 2)
        # FTMO Daily PnL = (Current Equity - Midnight CE(S)T Starting Balance)
        total_daily_pnl = round(current_equity_usd - day_start_balance_usd, 2)

        daily_loss_usd = round(max(0.0, -total_daily_pnl), 2)
        daily_loss_pct = round((daily_loss_usd / max(initial_capital_usd, 1.0)) * 100.0, 3)

        overall_dd_from_init = round(max(0.0, initial_capital_usd - current_equity_usd), 2)
        overall_loss_pct = round((overall_dd_from_init / max(initial_capital_usd, 1.0)) * 100.0, 3)

        emergency_stop = False
        reason = "OK_WITHIN_FTMO_SAFE_LIMITS"

        if overall_loss_pct >= int_max_pct:
            emergency_stop = True
            reason = f"EMERGENCY_MAX_LOSS_STOP_HIT ({overall_loss_pct:.2f}% >= {int_max_pct:.2f}% internal buffer)"
            self._write_emergency_lock(prague_date_str, reason, daily_loss_pct, overall_loss_pct)
        elif daily_loss_pct >= int_daily_pct:
            emergency_stop = True
            reason = f"EMERGENCY_DAILY_LOSS_STOP_HIT ({daily_loss_pct:.2f}% >= {int_daily_pct:.2f}% internal buffer)"
            self._write_emergency_lock(prague_date_str, reason, daily_loss_pct, overall_loss_pct)

        return FTMODrawdownStatus(
            timestamp_utc=now_utc.isoformat(),
            prague_time_cest=now_prague.isoformat(),
            prague_trading_date=prague_date_str,
            initial_capital_usd=initial_capital_usd,
            day_start_balance_usd=day_start_balance_usd,
            current_balance_usd=current_balance_usd,
            current_equity_usd=current_equity_usd,
            closed_pnl_today_usd=closed_pnl_today,
            floating_pnl_usd=floating_pnl,
            total_daily_pnl_usd=total_daily_pnl,
            daily_loss_usd=daily_loss_usd,
            daily_loss_pct=daily_loss_pct,
            overall_loss_usd=overall_dd_from_init,
            overall_loss_pct=overall_loss_pct,
            official_daily_limit_pct=off_daily_pct,
            internal_daily_stop_pct=int_daily_pct,
            official_max_limit_pct=off_max_pct,
            internal_max_stop_pct=int_max_pct,
            emergency_stop_triggered=emergency_stop,
            trading_allowed=not emergency_stop,
            status_reason=reason,
        )

    def _write_emergency_lock(self, date_str: str, reason: str, d_pct: float, m_pct: float) -> None:
        payload = {
            "locked": True,
            "prague_date": date_str,
            "reason": reason,
            "daily_loss_pct": d_pct,
            "overall_loss_pct": m_pct,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
        with open(self.lock_file_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)

    def clear_emergency_lock(self) -> None:
        if os.path.isfile(self.lock_file_path):
            os.remove(self.lock_file_path)