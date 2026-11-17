"""Keeps one background engine per account (and a guard where EA filters are set) running.

Every 2 minutes it also reads the EAs attached in each account's terminal (``ea_discovery``) and
adds their magic numbers to that account's EA filter (GUARD), so the guard starts on its own.

Processes are children of the GUI: closing the app stops them, so "app closed = no trading" stays
true and the .exe can be replaced. A process found alive from an earlier run (pid file) is reused.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from typing import Dict, Tuple

from core import profiles
from execution.engine import pid_alive, read_json, send_command

RELAUNCH_EVERY_SEC = 30
DISCOVER_EVERY_SEC = 120


def _pid(profile_dir: str, mode: str) -> int:
    f = "engine.pid" if mode == "engine" else "ea_guard.pid"
    return int(read_json(os.path.join(profile_dir, "database", f)).get("pid", 0) or 0)


def guard_needed(profile_dir: str) -> bool:
    from execution.ea_guard import active_sources, load_filter
    return bool(active_sources(load_filter(os.path.join(profile_dir, "config", "ea_filter.json"))))


class Supervisor:
    def __init__(self) -> None:
        self.procs: Dict[Tuple[str, str], subprocess.Popen] = {}
        self.last_try: Dict[Tuple[str, str], float] = {}
        self.last_discover = 0.0

    def _launch(self, profile: str, mode: str) -> None:
        root = profiles.root_dir()
        cmd = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.join(root, "main.py")]
        self.procs[(profile, mode)] = subprocess.Popen(
            cmd + ["--profile", profile, f"--{mode}"], cwd=root,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def running(self, profile: str, mode: str) -> bool:
        p = self.procs.get((profile, mode))
        if p is not None and p.poll() is None:
            return True
        return pid_alive(_pid(profiles.profile_dir(profile), mode))

    def ensure(self) -> None:
        now = time.time()
        if now - self.last_discover >= DISCOVER_EVERY_SEC:
            self.last_discover = now
            from execution.ea_discovery import sync_profile
            for info in profiles.list_profiles():
                try:                          # EAs attached in this account's terminal -> EA filter (GUARD)
                    sync_profile(info["dir"])
                except Exception:  # noqa: BLE001 - discovery must never stop the engines
                    pass
                try:                          # signal terminal of routed (backtest-validated) EAs
                    from execution.ea_router import ensure_running
                    ensure_running(info["name"], info["dir"])
                except Exception:  # noqa: BLE001
                    pass
        for info in profiles.list_profiles():
            name = info["name"]
            wanted = ["engine"] + (["guard"] if guard_needed(info["dir"]) else [])
            for mode in wanted:
                key = (name, mode)
                if self.running(name, mode) or now - self.last_try.get(key, 0) < RELAUNCH_EVERY_SEC:
                    continue
                self.last_try[key] = now
                self._launch(name, mode)

    def stop_all(self, wait_sec: float = 15.0) -> None:
        for info in profiles.list_profiles():
            send_command(info["dir"], stop=True)
            try:
                from execution.ea_router import signal_dir, stop_signal_terminal
                if os.path.isdir(signal_dir(info["name"])):
                    stop_signal_terminal(info["name"])
            except Exception:  # noqa: BLE001
                pass
            gp = _pid(info["dir"], "guard")
            if gp and pid_alive(gp):
                try:
                    os.kill(gp, 9)
                except OSError:
                    pass
        deadline = time.time() + wait_sec
        for (name, mode), p in self.procs.items():
            if p.poll() is None:
                try:
                    p.wait(timeout=max(0.1, deadline - time.time()))
                except subprocess.TimeoutExpired:
                    p.kill()
