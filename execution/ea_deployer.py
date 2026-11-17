"""Deploy the AI bridge EA (+ its learned settings) to every MT5 terminal that runs it.

For each terminal data folder whose ``MQL5\\Experts`` contains ``AI_Execution_Bridge_EA.mq5``:

1. back up the current ``.mq5`` / ``.ex5`` / ``AI_EA_Learned.mqh`` to ``Experts\\AI_EA_backups\\<utc>``;
2. write the new EA source and learned settings;
3. compile with that terminal's own ``MetaEditor64.exe`` (MT5 reloads the EA on its charts; chart
   inputs are kept);
4. if the compile reports any error, restore the backup and recompile the old source.

Every deployment is appended to ``logs/ea_deploy.jsonl``.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger("AI_Trading_Platform.EADeployer")

EA_NAME = "AI_Execution_Bridge_EA"
LEARNED_NAME = "AI_EA_Learned.mqh"
REPO_DIR = "mql5_bridge"
DEPLOY_LOG = os.path.join("logs", "ea_deploy.jsonl")
BOM_LE, BOM_BE = bytes([0xFF, 0xFE]), bytes([0xFE, 0xFF])


def _repo_file(name: str) -> str:
    from core.profiles import root_dir
    return os.path.join(root_dir(), REPO_DIR, name)


def terminal_data_dirs(appdata: Optional[str] = None) -> List[Dict[str, str]]:
    base = os.path.join(appdata or os.environ.get("APPDATA", ""), "MetaQuotes", "Terminal")
    out = []
    if not os.path.isdir(base):
        return out
    for h in sorted(os.listdir(base)):
        d = os.path.join(base, h)
        origin = os.path.join(d, "origin.txt")
        if not os.path.isfile(origin):
            continue
        try:
            raw = open(origin, "rb").read()
            install = (raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8", "ignore")).strip()
        except (OSError, UnicodeDecodeError):
            continue
        out.append({"data_dir": d, "install_dir": install.strip("﻿"),
                    "metaeditor": os.path.join(install.strip("﻿"), "MetaEditor64.exe"),
                    "experts": os.path.join(d, "MQL5", "Experts")})
    return out


def ai_ea_targets(appdata: Optional[str] = None) -> List[Dict[str, str]]:
    return [t for t in terminal_data_dirs(appdata)
            if os.path.isfile(os.path.join(t["experts"], EA_NAME + ".mq5")) and os.path.isfile(t["metaeditor"])]


_RESULT_RE = re.compile(r"(\d+)\s+errors?,\s+(\d+)\s+warnings?", re.I)


def compile_ea(metaeditor: str, src: str, log_path: str, timeout: int = 180) -> Dict[str, Any]:
    if os.path.exists(log_path):
        os.remove(log_path)
    # MetaEditor wants /compile:"path" (quoting the whole switch fails for paths with spaces)
    subprocess.run(f'"{metaeditor}" /compile:"{src}" /log:"{log_path}"', timeout=timeout,
                   capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    text = ""
    if os.path.isfile(log_path):
        raw = open(log_path, "rb").read()
        text = raw.decode("utf-16", "ignore") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8", "ignore")
    m = None
    for m in _RESULT_RE.finditer(text):
        pass
    if m is None:
        return {"ok": False, "errors": None, "warnings": None, "log_tail": text[-800:]}
    errors, warnings = int(m.group(1)), int(m.group(2))
    return {"ok": errors == 0, "errors": errors, "warnings": warnings, "log_tail": text[-400:]}


def ea_running_today(target: Dict[str, str], day: Optional[str] = None) -> bool:
    """The terminal's MQL5 log of today shows the AI EA loaded on a chart."""
    day = day or datetime.now().strftime("%Y%m%d")
    p = os.path.join(target["data_dir"], "MQL5", "Logs", f"{day}.log") if "data_dir" in target else ""
    if not p or not os.path.isfile(p):
        return False
    raw = open(p, "rb").read()
    text = raw.decode("utf-16", "ignore") if raw[:2] in (BOM_LE, BOM_BE) else raw.decode("utf-8", "ignore")
    return EA_NAME in text


