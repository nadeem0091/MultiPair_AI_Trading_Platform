"""Backtest an uploaded EA on every account's own broker data, then learn from its trades (shadow validation).

The EA does not have to be attached in any MT5. For each account profile (FTMO, Exness, ...):

1. **Tester clone**: a portable copy of that account's terminal in ``<root>/tester_terminals/<profile>``.
   The live terminal keeps running (MT5 allows one instance per installation, so the clone is a
   separate installation). The clone gets the live terminal's symbol specs, the unlocked M1 history
   files (``bases/<server>/history/<SYMBOL>/<year>.hcc``) of the tested symbols and years, and the
   saved login, so it downloads the rest of that broker's history itself. It has no charts and
   AutoTrading off (``[Experts] Enabled=0``): it never trades, it only runs the Strategy Tester.
2. **Compile + test**: the EA (.mq5 compiled with the clone's MetaEditor, or .ex5) runs in the
   Strategy Tester (1-minute OHLC model) for each symbol. The terminal writes an HTML report and exits.
3. **Trades**: the report's deal list is folded into closed trades (in-deal + out-deal, FIFO per
   symbol and direction). The in-deal comment is the strategy name.
4. **Shadow validation + learning**: trades go to ``database/ea_backtest.sqlite`` as account
   ``-<login>`` (negative = backtest). The EA analysis and the AI EA optimizer read them with the
   live trades, so the cross-EA rules learn from them. Per strategy: the same statistics and verdict
   as live EAs (EDGE / LOSING / NO_CLEAR_EDGE / NOT_ENOUGH_TRADES) in ``reports/ea_backtests.json``.
   The EA guard uses a strategy's backtest verdict for its magic number on that account until there
   are enough live trades.
5. **Routing**: strategies with ``SHADOW_PASS`` go into the AI execution bridge on that account
   (``ea_router.promote``).
"""
from __future__ import annotations

import glob
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

logger = logging.getLogger("AI_Trading_Platform.EAShadowTester")

CLONES = "tester_terminals"
BT_DB = os.path.join("database", "ea_backtest.sqlite")
BT_REPORT = os.path.join("reports", "ea_backtests.json")
SUBDIR = "MyEAs"
PLATFORM_DIR = "_platform"      # compile copies + routed builds (not watched)
DEFAULT_SYMBOLS = ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD")
_SKIP_INSTALL = {"bases", "logs", "tester", "mql5", "config", "profiles", "temp", "liveupdate"}


def _root() -> str:
    from core.profiles import root_dir
    return root_dir()


# ---------------------------------------------------------------- clone

def live_server(data_dir: str) -> str:
    """Trade server of the live terminal: [Common] Server= in config/common.ini, else the largest base."""
    from execution.ea_discovery import read_text
    try:
        m = re.search(r"^Server=(\S+)", read_text(os.path.join(data_dir, "config", "common.ini")), re.M)
        if m and os.path.isdir(os.path.join(data_dir, "bases", m.group(1).strip())):
            return m.group(1).strip()
    except OSError:
        pass
    bases = [d for d in glob.glob(os.path.join(data_dir, "bases", "*", "history")) if "Default" not in d and "Custom" not in d]
    return os.path.basename(os.path.dirname(max(bases, key=lambda d: len(os.listdir(d))))) if bases else ""


def broker_symbol(data_dir: str, server: str, pair: str) -> Optional[str]:
    hist = os.path.join(data_dir, "bases", server, "history")
    names = os.listdir(hist) if os.path.isdir(hist) else []
    for n in names:
        if n.upper() == pair.upper():
            return n
    for n in sorted(names, key=len):
        if n.upper().startswith(pair.upper()):
            return n
    return None


