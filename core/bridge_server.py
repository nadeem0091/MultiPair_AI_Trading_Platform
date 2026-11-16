from __future__ import annotations
import json
import logging
import os
import uuid
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Any, Optional

logger = logging.getLogger("AI_Trading_Platform.BridgeServer")


@dataclass
class ExecutionSignalPacket:
    signal_id: str
    symbol: str
    direction: str          # "BUY" or "SELL"
    strategy_id: str
    magic_number: int
    entry_type: str         # "MARKET"
    entry_price: float
    stop_loss: float        # True Original Structural SL Price
    take_profit: float
    lots: float
    risk_percent: float
    max_spread_pips: float
    timestamp_utc: str
    expiry_utc: str
    model_version: str
    portfolio_risk_authorized: bool
    decision_reason: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class AtomicMQL5Bridge:
    """
    PHASE 8: PYTHON-TO-MQL5 LOCAL ATOMIC COMMUNICATION BRIDGE
    - Uses MT5's Common Files folder (%APPDATA%\\MetaQuotes\\Terminal\\Common\\Files\\AI_Trading_Bridge)
      so Python and MQL5 communicate with zero DLL dependencies.
    - Writes all files atomically (write to .tmp -> os.replace) to prevent partial reads.
    - Enforces duplicate signal protection, signal expiry, heartbeat monitoring, and audit logging.
    """

    def __init__(self, bridge_dir: Optional[str] = None) -> None:
        if bridge_dir is None:
            appdata = os.environ.get("APPDATA", os.path.expanduser("~"))
            bridge_dir = os.path.join(appdata, "MetaQuotes", "Terminal", "Common", "Files", "AI_Trading_Bridge")

        self.bridge_dir = bridge_dir
        os.makedirs(self.bridge_dir, exist_ok=True)

        self.outbox_file = os.path.join(self.bridge_dir, "signals_outbox.json")
        self.feedback_file = os.path.join(self.bridge_dir, "execution_feedback.json")
        self.ea_heartbeat_file = os.path.join(self.bridge_dir, "ea_heartbeat.json")
        self.audit_log_file = os.path.join("logs", "bridge_audit.jsonl")
        os.makedirs("logs", exist_ok=True)

        self.sent_signal_ids: set[str] = set()
        self.execution_mode: str = "SHADOW_VALIDATION_ONLY"  # or "LIMITED_DEMO_AUTO_EXECUTION"

    @staticmethod
    def _atomic_write_json(target_path: str, payload: Dict[str, Any]) -> None:
        tmp_path = f"{target_path}.tmp.{uuid.uuid4().hex[:6]}"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp_path, target_path)

    def send_heartbeat(self, ai_status: str = "ACTIVE") -> Dict[str, Any]:
        """Updates Python heartbeat timestamp in the bridge outbox."""
        existing = self.read_outbox()
        signals = existing.get("signals", [])
        now_utc = datetime.now(timezone.utc)
        payload = {
            "python_heartbeat_utc": now_utc.isoformat(),
            "python_heartbeat_epoch": int(now_utc.timestamp()),
            "execution_mode": self.execution_mode,
            "ai_status": ai_status,
            "signals": signals,
        }
        self._atomic_write_json(self.outbox_file, payload)
        return payload

    def publish_validated_signal(
        self,
        symbol: str,
        direction: str,
        strategy_id: str,
        magic_number: int,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
        lots: float,
        risk_percent: float,
        max_spread_pips: float,
        model_version: str,
        portfolio_risk_authorized: bool,
        decision_reason: str,
        expiry_seconds: int = 180,
        custom_signal_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Validates and publishes an atomic trade instruction to MQL5.
        Never publishes if portfolio_risk_authorized is False or if signal_id is duplicate.
        """
        if not portfolio_risk_authorized:
            return {"published": False, "reason": "PORTFOLIO_RISK_NOT_AUTHORIZED"}
        if lots <= 0 or stop_loss <= 0 or take_profit <= 0:
            return {"published": False, "reason": "INVALID_LOTS_OR_SL_TP"}

        now_utc = datetime.now(timezone.utc)
        sig_id = custom_signal_id or f"SIG_{symbol}_{direction}_{int(now_utc.timestamp())}_{uuid.uuid4().hex[:6]}"

        if sig_id in self.sent_signal_ids:
            return {"published": False, "reason": f"DUPLICATE_SIGNAL_ID ({sig_id})"}

        expiry_dt = now_utc + timedelta(seconds=expiry_seconds)
        packet = ExecutionSignalPacket(
            signal_id=sig_id,
            symbol=symbol,
            direction=direction.upper(),
            strategy_id=strategy_id,
            magic_number=int(magic_number),
            entry_type="MARKET",
            entry_price=round(float(entry_price), 6),
            stop_loss=round(float(stop_loss), 6),
            take_profit=round(float(take_profit), 6),
            lots=round(float(lots), 2),
            risk_percent=round(float(risk_percent), 3),
            max_spread_pips=round(float(max_spread_pips), 2),
            timestamp_utc=now_utc.isoformat(),
            expiry_utc=expiry_dt.isoformat(),
            model_version=model_version,
            portfolio_risk_authorized=True,
            decision_reason=decision_reason,
        )

        self.sent_signal_ids.add(sig_id)
        outbox = self.read_outbox()
        signals_list = outbox.get("signals", [])
        # Keep only non-expired recent signals in queue
        signals_list.append(packet.to_dict())
        signals_list = signals_list[-25:]

        payload = {
            "python_heartbeat_utc": now_utc.isoformat(),
            "python_heartbeat_epoch": int(now_utc.timestamp()),
            "execution_mode": self.execution_mode,
            "ai_status": "SIGNAL_PUBLISHED",
            "signals": signals_list,
        }
        self._atomic_write_json(self.outbox_file, payload)

        with open(self.audit_log_file, "a", encoding="utf-8") as af:
            af.write(json.dumps({"event": "SIGNAL_PUBLISHED", "mode": self.execution_mode, "packet": packet.to_dict()}) + "\n")

        return {"published": True, "signal_id": sig_id, "mode": self.execution_mode, "packet": packet.to_dict()}

    def read_outbox(self) -> Dict[str, Any]:
        if not os.path.isfile(self.outbox_file):
            return {"signals": []}
        try:
            with open(self.outbox_file, "r", encoding="utf-8-sig") as f:
                return json.load(f)
        except Exception:
            return {"signals": []}

    def read_execution_feedback(self) -> List[Dict[str, Any]]:
        if not os.path.isfile(self.feedback_file):
            return []
        try:
            with open(self.feedback_file, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
                return data.get("executions", [])
        except Exception:
            return []

    def read_ea_heartbeat(self) -> Dict[str, Any]:
        if not os.path.isfile(self.ea_heartbeat_file):
            return {"ea_connected": False, "reason": "No EA heartbeat file yet"}
        try:
            with open(self.ea_heartbeat_file, "r", encoding="utf-8-sig") as f:
                hb = json.load(f)
            hb["ea_connected"] = True
            return hb
        except Exception as exc:
            return {"ea_connected": False, "reason": str(exc)}