from __future__ import annotations
import glob
import hashlib
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Any, Optional

from core.feature_flags import is_enabled

logger = logging.getLogger("AI_Trading_Platform.BridgeServer")

BRIDGE_SCHEMA_VERSION = 2
EA_HEARTBEAT_STALE_SEC = 30
MAX_QUEUED_SIGNALS = 25
MAX_PERSISTED_SENT_IDS = 5000
_REPLACE_RETRIES = 40
_REPLACE_RETRY_SLEEP_SEC = 0.025
_ORPHAN_TMP_MAX_AGE_SEC = 60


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


def signal_checksum(signal_id: str, symbol: str, direction: str, lots: float,
                    stop_loss: float, take_profit: float, expiry_epoch: int) -> str:
    """SHA-256 over the fields the EA acts on.

    The EA rebuilds exactly this string (``DoubleToString`` with 2 and 6 digits)
    and rejects the signal on mismatch, so a half-written or edited packet can
    never open a position.
    """
    canonical = (
        f"{signal_id}|{symbol}|{direction}|{lots:.2f}|"
        f"{stop_loss:.6f}|{take_profit:.6f}|{int(expiry_epoch)}"
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _signal_expiry_epoch(sig: Dict[str, Any]) -> Optional[int]:
    """Expiry of a queued signal as a UTC epoch, from v2 or legacy v1 fields."""
    if "expiry_epoch" in sig:
        try:
            return int(sig["expiry_epoch"])
        except (TypeError, ValueError):
            return None
    raw = sig.get("expiry_utc")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return None


class AtomicMQL5Bridge:
    """
    PHASE 8: PYTHON-TO-MQL5 LOCAL ATOMIC COMMUNICATION BRIDGE
    - Uses MT5's Common Files folder (%APPDATA%\\MetaQuotes\\Terminal\\Common\\Files\\AI_Trading_Bridge)
      so Python and MQL5 communicate with zero DLL dependencies.
    - Writes all files atomically (write .tmp -> flush -> fsync -> os.replace, retried while the
      EA holds the file open) so the EA never reads a partial file.
    - Duplicate signal protection (persisted across restarts), signal expiry pruning,
      heartbeat monitoring, and audit logging.
    - Schema v2 adds ``schema_version``, ``expiry_epoch`` and ``checksum``. Each is an extra
      field, so the pre-upgrade EA keeps working.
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
        self.sent_ids_file = os.path.join(self.bridge_dir, "python_sent_ids.json")
        self.audit_log_file = os.path.join("logs", "bridge_audit.jsonl")
        os.makedirs("logs", exist_ok=True)

        self.sent_signal_ids: set[str] = set()
        # heartbeat and publish both read-modify-write the outbox; serialise them within a process
        self._io_lock = threading.RLock()
        self.execution_mode: str = "SHADOW_VALIDATION_ONLY"  # or "LIMITED_DEMO_AUTO_EXECUTION"
        self.last_write_error: Optional[str] = None

        if is_enabled("bridge_persist_sent_ids"):
            self.sent_signal_ids.update(self._load_sent_ids())
        if is_enabled("bridge_atomic_retry"):
            self._cleanup_orphan_tmp_files()

    # ------------------------------------------------------------------ file I/O

    def _atomic_write_json(self, target_path: str, payload: Dict[str, Any]) -> bool:
        """Write ``payload`` atomically. Returns False (and logs) if the replace keeps failing."""
        tmp_path = f"{target_path}.tmp.{uuid.uuid4().hex[:6]}"
        if not is_enabled("bridge_atomic_retry"):
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            os.replace(tmp_path, target_path)
            return True

        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
        except OSError as exc:
            self._discard_tmp(tmp_path)
            self.last_write_error = f"TMP_WRITE_FAILED: {exc}"
            logger.error("Bridge tmp write failed for %s: %s", target_path, exc)
            return False

        last_exc: Optional[OSError] = None
        for _ in range(_REPLACE_RETRIES):
            try:
                os.replace(tmp_path, target_path)
                self.last_write_error = None
                return True
            except PermissionError as exc:  # EA has the file open (Windows sharing violation)
                last_exc = exc
                time.sleep(_REPLACE_RETRY_SLEEP_SEC)
            except OSError as exc:
                last_exc = exc
                break

        self._discard_tmp(tmp_path)
        self.last_write_error = f"REPLACE_FAILED: {last_exc}"
        logger.error("Bridge atomic replace failed for %s: %s", target_path, last_exc)
        return False

    @staticmethod
    def _discard_tmp(tmp_path: str) -> None:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass

    def _cleanup_orphan_tmp_files(self) -> int:
        """Remove ``*.tmp.*`` files left behind by failed writes from older versions."""
        removed = 0
        now = time.time()
        for path in glob.glob(os.path.join(self.bridge_dir, "*.json.tmp.*")):
            try:
                if now - os.path.getmtime(path) > _ORPHAN_TMP_MAX_AGE_SEC:
                    os.remove(path)
                    removed += 1
            except OSError:
                continue
        if removed:
            logger.info("Removed %d orphan bridge tmp files.", removed)
        return removed

    def _load_sent_ids(self) -> List[str]:
        if not os.path.isfile(self.sent_ids_file):
            return []
        try:
            with open(self.sent_ids_file, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            ids = data.get("sent_signal_ids", [])
            return [str(x) for x in ids] if isinstance(ids, list) else []
        except Exception:  # noqa: BLE001 - a corrupt state file must not block startup
            logger.warning("Could not read %s; starting with an empty sent-ID set.", self.sent_ids_file)
            return []

    def _persist_sent_id(self, sig_id: str) -> None:
        ids = self._load_sent_ids()
        ids.append(sig_id)
        ids = ids[-MAX_PERSISTED_SENT_IDS:]
        self._atomic_write_json(self.sent_ids_file, {"sent_signal_ids": ids})

    # ------------------------------------------------------------------ outbox

    def _build_outbox_payload(self, signals: List[Dict[str, Any]], ai_status: str, now_utc: datetime) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "python_heartbeat_utc": now_utc.isoformat(),
            "python_heartbeat_epoch": int(now_utc.timestamp()),
            "execution_mode": self.execution_mode,
            "ai_status": ai_status,
        }
        if is_enabled("bridge_v2_schema"):
            payload["schema_version"] = BRIDGE_SCHEMA_VERSION
        payload["signals"] = signals  # kept last: the EA scans per-signal chunks to end of file
        return payload

    @staticmethod
    def prune_expired_signals(signals: List[Dict[str, Any]], now_utc: datetime) -> List[Dict[str, Any]]:
        """Keep only signals whose expiry is in the future. Signals without a readable expiry are dropped."""
        now_epoch = int(now_utc.timestamp())
        kept = []
        for sig in signals:
            exp = _signal_expiry_epoch(sig)
            if exp is not None and exp > now_epoch:
                kept.append(sig)
        return kept

    def send_heartbeat(self, ai_status: str = "ACTIVE") -> Dict[str, Any]:
        """Update the Python heartbeat in the outbox. Expired signals are pruned (flag
        ``bridge_prune_expired``), so a fresh heartbeat never makes an old signal look current."""
        with self._io_lock:
            return self._send_heartbeat(ai_status)

    def _send_heartbeat(self, ai_status: str) -> Dict[str, Any]:
        existing = self.read_outbox()
        signals = existing.get("signals", [])
        now_utc = datetime.now(timezone.utc)
        if is_enabled("bridge_prune_expired"):
            signals = self.prune_expired_signals(signals, now_utc)
        payload = self._build_outbox_payload(signals, ai_status, now_utc)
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
        with self._io_lock:
            return self._publish(symbol, direction, strategy_id, magic_number, entry_price, stop_loss, take_profit,
                                 lots, risk_percent, max_spread_pips, model_version, portfolio_risk_authorized,
                                 decision_reason, expiry_seconds, custom_signal_id)

    def _publish(self, symbol, direction, strategy_id, magic_number, entry_price, stop_loss, take_profit, lots,
                 risk_percent, max_spread_pips, model_version, portfolio_risk_authorized, decision_reason,
                 expiry_seconds, custom_signal_id) -> Dict[str, Any]:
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
        packet_dict = packet.to_dict()
        if is_enabled("bridge_v2_schema"):
            expiry_epoch = int(expiry_dt.timestamp())
            packet_dict["schema_version"] = BRIDGE_SCHEMA_VERSION
            packet_dict["expiry_epoch"] = expiry_epoch
            packet_dict["checksum"] = signal_checksum(
                packet.signal_id, packet.symbol, packet.direction, packet.lots,
                packet.stop_loss, packet.take_profit, expiry_epoch,
            )

        outbox = self.read_outbox()
        signals_list = outbox.get("signals", [])
        if is_enabled("bridge_prune_expired"):
            signals_list = self.prune_expired_signals(signals_list, now_utc)
        signals_list.append(packet_dict)
        signals_list = signals_list[-MAX_QUEUED_SIGNALS:]

        payload = self._build_outbox_payload(signals_list, "SIGNAL_PUBLISHED", now_utc)
        if not self._atomic_write_json(self.outbox_file, payload):
            return {"published": False, "reason": f"BRIDGE_WRITE_FAILED ({self.last_write_error})"}

        self.sent_signal_ids.add(sig_id)
        if is_enabled("bridge_persist_sent_ids"):
            self._persist_sent_id(sig_id)

        with open(self.audit_log_file, "a", encoding="utf-8") as af:
            af.write(json.dumps({"event": "SIGNAL_PUBLISHED", "mode": self.execution_mode, "packet": packet_dict}) + "\n")

        return {"published": True, "signal_id": sig_id, "mode": self.execution_mode, "packet": packet_dict}

    # ------------------------------------------------------------------ readers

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
        except Exception as exc:
            return {"ea_connected": False, "reason": f"Unreadable EA heartbeat: {exc}"}

        hb["ea_connected"] = True
        if is_enabled("bridge_heartbeat_staleness"):
            try:
                age = int(datetime.now(timezone.utc).timestamp()) - int(hb.get("ea_epoch", 0))
            except (TypeError, ValueError):
                age = 10**9
            hb["ea_heartbeat_age_sec"] = age
            if age > EA_HEARTBEAT_STALE_SEC:
                hb["ea_connected"] = False
                hb["reason"] = f"EA heartbeat stale ({age}s > {EA_HEARTBEAT_STALE_SEC}s)"
        return hb