def ensure_clone(profile: str, terminal_path: str, symbols: List[str], years: List[int],
                 root: Optional[str] = None, appdata: Optional[str] = None) -> Dict[str, str]:
    """Create / refresh the portable tester copy of this profile's terminal. Returns its paths."""
    from execution.ea_discovery import terminal_data_dir
    live = terminal_data_dir(terminal_path, appdata)
    if not live:
        raise RuntimeError(f"No data folder found for {terminal_path}")
    server = live_server(live)
    if not server:
        raise RuntimeError(f"{terminal_path}: no broker history found (log in to the account once)")
    install = os.path.dirname(os.path.abspath(terminal_path))
    clone = os.path.join(root or _root(), CLONES, profile)
    if not os.path.isfile(os.path.join(clone, "terminal64.exe")):
        os.makedirs(clone, exist_ok=True)
        for n in os.listdir(install):
            if n.lower() in _SKIP_INSTALL:
                continue
            s, d = os.path.join(install, n), os.path.join(clone, n)
            (shutil.copytree(s, d, dirs_exist_ok=True) if os.path.isdir(s) else shutil.copy2(s, d))
    # server list + saved login (the clone downloads the broker's history); no charts, AutoTrading off
    cfg = os.path.join(clone, "config")
    os.makedirs(cfg, exist_ok=True)
    for n in ("servers.dat", "accounts.dat"):
        if os.path.isfile(os.path.join(live, "config", n)):
            shutil.copy2(os.path.join(live, "config", n), os.path.join(cfg, n))
    from execution.ea_discovery import read_text
    try:
        m = re.search(r"^Login=(\d+)\s*$", read_text(os.path.join(live, "config", "common.ini")), re.M)
    except OSError:
        m = None
    login_line = f"Login={m.group(1)}\n" if m else ""
    with open(os.path.join(cfg, "common.ini"), "w", encoding="utf-16") as f:
        f.write(f"[Common]\n{login_line}Server={server}\nNewsEnable=0\n"
                "[Experts]\nEnabled=0\nAllowLiveTrading=0\nAllowDllImport=0\nAccount=0\nProfile=0\n"
                "[Charts]\nProfileLast=Tester\n")
    os.makedirs(os.path.join(clone, "MQL5", "Profiles", "Charts", "Tester"), exist_ok=True)
    src_base, dst_base = os.path.join(live, "bases", server), os.path.join(clone, "bases", server)
    if os.path.isdir(os.path.join(src_base, "symbols")):
        shutil.copytree(os.path.join(src_base, "symbols"), os.path.join(dst_base, "symbols"), dirs_exist_ok=True)
    for sym in symbols:
        for y in years:
            s = os.path.join(src_base, "history", sym, f"{y}.hcc")
            d = os.path.join(dst_base, "history", sym, f"{y}.hcc")
            if os.path.isfile(s) and (not os.path.isfile(d) or os.path.getmtime(s) > os.path.getmtime(d)):
                os.makedirs(os.path.dirname(d), exist_ok=True)
                try:
                    shutil.copy2(s, d)
                except OSError:                # the live terminal locks the current year: downloaded instead
                    pass
    return {"clone": clone, "server": server, "live_data": live, "login": m.group(1) if m else "",
            "experts": os.path.join(clone, "MQL5", "Experts"), "live_metaeditor": os.path.join(install, "MetaEditor64.exe")}


def install_into_clone(ea_file: str, clone: Dict[str, str]) -> Tuple[str, str]:
    """Copy (and compile) the EA into the clone. Returns (ex5 path, status)."""
    name, ext = os.path.splitext(os.path.basename(ea_file))
    d = os.path.join(clone["experts"], SUBDIR)
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, name + ext.lower())
    shutil.copyfile(ea_file, dst)
    ex5 = os.path.join(d, name + ".ex5")
    if ext.lower() == ".ex5":
        return ex5, "COPIED"
    # Compiled with the live terminal's MetaEditor (same build, has the standard library) in its
    # MQL5\Experts\MyEAs folder - only a file there, never attached to a chart - then copied over.
    from execution.ea_deployer import compile_ea
    live_dir = os.path.join(clone["live_data"], "MQL5", "Experts", SUBDIR, PLATFORM_DIR)
    os.makedirs(live_dir, exist_ok=True)
    srcdir = os.path.dirname(os.path.abspath(ea_file))
    for f in os.listdir(srcdir):
        if f.lower().endswith(".mqh"):
            if os.path.normcase(os.path.join(srcdir, f)) != os.path.normcase(os.path.join(live_dir, f)):
                shutil.copyfile(os.path.join(srcdir, f), os.path.join(live_dir, f))
    live_src = os.path.join(live_dir, name + ".mq5")
    if os.path.normcase(os.path.abspath(ea_file)) != os.path.normcase(live_src):
        shutil.copyfile(ea_file, live_src)
    res = compile_ea(clone["live_metaeditor"], live_src, os.path.join(live_dir, name + ".compile.log"))
    live_ex5 = os.path.join(live_dir, name + ".ex5")
    if not res["ok"] or not os.path.isfile(live_ex5):
        raise RuntimeError(f"Compile failed ({res.get('errors')} errors): {res.get('log_tail', '')[-300:]}")
    shutil.copyfile(live_ex5, ex5)
    return ex5, "COMPILED"


