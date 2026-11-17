"""Put the validated strategies of an uploaded EA into the AI execution bridge.

After ``ea_shadow_tester`` backtests an EA on an account, every strategy with verdict EDGE
(shadow ``SHADOW_PASS``) is **routed** on that account:

1. **Routed build** ``<EA>_AI.mq5``: your source with ``AI_Route.mqh`` included first. ``CTrade`` and
   ``OrderSend`` are replaced, so the EA never trades. Each entry of a validated strategy (by magic)
   becomes a request file in ``Common\\Files\\<bridge>\\ea_requests``. Other strategies do nothing.
2. **Signal terminal** ``tester_terminals/<profile>_signals``: a portable copy of the account's
   terminal, logged in, running the routed EA on a chart. The live terminal is not touched and needs
   no attachment. AutoTrading is off, except when the account has no AI bridge EA running anywhere
   (no fresh heartbeat when the first strategy is routed): then this terminal also runs the AI bridge
   EA (``InpBridgeFolder`` = the account's bridge) and executes the account's AI signals.
3. **Engine**: every second the account's engine reads the requests (``collect_requests``), drops
   stale ones (> 3 min), sizes each with the strategy risk % and the account's symbol specs, and
   queues it like a COPY signal. Then the normal publish path applies the news filter, the kill
   switch and the live sizer before the AI bridge EA opens it with the routed AI magic
   (967000-967999). The AI EA's learned rules, loss floor and exits apply as for any AI trade.

Routes per account: ``config/ea_routes.json``. Routed magics (global, unique): root
``config/ea_routed_magics.json``.
"""
from __future__ import annotations

import glob
import json
import re
import logging
import os
import shutil
import subprocess
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger("AI_Trading_Platform.EARouter")

ROUTES = os.path.join("config", "ea_routes.json")
MAGICS = os.path.join("config", "ea_routed_magics.json")
REQ_DIR = "ea_requests"
ROUTED_BASE = 967000
MAX_AGE_SEC = 180
SIGNAL_SUFFIX = "_signals"
CHART_PROFILE = "AIRoute"


def _root() -> str:
    from core.profiles import root_dir
    return root_dir()


def _read(path: str) -> Dict[str, Any]:
    from execution.engine import read_json
    return read_json(path)


def _write(path: str, d: Dict[str, Any]) -> None:
    from execution.engine import _write_json
    _write_json(path, d)


def routed_magic(ea: str, magic: int, path: Optional[str] = None) -> int:
    """Stable AI magic (967000-967999) for (EA, strategy magic), shared by all accounts."""
    path = path or os.path.join(_root(), MAGICS)
    d = _read(path)
    key = f"{ea}|{magic}"
    if key not in d:
        used = set(d.values())
        n = next(i for i in range(1000) if ROUTED_BASE + i not in used)
        d[key] = ROUTED_BASE + n
        _write(path, d)
    return int(d[key])


def routed_source(src: str, ea: str, bridge_folder: str, allowed: Dict[int, int]) -> str:
    """Your EA source with the router in front (see AI_Route.mqh)."""
    mags = sorted(allowed)
    head = ["// ---- added by MultiPair AI platform: entries go to the AI bridge, this EA never trades ----",
            "#include <Trade\\Trade.mqh>",
            f'const string AIR_BRIDGE = "{bridge_folder}";',
            f'const string AIR_EA = "{ea}";',
            "const ulong AIR_ALLOWED[] = {" + ", ".join(str(m) for m in mags) + "};",
            "const long  AIR_ROUTED[]  = {" + ", ".join(str(allowed[m]) for m in mags) + "};",
            '#include "AI_Route.mqh"',
            "// ---- original EA ----", ""]
    return "\n".join(head) + src


