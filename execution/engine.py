"""Headless account engine: one background process per account profile (no window).

Started by the GUI as ``MultiPair_AI_Trading_Platform.exe --profile <name> --engine`` (cwd = profile dir).
Every second:

* bridge heartbeat (every 3 s) with the execution mode from ``config/autopilot.json``;
* commands from the GUI in ``config/engine_cmd.json``: ``run_now``, ``pause_until``, ``lab_jobs``, ``stop``;
* COPY-mode trades queued by EA guards in ``config/copy_queue.jsonl`` and entries of routed EAs
  (``ea_router``) -> published on this account's bridge;
* the autopilot cycle (once per closed M15 candle) in a worker thread;
* default profile only: the EA Lab schedule (monitor hourly, Strategy Lab + EA improve daily).

Status for the GUI: ``logs/engine_status.json``. One engine per profile (``database/engine.pid``).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger("AI_Trading_Platform.Engine")

CMD_FILE = os.path.join("config", "engine_cmd.json")
COPY_QUEUE = os.path.join("config", "copy_queue.jsonl")
STATUS_FILE = os.path.join("logs", "engine_status.json")
PID_FILE = os.path.join("database", "engine.pid")
LAB_LOG = os.path.join("logs", "ea_lab.jsonl")


# ---------------------------------------------------------------- small file helpers (also used by the GUI)

def _write_json(path: str, data: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=str)
    os.replace(path + ".tmp", path)


def send_command(profile_dir: str, **cmd: Any) -> None:
    """GUI -> engine. Commands merge; the engine clears the file after reading."""
    p = os.path.join(profile_dir, CMD_FILE)
    cur = read_json(p)
    cur.update(cmd)
    _write_json(p, cur)


def read_json(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def take_command(path: str = CMD_FILE) -> Dict[str, Any]:
    cmd = read_json(path)
    if cmd:
        try:
            os.remove(path)
        except OSError:
            pass
    return cmd


def queue_copy(profile_dir: str, signal: Dict[str, Any]) -> None:
    """EA guard (another process) -> this account's engine. One JSON line per signal."""
    p = os.path.join(profile_dir, COPY_QUEUE)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(signal) + "\n")


def drain_copy_queue(path: str = COPY_QUEUE) -> List[Dict[str, Any]]:
    if not os.path.isfile(path):
        return []
    tmp = path + ".processing"
    try:
        os.replace(path, tmp)
    except OSError:
        return []
    with open(tmp, "r", encoding="utf-8") as f:
        out = [json.loads(x) for x in f if x.strip()]
    os.remove(tmp)
    return out


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)      # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259                                           # STILL_ACTIVE
    except Exception:  # noqa: BLE001 - non-Windows test environments
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def claim_pid(path: str = PID_FILE) -> bool:
    """Single instance per profile: False if another live engine owns the pid file."""
    other = read_json(path).get("pid", 0)
    if other and other != os.getpid() and pid_alive(int(other)):
        return False
    _write_json(path, {"pid": os.getpid(), "started_utc": datetime.now(timezone.utc).isoformat()})
    return True


# ---------------------------------------------------------------- engine