# ---------------------------------------------------------------- run tester

def run_tester(clone: Dict[str, str], ea_name: str, symbol: str, period: str, date_from: str, date_to: str,
               deposit: float, timeout_sec: int = 3600) -> Dict[str, Any]:
    from execution.ea_tester import tester_ini
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    rel = os.path.join("MyEAs_reports", f"{ea_name}_{symbol}_{period}_{stamp}".replace(" ", "_"))
    os.makedirs(os.path.join(clone["clone"], "MyEAs_reports"), exist_ok=True)
    ini = os.path.join(clone["clone"], "MyEAs_reports", f"tester_{stamp}.ini")
    with open(ini, "w", encoding="utf-16") as f:
        common = f"[Common]\nLogin={clone['login']}\nServer={clone['server']}\n" if clone.get("login") else ""
        f.write(common + tester_ini(f"{SUBDIR}\\{ea_name}.ex5", symbol, period, date_from, date_to, deposit, rel))
    t0 = time.time()
    proc = subprocess.Popen([os.path.join(clone["clone"], "terminal64.exe"), "/portable", f"/config:{ini}"],
                            cwd=clone["clone"])
    try:
        proc.wait(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        proc.kill()
        return {"status": "TIMEOUT", "symbol": symbol, "seconds": timeout_sec}
    report = next((clone["clone"] + os.sep + rel + e for e in (".htm", ".html")
                   if os.path.isfile(clone["clone"] + os.sep + rel + e)), None)
    return {"status": "OK" if report else "NO_REPORT", "symbol": symbol, "period": period,
            "seconds": round(time.time() - t0, 1), "report": report}


# ---------------------------------------------------------------- report -> trades

def _cells(row: str) -> List[str]:
    return [re.sub(r"<[^>]+>", "", c).replace("&nbsp;", " ").strip()
            for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S | re.I)]


def _num(s: str) -> float:
    try:
        return float(s.replace(" ", "").replace("\xa0", ""))
    except ValueError:
        return 0.0


def report_deals(html: str) -> List[Dict[str, Any]]:
    """Rows of the 'Deals' table: time, symbol, type, direction, volume, price, commission, swap, profit, comment."""
    i = html.find("Deals")
    if i < 0:
        return []
    out = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", html[i:], re.S | re.I):
        c = _cells(row)
        if len(c) < 13 or not re.match(r"\d{4}\.\d{2}\.\d{2}", c[0]):
            continue
        out.append({"time": c[0], "deal": c[1], "symbol": c[2], "type": c[3].lower(), "direction": c[4].lower(),
                    "volume": _num(c[5]), "price": _num(c[6]), "commission": _num(c[8]), "swap": _num(c[9]),
                    "profit": _num(c[10]), "comment": c[12] if len(c) > 12 else ""})
    return out