def build_routed(ea_file: str, ea: str, live_data: str, live_metaeditor: str, bridge_folder: str,
                 allowed: Dict[int, int]) -> str:
    """Write + compile ``<ea>_AI.mq5`` in the live terminal's MQL5\\Experts\\MyEAs. Returns the .ex5 path."""
    from execution.ea_deployer import compile_ea
    from execution.ea_discovery import read_text
    if not ea_file.lower().endswith(".mq5"):
        raise ValueError("routing needs the EA's .mq5 source")
    d = os.path.join(live_data, "MQL5", "Experts", "MyEAs", "_platform")
    os.makedirs(d, exist_ok=True)
    shutil.copyfile(os.path.join(_root(), "mql5_bridge", "AI_Route.mqh"), os.path.join(d, "AI_Route.mqh"))
    srcdir = os.path.dirname(os.path.abspath(ea_file))
    for f in os.listdir(srcdir):
        if f.lower().endswith(".mqh") and f != "AI_Route.mqh":
            if os.path.normcase(os.path.join(srcdir, f)) != os.path.normcase(os.path.join(d, f)):
                shutil.copyfile(os.path.join(srcdir, f), os.path.join(d, f))
    name = f"{ea}_AI"
    dst = os.path.join(d, name + ".mq5")
    with open(dst, "w", encoding="utf-8") as f:
        f.write(routed_source(read_text(ea_file), ea, bridge_folder, allowed))
    res = compile_ea(live_metaeditor, dst, os.path.join(d, name + ".compile.log"))
    ex5 = os.path.join(d, name + ".ex5")
    if not res["ok"] or not os.path.isfile(ex5):
        raise RuntimeError(f"routed build failed ({res.get('errors')} errors): {res.get('log_tail', '')[-300:]}")
    return ex5


# ---------------------------------------------------------------- signal terminal

_EXIT_WORDS = re.compile(r"basket|friday|closeall|close_all|closeon|flatten|equitystop|trail", re.I)
_LOSS_WORDS = re.compile(r"dailyloss|daily_loss|maxloss|max_loss|drawdown|maxdd|equitystop", re.I)


def exit_input_overrides(src: str) -> Dict[str, str]:
    """bool inputs that make the EA close / manage positions (basket TP, Friday close, ...) -> false.

    The routed copy runs on the same account, so it would otherwise act on every real position
    (its closes are no-ops, but it would retry on every tick)."""
    out = {k: "false" for k, v in re.findall(r"input\s+bool\s+(\w+)\s*=\s*(true|false)", src)
           if v == "true" and _EXIT_WORDS.search(k)}
    # the EA's own loss limits would block its entries / close everything: the AI side owns account risk
    out.update({k: "0.0" for k, v in re.findall(r"input\s+double\s+(\w+)\s*=\s*([0-9.]+)", src)
                if float(v) > 0 and _LOSS_WORDS.search(k)})
    return out


def _chart(template: str, symbol: str, period: str, expert_name: str, expert_path: str,
           inputs: Optional[Dict[str, str]] = None) -> str:
    """A chart file from a live chart template: our symbol / timeframe and our expert (default inputs)."""
    ptype, psize = {"M": 0, "H": 1, "D": 2, "W": 3}[period[0].upper()], int(period[1:] or 1)
    head, rest = template.split("<window>", 1) if "<window>" in template else (template, "")
    head = re.sub(r"^symbol=.*$", f"symbol={symbol}", head, count=1, flags=re.M)
    head = re.sub(r"^period_type=.*$", f"period_type={ptype}", head, count=1, flags=re.M)
    head = re.sub(r"^period_size=.*$", f"period_size={psize}", head, count=1, flags=re.M)
    body = "<window>" + rest if rest else ""
    body = re.sub(r"<expert>.*?</expert>\s*", "", body, flags=re.S)
    head = re.sub(r"<expert>.*?</expert>\s*", "", head, flags=re.S)
    inp = ("<inputs>\n" + "".join(f"{k}={v}\n" for k, v in inputs.items()) + "</inputs>\n") if inputs else ""
    expert = f"<expert>\nname={expert_name}\npath={expert_path}\nexpertmode=1\n{inp}</expert>\n"
    return head.rstrip() + "\n" + expert + body if body else head.rstrip() + "\n" + expert + "</chart>\n"


