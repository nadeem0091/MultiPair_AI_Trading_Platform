"""Find the EAs attached to an account's MT5 terminal and adopt them automatically.

Reads the terminal's own files (no MT5 connection needed):

* ``<data dir>/MQL5/Profiles/Charts/<profile>/chartNN.chr``: chart symbol / timeframe, the attached
  expert (name, path) and its inputs. Every input whose name contains "magic" is a strategy id.
* ``<data dir>/MQL5/Experts/<path>.mq5`` (when the source is there): the header description and the
  order comment used with each magic input (``..., InpV01_Magic, "V01_Wyckoff_JAC_" ...``) as the
  strategy name.

``sync_profile`` then:

1. adds each new magic to the profile's ``config/ea_filter.json`` (mode ``GUARD``, ``auto: true``;
   sources already there are never changed, so the user's own choices win);
2. writes ``reports/attached_eas.json`` for the GUI.

The AI bridge EA itself is skipped.
"""
from __future__ import annotations

import glob
import json
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

AI_EA_PREFIX = "AI_Execution_Bridge"
REPORT = os.path.join("reports", "attached_eas.json")
_MAGIC_KEY = re.compile(r"magic", re.I)


def read_text(path: str) -> str:
    with open(path, "rb") as f:
        raw = f.read()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    if len(raw) > 1 and raw[1:2] == b"\x00":
        return raw.decode("utf-16-le", errors="replace")
    return raw.decode("utf-8-sig", errors="replace")


def terminal_data_dir(terminal_path: str, appdata: Optional[str] = None) -> Optional[str]:
    """``%APPDATA%/MetaQuotes/Terminal/<hash>`` whose origin.txt is this terminal's install folder."""
    if not terminal_path or terminal_path == "AUTO_DETECT":
        return None
    install = os.path.normcase(os.path.dirname(os.path.abspath(terminal_path))).rstrip("\\/")
    portable = os.path.dirname(os.path.abspath(terminal_path))
    if os.path.isdir(os.path.join(portable, "MQL5", "Profiles")):
        return portable
    base = os.path.join(appdata or os.environ.get("APPDATA", ""), "MetaQuotes", "Terminal")
    for origin in glob.glob(os.path.join(base, "*", "origin.txt")):
        try:
            if os.path.normcase(read_text(origin).strip()).rstrip("\\/") == install:
                return os.path.dirname(origin)
        except OSError:
            continue
    return None


def _period(ptype: str, psize: str) -> str:
    try:
        t, s = int(ptype), int(psize)
    except ValueError:
        return "?"
    return {0: f"M{s}", 1: f"H{s}", 2: "D1", 3: "W1", 4: "MN1"}.get(t, "?")


def parse_chr(text: str) -> Optional[Dict[str, Any]]:
    """Chart symbol, timeframe and the attached expert with its inputs; None when no expert."""
    if "<expert>" not in text:
        return None
    head = text.split("<window>", 1)[0]

    def first(key: str) -> str:
        m = re.search(rf"^{key}=(.*)$", head, re.M)
        return m.group(1).strip() if m else ""

    block = text.split("<expert>", 1)[1].split("</expert>", 1)[0]
    name = re.search(r"^name=(.*)$", block, re.M)
    path = re.search(r"^path=(.*)$", block, re.M)
    inputs: Dict[str, str] = {}
    if "<inputs>" in block:
        for line in block.split("<inputs>", 1)[1].split("</inputs>", 1)[0].splitlines():
            if "=" in line and not line.startswith("="):
                k, v = line.split("=", 1)
                inputs[k.strip()] = v.strip()
    return {"symbol": first("symbol"), "timeframe": _period(first("period_type"), first("period_size")),
            "name": name.group(1).strip() if name else "", "path": path.group(1).strip() if path else "",
            "inputs": inputs}


def magic_inputs(inputs: Dict[str, str]) -> Dict[str, int]:
    """Input name -> magic number (only inputs called *magic* with a positive integer value)."""
    out = {}
    for k, v in inputs.items():
        if _MAGIC_KEY.search(k):
            try:
                n = int(float(v))
            except ValueError:
                continue
            if n > 0:
                out[k] = n
    return out