def restart_terminal(install_dir: str, wait_close: int = 40) -> str:
    """Close the terminal gracefully (it saves charts + EAs), start it again. MT5 reloads the new .ex5."""
    exe = os.path.join(install_dir, "terminal64.exe")
    ps = ("$p = Get-Process terminal64 -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq '" + exe + "' }; "
          "if (-not $p) { 'NOT_RUNNING'; exit }; $p | ForEach-Object { $_.CloseMainWindow() | Out-Null }; "
          f"$d=(Get-Date).AddSeconds({wait_close}); "
          "while ((Get-Process -Id $p.Id -ErrorAction SilentlyContinue) -and (Get-Date) -lt $d) { Start-Sleep -Milliseconds 500 }; "
          "if (Get-Process -Id $p.Id -ErrorAction SilentlyContinue) { Stop-Process -Id $p.Id -Force; 'FORCED' } else { 'CLOSED' }; "
          "Start-Process -FilePath '" + exe + "'")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                         timeout=wait_close + 60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    return (out.strip().splitlines() or ["?"])[0]


def _log(rec: Dict[str, Any], path: str = DEPLOY_LOG) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def deploy(learned_text: Optional[str] = None, ea_source: Optional[str] = None, reason: str = "",
           targets: Optional[List[Dict[str, str]]] = None, log_path: str = DEPLOY_LOG,
           restart_running: bool = True) -> List[Dict[str, Any]]:
    """Deploy to all targets. Returns one result per terminal; never raises for a single terminal.

    ``restart_running``: a terminal whose chart runs the EA today is restarted after a successful
    compile, because MT5 does not reload an attached EA after a command-line compile.
    """
    ea_source = ea_source or _repo_file(EA_NAME + ".mq5")
    if learned_text is None:
        with open(_repo_file(LEARNED_NAME), "r", encoding="utf-8") as f:
            learned_text = f.read()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    results = []
    for t in (targets if targets is not None else ai_ea_targets()):
        ex = t["experts"]
        files = {n: os.path.join(ex, n) for n in (EA_NAME + ".mq5", EA_NAME + ".ex5", LEARNED_NAME)}
        bdir = os.path.join(ex, "AI_EA_backups", stamp)
        rec: Dict[str, Any] = {"utc": stamp, "terminal": t["install_dir"], "experts": ex, "reason": reason,
                               "backup": bdir}
        try:
            os.makedirs(bdir, exist_ok=True)
            for n, p in files.items():
                if os.path.isfile(p):
                    shutil.copy2(p, os.path.join(bdir, n))
            shutil.copyfile(ea_source, files[EA_NAME + ".mq5"])
            with open(files[LEARNED_NAME], "w", encoding="utf-8") as f:
                f.write(learned_text)
            res = compile_ea(t["metaeditor"], files[EA_NAME + ".mq5"], os.path.join(bdir, "compile.log"))
            rec.update({"compile": res, "status": "DEPLOYED" if res["ok"] else "COMPILE_FAILED"})
            if res["ok"] and restart_running and ea_running_today(t):
                from core.mt5_session import MT5_LOCK
                with MT5_LOCK:                      # the autopilot may be attached to this terminal
                    rec["restart"] = restart_terminal(t["install_dir"])
            if not res["ok"]:
                for n, p in files.items():
                    b = os.path.join(bdir, n)
                    if os.path.isfile(b):
                        shutil.copy2(b, p)
                    elif n == LEARNED_NAME and os.path.isfile(p):
                        os.remove(p)
                back = compile_ea(t["metaeditor"], files[EA_NAME + ".mq5"], os.path.join(bdir, "restore.log"))
                rec["status"] = "ROLLED_BACK" if back["ok"] else "ROLLBACK_COMPILE_FAILED"
                rec["restore_compile"] = back
        except Exception as exc:  # noqa: BLE001 - report per terminal
            rec.update({"status": "ERROR", "error": f"{type(exc).__name__}: {exc}"})
        _log(rec, log_path)
        results.append(rec)
    return results


def rollback(backup_dir: str, target: Dict[str, str], log_path: str = DEPLOY_LOG) -> Dict[str, Any]:
    """Restore a previous deployment's files from ``backup_dir`` and recompile."""
    ex = target["experts"]
    for n in (EA_NAME + ".mq5", EA_NAME + ".ex5", LEARNED_NAME):
        b = os.path.join(backup_dir, n)
        if os.path.isfile(b):
            shutil.copy2(b, os.path.join(ex, n))
    res = compile_ea(target["metaeditor"], os.path.join(ex, EA_NAME + ".mq5"), os.path.join(backup_dir, "rollback.log"))
    rec = {"utc": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S"), "terminal": target["install_dir"],
           "status": "ROLLBACK_OK" if res["ok"] else "ROLLBACK_FAILED", "from_backup": backup_dir, "compile": res}
    _log(rec, log_path)
    return rec