def signal_dir(profile: str) -> str:
    return os.path.join(_root(), "tester_terminals", profile + SIGNAL_SUFFIX)


def _running_path(exe: str) -> bool:
    from execution.terminal_monitor import running_terminals
    return any(os.path.normcase(p) == os.path.normcase(exe) for p in running_terminals())


def stop_signal_terminal(profile: str) -> None:
    exe = os.path.join(signal_dir(profile), "terminal64.exe")
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    f"Get-Process terminal64 -ErrorAction SilentlyContinue | Where-Object {{ $_.Path -eq '{exe}' }} | Stop-Process -Force"],
                   capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def prepare_signal_terminal(profile: str, terminal_path: str, routes: Dict[str, Any]) -> str:
    """Create / update the signal terminal: install copy, login, AutoTrading OFF, one chart per routed EA."""
    from execution.ea_discovery import read_text, terminal_data_dir
    from execution.ea_shadow_tester import ensure_clone
    live = terminal_data_dir(terminal_path)
    if not live:
        raise RuntimeError(f"No data folder for {terminal_path}")
    sd = signal_dir(profile)
    base = ensure_clone(profile + SIGNAL_SUFFIX, terminal_path, [], [])
    assert base["clone"] == sd
    with open(os.path.join(sd, "config", "common.ini"), "r", encoding="utf-16") as f:
        ini = f.read()
    ini = ini.replace("ProfileLast=Tester", f"ProfileLast={CHART_PROFILE}")
    executor = bool(routes.get("executor"))
    if executor:            # this terminal also runs the AI bridge EA for the account: AutoTrading on
        ini = ini.replace("Enabled=0", "Enabled=1").replace("AllowLiveTrading=0", "AllowLiveTrading=1")
    with open(os.path.join(sd, "config", "common.ini"), "w", encoding="utf-16") as f:
        f.write(ini)
    tpls = sorted(glob.glob(os.path.join(live, "MQL5", "Profiles", "Charts", "*", "*.chr")))
    template = read_text(tpls[0]) if tpls else "<chart>\nsymbol=EURUSD\nperiod_type=1\nperiod_size=1\n</chart>\n"
    charts = os.path.join(sd, "MQL5", "Profiles", "Charts", CHART_PROFILE)
    shutil.rmtree(charts, ignore_errors=True)
    os.makedirs(charts)
    exp = os.path.join(sd, "MQL5", "Experts", "MyEAs")
    os.makedirs(exp, exist_ok=True)
    first = 1
    if executor:
        src = _ai_ea_ex5(live)
        shutil.copyfile(src, os.path.join(sd, "MQL5", "Experts", "AI_Execution_Bridge_EA.ex5"))
        with open(os.path.join(charts, "chart01.chr"), "w", encoding="utf-16") as f:
            f.write(_chart(template, routes.get("executor_symbol", "EURUSD"), "M15", "AI_Execution_Bridge_EA",
                           "Experts\AI_Execution_Bridge_EA.ex5",
                           {"InpBridgeFolder": routes["bridge_folder"], "InpAllowDemoAutoExecution": "true"}))
        first = 2
    for i, (ea, r) in enumerate(sorted(routes.get("eas", {}).items()), first):
        shutil.copyfile(r["ex5"], os.path.join(exp, os.path.basename(r["ex5"])))
        name = os.path.splitext(os.path.basename(r["ex5"]))[0]
        with open(os.path.join(charts, f"chart{i:02d}.chr"), "w", encoding="utf-16") as f:
            f.write(_chart(template, r["symbol"], r.get("period", "H1"), name, f"Experts\\MyEAs\\{name}.ex5",
                           r.get("inputs")))
    return sd