def source_info(src: str) -> Dict[str, Any]:
    """Description lines from the .mq5 header and the order comment used per magic input."""
    desc = []
    for line in src.splitlines()[:60]:
        s = line.strip()
        m = re.match(r"^#property\s+description\s+\"(.*)\"", s)
        if m:
            desc.append(m.group(1))
        elif s.startswith("//|") and len(s.strip("/|-+ ")) > 3 and not re.search(r"copyright|https?://|\.mq5", s, re.I):
            desc.append(s.strip("/| ").rstrip("|").strip())
    labels: Dict[str, str] = {}
    for var, label in re.findall(r"(\w*[Mm]agic\w*)\s*,\s*\"([^\"]+)\"", src):
        labels.setdefault(var, label.rstrip("_ ").strip())
    for var, comment in re.findall(r"input\s+\w+\s+(\w*[Mm]agic\w*)\s*=\s*[^;]+;\s*//\s*(.+)", src):
        labels.setdefault(var, comment.strip())
    # Magic numbers fixed in code: "#define MAGIC_BASE 960000" + "magic >= MAGIC_BASE + 1 && magic <= MAGIC_BASE + 60"
    defines = {k: int(v) for k, v in re.findall(r"#define\s+(\w*MAGIC\w*)\s+(\d+)", src, re.I)}
    ranges = []
    for base, lo, base2, hi in re.findall(r"magic\s*>=\s*(\w+)\s*\+\s*(\d+)\s*&&\s*magic\s*<=\s*(\w+)\s*\+\s*(\d+)", src):
        if base in defines and base2 == base:
            ranges.append((defines[base] + int(lo), defines[base] + int(hi)))
    if not ranges:
        ranges = [(v, v) for v in defines.values() if v > 0]
    return {"description": desc[:20], "labels": labels, "magic_ranges": ranges[:1]}


def discover(terminal_path: str, appdata: Optional[str] = None) -> List[Dict[str, Any]]:
    """Every non-AI expert attached to a chart of this terminal (all chart profiles)."""
    data = terminal_data_dir(terminal_path, appdata)
    if not data:
        return []
    out, seen = [], set()
    for chr_path in sorted(glob.glob(os.path.join(data, "MQL5", "Profiles", "Charts", "*", "*.chr"))):
        try:
            ch = parse_chr(read_text(chr_path))
        except OSError:
            continue
        if not ch or not ch["name"] or ch["name"].startswith(AI_EA_PREFIX):
            continue
        key = (ch["name"], ch["symbol"], ch["timeframe"], json.dumps(ch["inputs"], sort_keys=True))
        if key in seen:
            continue
        seen.add(key)
        ch["chart_profile"] = os.path.basename(os.path.dirname(chr_path))
        rel = (ch["path"] or ch["name"] + ".ex5").replace("/", "\\")
        mq5 = os.path.join(data, "MQL5", rel[:-4] + ".mq5" if rel.lower().endswith(".ex5") else rel)
        info: Dict[str, Any] = {"description": [], "labels": {}, "magic_ranges": []}
        if os.path.isfile(mq5):
            try:
                info = source_info(read_text(mq5))
            except OSError:
                pass
        ch["source"] = mq5 if os.path.isfile(mq5) else ""
        ch["description"] = info["description"]
        mags = magic_inputs(ch["inputs"])
        disabled = {k[:-len("_Magic")] for k in mags if k.endswith("_Magic")
                    and str(ch["inputs"].get(k[:-len("_Magic")] + "_On", "true")).lower() == "false"}
        ch["strategies"] = [{"magic": m, "input": k, "enabled": k[:-len("_Magic")] not in disabled,
                             "label": info["labels"].get(k) or (ch["name"] if len(mags) == 1 else f"{ch['name']} {k}")}
                            for k, m in mags.items()]
        if not mags:
            for lo, hi in info.get("magic_ranges", []):
                if 0 < hi - lo < 500:
                    ch["strategies"] += [{"magic": m, "input": "", "enabled": True,
                                          "label": f"{ch['name']} #{m - lo + 1}" if hi > lo else ch["name"]}
                                         for m in range(lo, hi + 1)]
        out.append(ch)
    return out


def sync_profile(profile_dir: str, appdata: Optional[str] = None) -> List[Dict[str, Any]]:
    """Adopt the EAs attached to this profile's terminal (see module doc). Returns what was found."""
    from execution.ea_guard import load_filter, save_filter, source_defaults
    from execution.engine import read_json
    env = read_json(os.path.join(profile_dir, "config", "settings.json")).get("environment", {})
    eas = discover(env.get("mt5_terminal_path", ""), appdata)
    fpath = os.path.join(profile_dir, "config", "ea_filter.json")
    filt = load_filter(fpath)
    changed = False
    for ea in eas:
        for s in ea["strategies"]:
            key = str(s["magic"])
            if key not in filt["sources"]:
                filt["sources"][key] = {**source_defaults(s["label"]), "auto": True, "ea": ea["name"],
                                        "mode": "GUARD" if s["enabled"] else "OFF"}
                changed = True
    if changed:
        save_filter(filt, fpath)
    acct = read_json(os.path.join(profile_dir, "reports", "phase2_broker_audit.json")).get("readiness", {}).get("account", {})
    login = int(acct.get("login", 0) or 0)
    old = read_json(os.path.join(profile_dir, REPORT))
    if old.get("eas") != eas or old.get("login") != login:
        from execution.engine import _write_json
        _write_json(os.path.join(profile_dir, REPORT), {
            "utc": datetime.now(timezone.utc).isoformat(), "login": login,
            "terminal": env.get("mt5_terminal_path", ""), "eas": eas})
    return eas