class Engine:
    def __init__(self, profile: str, bridge=None) -> None:
        from core.bridge_server import AtomicMQL5Bridge
        from core.profiles import current_bridge_dir
        self.profile = profile
        self.bridge = bridge or AtomicMQL5Bridge(current_bridge_dir())
        self.cycle_thread: Optional[threading.Thread] = None
        self.lab_thread: Optional[threading.Thread] = None
        self.last_boundary: Optional[int] = None
        self.last_hb = 0.0
        self.last_status = 0.0
        self.pause_until = 0.0
        self.last_cycle: Dict[str, Any] = {}
        self.last_lab: List[str] = []
        self.stop = False

    # -- workers
    def _cycle(self, state) -> None:
        from execution import autopilot
        self.last_cycle = autopilot.run_cycle(self.bridge, state).to_dict()

    def _lab(self, jobs) -> None:
        out = []
        for j in jobs:
            try:
                out.append(j())
            except Exception as exc:  # noqa: BLE001
                out.append(f"{j.__name__}: ERROR {type(exc).__name__}: {exc}")
        os.makedirs("logs", exist_ok=True)
        with open(LAB_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"utc": datetime.now(timezone.utc).isoformat(), "results": out}) + "\n")
        self.last_lab = out

    @staticmethod
    def _busy(t: Optional[threading.Thread]) -> bool:
        return t is not None and t.is_alive()

    # -- one loop iteration (unit-testable)
    def tick(self, now: Optional[float] = None) -> None:
        from core.ea_lab_config import EALabConfig
        from core.profiles import DEFAULT_PROFILE
        from execution import autopilot
        from execution.lab_jobs import JOBS, due_jobs

        now = now or time.time()
        st = autopilot.AutopilotState.load()
        self.bridge.execution_mode = st.execution_mode
        cmd = take_command()
        if cmd.get("stop"):
            self.stop = True
            return
        if "pause_until" in cmd:
            self.pause_until = float(cmd["pause_until"] or 0)
        if now - self.last_hb >= 3:
            self.bridge.send_heartbeat(ai_status=f"ENGINE_{self.profile}_" + ("AUTOPILOT_ON" if st.enabled else "ONLINE"))
            self.last_hb = now

        copies = drain_copy_queue()
        try:                                        # entries of routed (backtest-validated) EAs
            from execution.ea_router import collect_requests
            copies += collect_requests(self.bridge.bridge_dir)
        except Exception:  # noqa: BLE001
            logger.exception("routed EA requests failed")
        if copies:
            from execution import kill_switch
            if kill_switch.status(self.bridge.bridge_dir).get("block_entries"):
                logger.info("kill switch on: %d copy signals dropped", len(copies))
            else:
                autopilot.publish_signals(self.bridge, copies)

        paused = now < self.pause_until
        if not self._busy(self.cycle_thread) and not paused:
            boundary = autopilot.cycle_due(now, self.last_boundary) if st.enabled else None
            if cmd.get("run_now") or boundary is not None:
                if boundary is not None:
                    self.last_boundary = boundary
                self.cycle_thread = threading.Thread(target=self._cycle, args=(st,), daemon=True)
                self.cycle_thread.start()

        if self.profile == DEFAULT_PROFILE and not self._busy(self.lab_thread) and not paused:
            jobs = [JOBS[n] for n in cmd.get("lab_jobs", []) if n in JOBS]
            if not jobs and not self._busy(self.cycle_thread):
                cfg = EALabConfig.load()
                jobs = due_jobs(cfg, datetime.now(timezone.utc))
                if jobs:
                    cfg.save()
            if jobs:
                self.lab_thread = threading.Thread(target=self._lab, args=(jobs,), daemon=True)
                self.lab_thread.start()

        if now - self.last_status >= 5:
            _write_json(STATUS_FILE, {
                "pid": os.getpid(), "profile": self.profile, "utc": datetime.now(timezone.utc).isoformat(),
                "autopilot_enabled": st.enabled, "execution_mode": st.execution_mode,
                "cycle_running": self._busy(self.cycle_thread), "lab_running": self._busy(self.lab_thread),
                "paused": paused, "next_cycle_epoch": autopilot.next_cycle_epoch(now),
                "last_cycle": self.last_cycle, "last_lab": self.last_lab})
            self.last_status = now

    def run(self) -> int:
        if not claim_pid():
            logger.warning("another engine already runs profile %s", self.profile)
            return 2
        while not self.stop:
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - the engine must survive any single failure
                logger.exception("engine tick failed")
            time.sleep(1.0)
        for t in (self.cycle_thread, self.lab_thread):
            if t is not None:
                t.join(timeout=180)
        try:
            os.remove(PID_FILE)
        except OSError:
            pass
        return 0


def main(profile: str) -> int:
    os.makedirs("logs", exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(name)s | %(message)s",
                        handlers=[logging.FileHandler(os.path.join("logs", "engine.log"), encoding="utf-8")])
    return Engine(profile).run()
