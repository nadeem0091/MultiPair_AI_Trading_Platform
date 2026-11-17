"""Account profiles: run several brokers / MT5 accounts side by side.

Each profile is one app instance with its own working directory::

    <root>/profiles/<name>/
        profile.json      name, terminal path, bridge folder
        config/           copied from <root>/config at creation (edit ftmo_rules.json etc. per account)
        models/  reports/  database/  logs/

and its own **bridge folder** ``Common\\Files\\<bridge_folder>``, which the EA on that terminal must
use (EA input ``InpBridgeFolder``). Two terminals reading the same bridge folder would both execute
every signal, so bridge folders must be unique, and the autopilot also refuses to publish when the
EA heartbeat belongs to a different account login than the one Python is connected to.

The root folder itself is the ``default`` profile (bridge folder ``AI_Trading_Bridge``), so existing
installs behave exactly as before. Start another profile with ``--profile <name>``.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from typing import Dict, List, Optional

PLATFORM_ROOT = r"C:\MultiPair_AI_Trading_Platform"
DEFAULT_PROFILE = "default"
DEFAULT_BRIDGE_FOLDER = "AI_Trading_Bridge"
_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
# Per-account state that must never be copied from another account
_NO_COPY = {"autopilot.json"}

_active: str = DEFAULT_PROFILE


def root_dir() -> str:
    return PLATFORM_ROOT if os.path.isdir(PLATFORM_ROOT) else os.getcwd()


def profiles_dir(root: Optional[str] = None) -> str:
    return os.path.join(root or root_dir(), "profiles")


def profile_dir(name: str, root: Optional[str] = None) -> str:
    root = root or root_dir()
    return root if name == DEFAULT_PROFILE else os.path.join(profiles_dir(root), name)


def common_files_dir() -> str:
    appdata = os.environ.get("APPDATA", os.path.expanduser("~"))
    return os.path.join(appdata, "MetaQuotes", "Terminal", "Common", "Files")


def _read_settings(pdir: str) -> Dict:
    try:
        with open(os.path.join(pdir, "config", "settings.json"), "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def profile_info(name: str, root: Optional[str] = None) -> Dict[str, str]:
    env = _read_settings(profile_dir(name, root)).get("environment", {})
    return {"name": name, "dir": profile_dir(name, root),
            "terminal_path": env.get("mt5_terminal_path", "AUTO_DETECT"),
            "bridge_folder": env.get("bridge_folder", DEFAULT_BRIDGE_FOLDER)}


def list_profiles(root: Optional[str] = None) -> List[Dict[str, str]]:
    out = [profile_info(DEFAULT_PROFILE, root)]
    pd = profiles_dir(root)
    if os.path.isdir(pd):
        for n in sorted(os.listdir(pd)):
            if _NAME_RE.match(n) and os.path.isfile(os.path.join(pd, n, "config", "settings.json")):
                out.append(profile_info(n, root))
    return out


def create_profile(name: str, terminal_path: str, bridge_folder: Optional[str] = None,
                   root: Optional[str] = None) -> Dict[str, str]:
    """Create ``profiles/<name>`` from the root config. Raises ValueError on a bad or clashing setup."""
    root = root or root_dir()
    if not _NAME_RE.match(name or "") or name.lower() == DEFAULT_PROFILE:
        raise ValueError("Profile name: 1-32 letters, digits, '_' or '-', and not 'default'")
    bridge_folder = bridge_folder or f"{DEFAULT_BRIDGE_FOLDER}_{name}"
    if not _NAME_RE.match(bridge_folder):
        raise ValueError("Bridge folder: letters, digits, '_' or '-' only")
    existing = list_profiles(root)
    if any(p["name"].lower() == name.lower() for p in existing):
        raise ValueError(f"Profile '{name}' already exists")
    for p in existing:
        if p["bridge_folder"].lower() == bridge_folder.lower():
            raise ValueError(f"Bridge folder '{bridge_folder}' is already used by profile '{p['name']}'")
        if terminal_path != "AUTO_DETECT" and os.path.normcase(p["terminal_path"]) == os.path.normcase(terminal_path):
            raise ValueError(f"Terminal is already used by profile '{p['name']}' (one terminal = one account)")
    if terminal_path == "AUTO_DETECT" or not terminal_path.lower().endswith("terminal64.exe"):
        raise ValueError("Give the full path to this broker's terminal64.exe (AUTO_DETECT would pick FTMO)")

    pdir = profile_dir(name, root)
    os.makedirs(pdir)
    try:
        shutil.copytree(os.path.join(root, "config"), os.path.join(pdir, "config"),
                        ignore=lambda d, files: [f for f in files if f in _NO_COPY])
        if os.path.isdir(os.path.join(root, "models")):
            shutil.copytree(os.path.join(root, "models"), os.path.join(pdir, "models"))
        for sub in ("reports", "database", "logs", "models"):
            os.makedirs(os.path.join(pdir, sub), exist_ok=True)
        sp = os.path.join(pdir, "config", "settings.json")
        settings = _read_settings(pdir)
        settings.setdefault("environment", {})
        settings["environment"]["mt5_terminal_path"] = terminal_path
        settings["environment"]["bridge_folder"] = bridge_folder
        with open(sp, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2)
        with open(os.path.join(pdir, "profile.json"), "w", encoding="utf-8") as f:
            json.dump({"name": name, "terminal_path": terminal_path, "bridge_folder": bridge_folder,
                       "created_utc": datetime.now(timezone.utc).isoformat()}, f, indent=2)
    except Exception:
        shutil.rmtree(pdir, ignore_errors=True)
        raise
    return profile_info(name, root)


def parse_profile_arg(argv: List[str]) -> str:
    for i, a in enumerate(argv):
        if a == "--profile" and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--profile="):
            return a.split("=", 1)[1]
    return DEFAULT_PROFILE


def activate(argv: List[str], root: Optional[str] = None) -> str:
    """Switch the working directory to the requested profile. Call before importing the GUI."""
    global _active
    name = parse_profile_arg(argv)
    pdir = profile_dir(name, root)
    if not os.path.isfile(os.path.join(pdir, "config", "settings.json")):
        raise SystemExit(f"Unknown profile '{name}' (no {pdir}\\config\\settings.json)")
    os.chdir(pdir)
    _active = name
    return name


def active_profile() -> str:
    return _active


def current_bridge_dir() -> str:
    """Bridge folder of the profile in the current working directory."""
    env = _read_settings(os.getcwd()).get("environment", {})
    return os.path.join(common_files_dir(), env.get("bridge_folder", DEFAULT_BRIDGE_FOLDER))


def configured_terminal_path() -> str:
    return _read_settings(os.getcwd()).get("environment", {}).get("mt5_terminal_path", "AUTO_DETECT")


def launch(name: str, root: Optional[str] = None) -> subprocess.Popen:
    """Start another app instance for profile ``name``."""
    root = root or root_dir()
    cmd = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.join(root, "main.py")]
    return subprocess.Popen(cmd + ["--profile", name], cwd=root)


def profile_for_terminal(terminal_path: str, root: Optional[str] = None) -> Optional[str]:
    """Profile whose configured terminal is ``terminal_path`` (the main profile also matches AUTO_DETECT -> FTMO)."""
    norm = os.path.normcase(os.path.abspath(terminal_path or ""))
    for p in list_profiles(root):
        tp = p["terminal_path"]
        if tp != "AUTO_DETECT" and os.path.normcase(os.path.abspath(tp)) == norm:
            return p["name"]
    return None