def _ai_ea_ex5(live_data: str) -> str:
    """The deployed AI bridge EA (.ex5): from this terminal, else from any terminal that has it."""
    p = os.path.join(live_data, "MQL5", "Experts", "AI_Execution_Bridge_EA.ex5")
    if os.path.isfile(p):
        return p
    from execution.ea_deployer import terminal_data_dirs
    for t in terminal_data_dirs():
        q = os.path.join(t["experts"], "AI_Execution_Bridge_EA.ex5")
        if os.path.isfile(q):
            return q
    raise FileNotFoundError("AI_Execution_Bridge_EA.ex5 not found in any terminal")


def ai_ea_live(bridge_dir: str, max_age: int = 300) -> bool:
    """A live terminal already runs the AI bridge EA on this bridge folder (fresh heartbeat)."""
    hb = _read(os.path.join(bridge_dir, "ea_heartbeat.json"))
    try:
        return time.time() - int(hb.get("ea_epoch", 0)) < max_age
    except (TypeError, ValueError):
        return False


def ensure_running(profile: str, profile_dir: str, restart: bool = False) -> str:
    """Signal terminal of this account running when it has routes (stopped when it has none)."""
    routes = _read(os.path.join(profile_dir, ROUTES))
    exe = os.path.join(signal_dir(profile), "terminal64.exe")
    if not routes.get("eas"):
        if os.path.isfile(exe) and _running_path(exe):
            stop_signal_terminal(profile)
        return "NO_ROUTES"
    if restart and _running_path(exe):
        stop_signal_terminal(profile)
        time.sleep(3)
    if _running_path(exe):
        return "RUNNING"
    subprocess.Popen([exe, "/portable"], cwd=os.path.dirname(exe))
    return "STARTED"


# ---------------------------------------------------------------- promotion

def promote(run: Dict[str, Any], progress=lambda s: None) -> Dict[str, Any]:
    """Route every SHADOW_PASS strategy of this backtest run on its account."""
    from core import profiles
    from execution.ea_shadow_tester import magic_map
    out: Dict[str, Any] = {}
    ea, ea_file = run["ea"], run["file"]
    for prof, acc in run.get("accounts", {}).items():
        passed = {int(st["magic"]): name for name, st in acc.get("strategies", {}).items()
                  if st.get("shadow") == "SHADOW_PASS" and st.get("magic")}
        pdir = profiles.profile_dir(prof)
        rpath = os.path.join(pdir, ROUTES)
        routes = _read(rpath)
        routes.setdefault("eas", {})
        if not passed:
            if ea in routes["eas"]:
                routes["eas"].pop(ea)
                _write(rpath, routes)
                ensure_running(prof, pdir, restart=True)
            out[prof] = "no strategy passed: nothing routed"
            continue
        if not ea_file.lower().endswith(".mq5") or not magic_map(ea_file):
            out[prof] = "passed, but routing needs the .mq5 source with magic inputs"
            continue
        try:
            info = profiles.profile_info(prof)
            from execution.ea_discovery import terminal_data_dir
            live = terminal_data_dir(info["terminal_path"])
            allowed = {m: routed_magic(ea, m) for m in passed}
            ex5 = build_routed(ea_file, ea, live, os.path.join(os.path.dirname(info["terminal_path"]), "MetaEditor64.exe"),
                               info["bridge_folder"], allowed)
            best = max(acc.get("by_symbol", {"EURUSD": {"trades": 0}}).items(), key=lambda kv: kv[1].get("trades", 0))[0]
            from execution.ea_discovery import read_text
            routes["eas"][ea] = {"file": ea_file, "ex5": ex5, "symbol": best, "period": run.get("period", "H1"),
                                 "inputs": exit_input_overrides(read_text(ea_file)),
                                 "strategies": {str(m): {"name": passed[m], "routed_magic": allowed[m],
                                                         "risk_pct": float(routes.get("risk_pct", 0.5))} for m in passed},
                                 "utc": datetime.now(timezone.utc).isoformat()}
            if "executor" not in routes:     # decided once: no AI bridge EA on this account -> run it here
                from core.profiles import common_files_dir
                routes["executor"] = not ai_ea_live(os.path.join(common_files_dir(), info["bridge_folder"]))
            routes["bridge_folder"] = info["bridge_folder"]
            routes["executor_symbol"] = best
            _write(rpath, routes)
            prepare_signal_terminal(prof, info["terminal_path"], routes)
            st = ensure_running(prof, pdir, restart=True)
            out[prof] = f"routed {len(passed)} strategies ({', '.join(passed.values())}) -> AI bridge; signal terminal {st}"
        except Exception as exc:  # noqa: BLE001
            logger.exception("routing on %s failed", prof)
            out[prof] = f"routing failed: {type(exc).__name__}: {exc}"
        progress(f"{prof}: {out[prof]}")
    return out