def _epoch(t: str) -> int:
    return int(datetime.strptime(t[:19], "%Y.%m.%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())


def strategy_of(comment: str) -> str:
    """'V01_Wyckoff_JAC_M15' -> 'V01_Wyckoff_JAC' (timeframe suffix dropped)."""
    c = (comment or "").strip()
    c = re.sub(r"[_ ]?(M1|M5|M15|M30|H1|H4|D1)$", "", c)
    return c or "EA"


def deals_to_trades(deals: List[Dict[str, Any]]) -> pd.DataFrame:
    """FIFO-pair 'in' deals with 'out' deals of the same symbol and opposite type."""
    open_: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    rows = []
    for d in deals:
        if d["type"] not in ("buy", "sell"):
            continue
        if d["direction"] == "in":
            open_.setdefault((d["symbol"], d["type"]), []).append({**d, "left": d["volume"], "cost": d["commission"]})
            continue
        side = "sell" if d["type"] == "buy" else "buy"          # an out-deal 'buy' closes a sell position
        q = open_.get((d["symbol"], side), [])
        vol, money = d["volume"], d["profit"] + d["swap"] + d["commission"]
        while vol > 1e-9 and q:
            p = q[0]
            take = min(vol, p["left"])
            frac = take / d["volume"] if d["volume"] else 1.0
            rows.append({"symbol": d["symbol"], "direction": side.upper(), "strategy": strategy_of(p["comment"]),
                         "open_time": _epoch(p["time"]), "close_time": _epoch(d["time"]), "volume": take,
                         "open_price": p["price"], "close_price": d["price"],
                         "net": money * frac + p["cost"] * take / p["volume"], "comment": p["comment"]})
            p["left"] -= take
            vol -= take
            if p["left"] <= 1e-9:
                q.pop(0)
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- store + learn

def _db(path: Optional[str] = None) -> sqlite3.Connection:
    path = path or os.path.join(_root(), BT_DB)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE IF NOT EXISTS bt_positions (
        login INTEGER, server TEXT, ea TEXT, strategy TEXT, magic INTEGER, symbol TEXT, direction TEXT,
        open_time INTEGER, close_time INTEGER, volume REAL, open_price REAL, close_price REAL, net REAL,
        comment TEXT, deposit REAL, run_id TEXT)""")
    return con


def store_trades(trades: pd.DataFrame, login: int, server: str, ea: str, deposit: float, run_id: str,
                 magic_of: Dict[str, int], path: Optional[str] = None) -> int:
    con = _db(path)
    with con:
        con.execute("DELETE FROM bt_positions WHERE login=? AND ea=? AND symbol IN (%s)" %
                    ",".join("?" * trades["symbol"].nunique()), [-abs(login), ea, *trades["symbol"].unique()]) \
            if not trades.empty else None
        for r in trades.itertuples(index=False):
            con.execute("INSERT INTO bt_positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (-abs(login), server, ea, r.strategy, int(magic_of.get(r.strategy, 0)), r.symbol, r.direction,
                         int(r.open_time), int(r.close_time), float(r.volume), float(r.open_price),
                         float(r.close_price), float(r.net), r.comment, float(deposit), run_id))
    con.close()
    return len(trades)


def backtest_positions(path: Optional[str] = None) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """(positions, accounts) of all backtest trades, in the EA monitor's format (login < 0)."""
    p = path or os.path.join(_root(), BT_DB)
    if not os.path.isfile(p):
        return pd.DataFrame(), pd.DataFrame()
    con = _db(p)
    pos = pd.read_sql_query("SELECT * FROM bt_positions", con)
    con.close()
    if pos.empty:
        return pos, pd.DataFrame()
    pos["ea_name"] = "BT " + pos["ea"] + " " + pos["strategy"]
    pos["magic"] = np.where(pos["magic"] > 0, pos["magic"], 0)
    acc = pos.groupby("login", as_index=False).agg(balance=("deposit", "max"), server=("server", "first"))
    return pos, acc


def magic_map(ea_file: str) -> Dict[str, int]:
    """Strategy name -> magic number from the EA source (order comment + magic input default)."""
    if not ea_file.lower().endswith(".mq5") or not os.path.isfile(ea_file):
        return {}
    from execution.ea_discovery import read_text
    src = read_text(ea_file)
    defaults = {k: int(v) for k, v in re.findall(r"input\s+\w+\s+(\w*[Mm]agic\w*)\s*=\s*(\d+)", src)}
    out: Dict[str, int] = {}
    for var, label in re.findall(r"(\w*[Mm]agic\w*)\s*,\s*\"([^\"]+)\"", src):   # BUY and SELL names
        if var in defaults:
            out.setdefault(strategy_of(label.rstrip("_ ")), defaults[var])
    return out


def summarize(trades: pd.DataFrame, deposit: float) -> Dict[str, Any]:
    from ai_engine.ea_analyzer import _stats
    if trades.empty:
        return {"all": {"trades": 0}, "strategies": {}, "by_symbol": {}}
    r = trades["net"].to_numpy() / deposit * 100
    h = (trades["close_time"] - trades["open_time"]).to_numpy() / 3600

    def st(mask):
        return _stats(r[mask], h[mask])
    return {"all": st(np.ones(len(r), bool)),
            "strategies": {s: st((trades["strategy"] == s).to_numpy()) for s in sorted(trades["strategy"].unique())},
            "by_symbol": {s: st((trades["symbol"] == s).to_numpy()) for s in sorted(trades["symbol"].unique())}}


def shadow_status(verdict: str) -> str:
    return {"EDGE": "SHADOW_PASS", "LOSING": "BLOCK"}.get(verdict, "WATCH")


# ---------------------------------------------------------------- the whole job

def validate_ea(ea_file: str, profiles_to_test: Optional[List[str]] = None, symbols: Optional[List[str]] = None,
                period: str = "H1", months: int = 12, deposit: Optional[float] = None,
                progress: Callable[[str], None] = lambda s: None) -> Dict[str, Any]:
    """Backtest ``ea_file`` on every account's broker data and learn from the trades."""
    from core import profiles
    from execution.engine import read_json
    name = os.path.splitext(os.path.basename(ea_file))[0]
    now = datetime.now(timezone.utc)
    from datetime import timedelta
    start = now - timedelta(days=int(months * 30.44))
    date_from, date_to = start.strftime("%Y.%m.%d"), now.strftime("%Y.%m.%d")
    years = list(range(start.year, now.year + 1))
    mm = magic_map(ea_file)
    run_id = f"{name}-{now:%Y%m%dT%H%M%S}"
    out: Dict[str, Any] = {"ea": name, "file": os.path.abspath(ea_file), "utc": now.isoformat(), "run_id": run_id,
                           "from": date_from, "to": date_to, "period": period, "accounts": {}}
    for info in profiles.list_profiles():
        prof = info["name"]
        if profiles_to_test and prof not in profiles_to_test:
            continue
        acc_out: Dict[str, Any] = {"terminal": info["terminal_path"], "runs": []}
        out["accounts"][prof] = acc_out
        try:
            tp = info["terminal_path"]
            if tp == "AUTO_DETECT" or not os.path.isfile(tp):
                raise RuntimeError("set this account's terminal path (Accounts) to test on its data")
            acct = read_json(os.path.join(info["dir"], "reports", "phase2_broker_audit.json")).get("readiness", {}).get("account", {})
            login = int(acct.get("login", 0) or 0)
            dep = float(deposit or acct.get("balance") or 10000.0)
            from execution.ea_discovery import terminal_data_dir
            live = terminal_data_dir(tp)
            server = live_server(live) if live else ""
            syms = [s for s in (broker_symbol(live, server, p) for p in (symbols or DEFAULT_SYMBOLS)) if s] if live else []
            if not syms:
                raise RuntimeError("none of the symbols has history on this account")
            progress(f"{prof}: preparing tester copy of {os.path.basename(os.path.dirname(tp))} ({', '.join(syms)})")
            clone = ensure_clone(prof, tp, syms, years)
            ex5, comp = install_into_clone(ea_file, clone)
            acc_out.update({"server": clone["server"], "login": login, "deposit": dep, "install": comp})
            all_trades = []
            for sym in syms:
                progress(f"{prof}: testing {name} on {sym} {period} {date_from}-{date_to}")
                res = run_tester(clone, name, sym, period, date_from, date_to, dep)
                if res.get("report"):
                    from execution.ea_tester import parse_report
                    from execution.ea_discovery import read_text
                    res["metrics"] = parse_report(res["report"])
                    t = deals_to_trades(report_deals(read_text(res["report"])))
                    res["trades"] = len(t)
                    if not t.empty:
                        all_trades.append(t)
                acc_out["runs"].append(res)
            trades = pd.concat(all_trades, ignore_index=True) if all_trades else pd.DataFrame()
            if not trades.empty and mm:          # one name per magic (BUY and SELL labels together)
                canon: Dict[int, str] = {}
                for lab, mg in mm.items():
                    canon.setdefault(mg, lab)
                trades["strategy"] = [canon.get(mm.get(x, -1), x) for x in trades["strategy"]]
            if not trades.empty:
                store_trades(trades, login or abs(hash(prof)) % 10**8, clone["server"], name, dep, run_id, mm)
            summ = summarize(trades, dep)
            for s, st in summ["strategies"].items():
                st["shadow"] = shadow_status(st.get("verdict", ""))
                st["magic"] = mm.get(s)
            acc_out.update(summ)
            acc_out["status"] = "OK"
        except Exception as exc:  # noqa: BLE001 - one account failing must not stop the others
            logger.exception("validation on %s failed", prof)
            acc_out.update({"status": "ERROR", "error": f"{type(exc).__name__}: {exc}"})
        progress(f"{prof}: {acc_out.get('status')} "
                 f"{acc_out.get('all', {}).get('trades', 0)} trades, verdict {acc_out.get('all', {}).get('verdict', '-')}")
    try:                                       # validated strategies -> AI execution bridge
        from execution.ea_router import promote
        out["routing"] = promote(out, progress)
    except Exception as exc:  # noqa: BLE001
        out["routing"] = {"error": f"{type(exc).__name__}: {exc}"}
        progress(f"routing failed: {exc}")
    _save_report(out)
    try:                                       # learn: refresh the cross-EA analysis with the new evidence
        from ai_engine import ea_analyzer
        ea_analyzer.run()
        progress("EA analysis refreshed with the backtest trades")
    except Exception as exc:  # noqa: BLE001
        progress(f"EA analysis refresh failed: {exc}")
    return out


def _save_report(run: Dict[str, Any]) -> None:
    p = os.path.join(_root(), BT_REPORT)
    from execution.engine import _write_json, read_json
    rep = read_json(p)
    rep.setdefault("eas", {})[run["ea"]] = run
    rep["utc"] = run["utc"]
    _write_json(p, rep)


def backtest_verdicts() -> Dict[Tuple[int, int], str]:
    """(login, magic) -> verdict from the latest backtest of each EA (login = live account login)."""
    from execution.engine import read_json
    out = {}
    for run in read_json(os.path.join(_root(), BT_REPORT)).get("eas", {}).values():
        for acc in run.get("accounts", {}).values():
            for st in acc.get("strategies", {}).values():
                if st.get("magic") and acc.get("login"):
                    out[(int(acc["login"]), int(st["magic"]))] = st.get("verdict", "")
    return out


# ---------------------------------------------------------------- automatic (re)testing

UPLOAD_DIR = "my_eas"
WATCH_STATE = os.path.join("config", "ea_watch.json")


def _sha1(path: str) -> str:
    import hashlib
    with open(path, "rb") as f:
        return hashlib.sha1(f.read()).hexdigest()


def watched_files(root: Optional[str] = None) -> List[str]:
    """EAs to keep tested: uploads (``<root>/my_eas``), every terminal's ``MQL5\Experts\MyEAs`` and the
    EAs attached in each account's terminal. Source (.mq5) preferred; .ex5 only when no source."""
    from core import profiles
    from execution.ea_deployer import terminal_data_dirs
    from execution.ea_discovery import discover
    root = root or _root()
    cands: List[str] = []
    cands += glob.glob(os.path.join(root, UPLOAD_DIR, "*.mq5")) + glob.glob(os.path.join(root, UPLOAD_DIR, "*.ex5"))
    for info in profiles.list_profiles(root):         # attached in an account: its real source wins
        for ea in discover(info["terminal_path"]):
            if ea.get("source"):
                cands.append(ea["source"])
    for t in terminal_data_dirs():
        d = os.path.join(t["experts"], SUBDIR)
        cands += glob.glob(os.path.join(d, "*.mq5")) + glob.glob(os.path.join(d, "*.ex5"))
    out, names = [], set()
    for p in cands:
        n, ext = os.path.splitext(os.path.basename(p))
        if n.endswith("_AI") or n.startswith("AI_Execution_Bridge") or n.lower() == "ai_route":
            continue
        if ext.lower() == ".ex5" and os.path.isfile(p[:-4] + ".mq5"):
            continue
        if n.lower() in names:                 # same EA in several places: first (upload) wins
            continue
        names.add(n.lower())
        out.append(p)
    return out


def changed_files(root: Optional[str] = None) -> List[str]:
    root = root or _root()
    from execution.engine import read_json
    st = read_json(os.path.join(root, WATCH_STATE))
    return [p for p in watched_files(root) if st.get(p, {}).get("sha") != _sha1(p)]


def mark_tested(path: str, status: str, root: Optional[str] = None) -> None:
    from execution.engine import _write_json, read_json
    sp = os.path.join(root or _root(), WATCH_STATE)
    st = read_json(sp)
    st[path] = {"sha": _sha1(path), "utc": datetime.now(timezone.utc).isoformat(), "status": status}
    _write_json(sp, st)


def forget(path: str, root: Optional[str] = None) -> None:
    """Re-test this file on the next run."""
    from execution.engine import _write_json, read_json
    sp = os.path.join(root or _root(), WATCH_STATE)
    st = read_json(sp)
    st.pop(path, None)
    _write_json(sp, st)


def job_test_new_eas(max_eas: int = 1) -> str:
    """Engine job: backtest + route new or changed EAs (one per run: a full test takes a while)."""
    todo = changed_files()
    done = []
    for p in todo[:max_eas]:
        r = validate_ea(p)
        summary = "; ".join(f"{k}: {a.get('status')} {a.get('all', {}).get('verdict', a.get('error', ''))}"
                            for k, a in r.get("accounts", {}).items())
        mark_tested(p, summary)
        done.append(f"{os.path.basename(p)} -> {summary} | routing: {r.get('routing')}")
    left = len(todo) - len(done)
    return "My EAs: " + (" || ".join(done) if done else "nothing new") + (f" ({left} more queued)" if left > 0 else "")
