"""Kill switch and alerting (Phase 3.5).

The kill switch is a file, ``KILL_SWITCH.json``, in the MT5 Common bridge folder, so the
EA (v9.70+) honours it **even when Python is dead**:

    {"block_entries": true, "flatten": false, "reason": "...", "set_utc": "..."}

It can be set from the GUI button, from Python (:func:`engage`), by creating the file
by hand, or by an alert-channel command once one is configured. Removing the file (or
``block_entries: false``) releases it.

Alerts always go to ``logs/alerts.jsonl``. Telegram and e-mail are sent only when
``config/alerts.yaml`` enables them and has credentials; none are configured by default.
"""
from __future__ import annotations

import json
import logging
import os
import smtplib
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Any, Dict, Optional

logger = logging.getLogger("AI_Trading_Platform.KillSwitch")
KILL_FILE = "KILL_SWITCH.json"
ALERT_LOG = os.path.join("logs", "alerts.jsonl")
ALERTS_CFG = os.path.join("config", "alerts.yaml")


def _bridge_dir() -> str:
    appdata = os.environ.get("APPDATA", os.path.expanduser("~"))
    return os.path.join(appdata, "MetaQuotes", "Terminal", "Common", "Files", "AI_Trading_Bridge")


def engage(reason: str, flatten: bool = False, bridge_dir: Optional[str] = None) -> Dict[str, Any]:
    d = bridge_dir or _bridge_dir()
    os.makedirs(d, exist_ok=True)
    payload = {"block_entries": True, "flatten": bool(flatten), "reason": reason,
               "set_utc": datetime.now(timezone.utc).isoformat()}
    tmp = os.path.join(d, KILL_FILE + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, os.path.join(d, KILL_FILE))
    alert("KILL_SWITCH_ENGAGED", f"{reason} (flatten={flatten})")
    return payload


def release(bridge_dir: Optional[str] = None) -> bool:
    p = os.path.join(bridge_dir or _bridge_dir(), KILL_FILE)
    if os.path.exists(p):
        os.remove(p)
        alert("KILL_SWITCH_RELEASED", "kill switch file removed")
        return True
    return False


def status(bridge_dir: Optional[str] = None) -> Dict[str, Any]:
    p = os.path.join(bridge_dir or _bridge_dir(), KILL_FILE)
    if not os.path.exists(p):
        return {"block_entries": False, "flatten": False}
    try:
        with open(p, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {"block_entries": True, "flatten": False, "reason": "unreadable kill file -> fail safe"}


def _load_alert_cfg(path: str = ALERTS_CFG) -> Dict[str, Any]:
    if not os.path.exists(path):
        return {}
    import yaml

    with open(path, "r", encoding="utf-8-sig") as f:
        return yaml.safe_load(f) or {}


def alert(kind: str, message: str, cfg_path: str = ALERTS_CFG, log_path: str = ALERT_LOG) -> None:
    """Record an alert and forward it to configured channels. Never raises."""
    rec = {"utc": datetime.now(timezone.utc).isoformat(), "kind": kind, "message": message}
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass
    cfg = _load_alert_cfg(cfg_path)
    text = f"[{kind}] {message}"
    tg = cfg.get("telegram") or {}
    if tg.get("enabled") and tg.get("bot_token") and tg.get("chat_id"):
        try:
            data = urllib.parse.urlencode({"chat_id": tg["chat_id"], "text": text}).encode()
            urllib.request.urlopen(f"https://api.telegram.org/bot{tg['bot_token']}/sendMessage", data, timeout=5)
        except Exception as exc:  # noqa: BLE001
            logger.warning("telegram alert failed: %s", exc)
    em = cfg.get("email") or {}
    if em.get("enabled") and em.get("smtp_host") and em.get("to"):
        try:
            msg = EmailMessage()
            msg["Subject"], msg["From"], msg["To"] = f"Trading alert: {kind}", em.get("from", em["to"]), em["to"]
            msg.set_content(text)
            with smtplib.SMTP(em["smtp_host"], int(em.get("smtp_port", 587)), timeout=10) as s:
                s.starttls()
                if em.get("username"):
                    s.login(em["username"], em["password"])
                s.send_message(msg)
        except Exception as exc:  # noqa: BLE001
            logger.warning("email alert failed: %s", exc)
