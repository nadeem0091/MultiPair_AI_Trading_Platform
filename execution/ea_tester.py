"""Your own EAs: install into MT5 terminals, compile, backtest with the MT5 Strategy Tester, read the report.

* ``install_ea(path, targets)`` copies your ``.mq5`` / ``.ex5`` to ``MQL5\\Experts\\MyEAs`` of each chosen
  terminal and compiles ``.mq5`` with that terminal's MetaEditor.
* ``backtest(...)`` writes a tester ``.ini`` and starts an **idle** (not running) terminal with
  ``/config``; the terminal runs the test, saves the HTML report and shuts down. A running terminal
  cannot be used, because MT5 allows one instance per installation. The idle terminal must have been
  logged in to an account once, so it can download history.
* ``parse_report`` reads net profit, profit factor, trades, drawdown, etc. from the report.

Registry of your EAs and their test results: ``config/my_eas.json`` (main folder).
Once an EA trades live on any terminal, the EA monitor sees it by magic number and the EA filter
(GUARD / COPY) can manage its trades.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from execution.ea_deployer import compile_ea, terminal_data_dirs

SUBDIR = "MyEAs"
REGISTRY = "my_eas.json"


def _registry_path() -> str:
    from core.profiles import root_dir
    return os.path.join(root_dir(), "config", REGISTRY)


def load_registry() -> Dict[str, Any]:
    try:
        with open(_registry_path(), "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"eas": {}}


def save_registry(r: Dict[str, Any]) -> None:
    p = _registry_path()
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(r, f, indent=2)
    os.replace(p + ".tmp", p)


def idle_terminals(running: Optional[List[str]] = None) -> List[Dict[str, str]]:
    from execution.terminal_monitor import running_terminals
    run = {os.path.normcase(p) for p in (running if running is not None else running_terminals())}
    return [t for t in terminal_data_dirs()
            if os.path.normcase(os.path.join(t["install_dir"], "terminal64.exe")) not in run
            and os.path.isfile(os.path.join(t["install_dir"], "terminal64.exe"))]


def install_ea(src: str, targets: List[Dict[str, str]]) -> Dict[str, Any]:
    name, ext = os.path.splitext(os.path.basename(src))
    if ext.lower() not in (".mq5", ".ex5"):
        raise ValueError("Give an .mq5 or .ex5 file")
    results = {}
    for t in targets:
        d = os.path.join(t["experts"], SUBDIR)
        os.makedirs(d, exist_ok=True)
        dst = os.path.join(d, name + ext.lower())
        shutil.copyfile(src, dst)
        if ext.lower() == ".mq5":
            # copy sibling include files (.mqh) the EA may need
            for f in os.listdir(os.path.dirname(os.path.abspath(src))):
                if f.lower().endswith(".mqh"):
                    shutil.copyfile(os.path.join(os.path.dirname(os.path.abspath(src)), f), os.path.join(d, f))
            res = compile_ea(t["metaeditor"], dst, os.path.join(d, name + ".compile.log"))
            results[t["install_dir"]] = "COMPILED" if res["ok"] else f"COMPILE_FAILED ({res['errors']} errors)"
        else:
            results[t["install_dir"]] = "COPIED"
    reg = load_registry()
    reg["eas"].setdefault(name, {"source": os.path.abspath(src), "installed": {}, "tests": []})
    reg["eas"][name]["installed"].update(results)
    save_registry(reg)
    return {"name": name, "results": results}


def tester_ini(expert_rel: str, symbol: str, period: str, date_from: str, date_to: str, deposit: float,
               report_rel: str, leverage: int = 100, model: int = 1) -> str:
    """model: 0 every tick, 1 1-minute OHLC, 2 open prices only, 4 every tick based on real ticks."""
    return "\n".join([
        "[Tester]", f"Expert={expert_rel}", f"Symbol={symbol}", f"Period={period}", f"Model={model}",
        "ExecutionMode=0", "Optimization=0", f"FromDate={date_from}", f"ToDate={date_to}", "ForwardMode=0",
        f"Deposit={deposit:.0f}", "Currency=USD", f"Leverage={leverage}", f"Report={report_rel}",
        "ReplaceReport=1", "ShutdownTerminal=1", "Visual=0", ""])


_FIELDS = {
    "total_net_profit": "Total Net Profit", "gross_profit": "Gross Profit", "gross_loss": "Gross Loss",
    "profit_factor": "Profit Factor", "expected_payoff": "Expected Payoff", "recovery_factor": "Recovery Factor",
    "sharpe_ratio": "Sharpe Ratio", "total_trades": "Total Trades", "balance_dd_max": "Balance Drawdown Maximal",
    "equity_dd_max": "Equity Drawdown Maximal", "profit_trades": "Profit Trades (% of total)",
}


def parse_report(path: str) -> Dict[str, Any]:
    raw = open(path, "rb").read()
    text = raw.decode("utf-16", "ignore") if raw[:2] in (bytes([0xFF, 0xFE]), bytes([0xFE, 0xFF])) else raw.decode("utf-8", "ignore")
    out: Dict[str, Any] = {}
    for key, label in _FIELDS.items():
        m = re.search(re.escape(label) + r":?\s*</td>\s*<td[^>]*>\s*(?:<b>)?\s*([^<]+)", text, re.I)
        if m:
            out[key] = m.group(1).strip()
    for k in ("total_net_profit", "profit_factor", "expected_payoff", "sharpe_ratio", "gross_profit", "gross_loss"):
        if k in out:
            try:
                out[k + "_num"] = float(out[k].replace(" ", "").split("(")[0])
            except ValueError:
                pass
    if "total_trades" in out:
        try:
            out["total_trades_num"] = int(out["total_trades"].replace(" ", ""))
        except ValueError:
            pass
    return out


def backtest(name: str, terminal: Dict[str, str], symbol: str = "EURUSD", period: str = "H1",
             date_from: str = "2024.01.01", date_to: str = "2026.04.30", deposit: float = 10000.0,
             timeout_sec: int = 2400) -> Dict[str, Any]:
    """Run one Strategy Tester pass of ``MyEAs\\<name>`` on an idle terminal."""
    ex = os.path.join(terminal["experts"], SUBDIR)
    ex5 = os.path.join(ex, name + ".ex5")
    if not os.path.isfile(ex5):
        raise FileNotFoundError(f"{ex5} not found: install the EA on this terminal first")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    report_rel = os.path.join("MyEAs_reports", f"{name}_{symbol}_{period}_{stamp}")
    os.makedirs(os.path.join(terminal["data_dir"], "MyEAs_reports"), exist_ok=True)
    ini = os.path.join(terminal["data_dir"], "MyEAs_reports", f"tester_{stamp}.ini")
    with open(ini, "w", encoding="utf-16") as f:
        f.write(tester_ini(f"{SUBDIR}\\{name}.ex5", symbol, period, date_from, date_to, deposit, report_rel))
    exe = os.path.join(terminal["install_dir"], "terminal64.exe")
    t0 = time.time()
    proc = subprocess.Popen([exe, f"/config:{ini}"])
    try:
        proc.wait(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        proc.kill()
        return {"status": "TIMEOUT", "seconds": timeout_sec}
    report = None
    for ext in (".htm", ".html", ".xml"):
        p = os.path.join(terminal["data_dir"], report_rel + ext)
        if os.path.isfile(p):
            report = p
            break
    res: Dict[str, Any] = {"status": "OK" if report else "NO_REPORT", "terminal": terminal["install_dir"],
                           "symbol": symbol, "period": period, "from": date_from, "to": date_to, "deposit": deposit,
                           "seconds": round(time.time() - t0, 1), "report": report, "utc": stamp}
    if report:
        res["metrics"] = parse_report(report)
    reg = load_registry()
    reg["eas"].setdefault(name, {"installed": {}, "tests": []})["tests"].append(res)
    save_registry(reg)
    return res