# ---------------------------------------------------------------- engine side

def collect_requests(bridge_dir: str, profile_dir: str = ".", now: Optional[float] = None) -> List[Dict[str, Any]]:
    """Request files from routed EAs -> publish kwargs for this account (stale / unknown ones dropped)."""
    from execution.lab_live import lot_size
    d = os.path.join(bridge_dir, REQ_DIR)
    files = sorted(glob.glob(os.path.join(d, "*.json")))
    if not files:
        return []
    now = now or time.time()
    routes = _read(os.path.join(profile_dir, ROUTES)).get("eas", {})
    p2 = _read(os.path.join(profile_dir, "reports", "phase2_broker_audit.json"))
    specs = p2.get("eligible_forex_symbols", [])
    bal = float(p2.get("readiness", {}).get("account", {}).get("balance", 0.0))
    out = []
    for fp in files:
        try:
            with open(fp, "r", encoding="utf-8-sig", errors="replace") as f:
                req = json.load(f)
        except (OSError, ValueError):
            req = None
        try:
            os.remove(fp)
        except OSError:
            pass
        if not req:
            continue
        strat = routes.get(req.get("ea", ""), {}).get("strategies", {}).get(str(req.get("magic")))
        why = None
        if strat is None or int(strat["routed_magic"]) != int(req.get("routed_magic", -1)):
            why = "strategy not routed"
        elif now - float(req.get("epoch", 0)) > MAX_AGE_SEC:
            why = "stale"
        elif not req.get("sl"):
            why = "no stop loss"
        spec = next((s for s in specs if s["broker_symbol"].upper() == str(req.get("symbol", "")).upper()), None)
        if why is None and spec is None:
            why = "symbol not tradable on this account"
        if why is None:
            lots = lot_size(bal, float(strat.get("risk_pct", 0.5)), abs(float(req["price"]) - float(req["sl"])), spec)
            if lots <= 0:
                why = "lot below minimum"
        _log(profile_dir, {**req, "decision": "QUEUED" if why is None else "DROPPED", "why": why})
        if why is not None:
            continue
        out.append({"symbol": spec["broker_symbol"], "direction": req["direction"],
                    "strategy_id": f"EA:{req['ea']}:{strat['name']}"[:60], "magic_number": int(strat["routed_magic"]),
                    "entry_price": float(req["price"]), "stop_loss": float(req["sl"]),
                    "take_profit": float(req.get("tp") or 0.0) or _default_tp(req), "lots": lots,
                    "risk_percent": float(strat.get("risk_pct", 0.5)), "max_spread_pips": 3.5,
                    "model_version": "ea-route", "portfolio_risk_authorized": True,
                    "decision_reason": f"ROUTED {req['ea']} {strat['name']} (backtest EDGE)"})
    return out


def _default_tp(req: Dict[str, Any]) -> float:
    """2R target when the EA sends no take profit (the bridge requires one)."""
    p, sl = float(req["price"]), float(req["sl"])
    return p + 2 * (p - sl)


def _log(profile_dir: str, rec: Dict[str, Any]) -> None:
    p = os.path.join(profile_dir, "logs", "ea_routes.jsonl")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps({"utc": datetime.now(timezone.utc).isoformat(), **rec}, default=str) + "\n")
