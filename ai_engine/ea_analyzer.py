"""Analyse every EA on every monitored terminal, and turn the evidence into AI filters.

Per EA (login, magic): trades, win rate, net money, expectancy per trade with a 90% bootstrap CI,
profit factor, max drawdown, average hold, last-30-day vs all-time, and a breakdown by symbol and
FX session. Money is converted to % of the account's current balance so EAs on different account
sizes are comparable (an approximation: historical balances are not available from MT5).

Cross-EA insight: (symbol, session) cells that lose for **every** EA with enough trades, with the
pooled 90% CI entirely below zero. These become an optional AI signal filter
(``config/ea_lab.yaml: apply_insight_filter``, default false).
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from backtester.advanced_validation import block_bootstrap_ci, max_drawdown_r, profit_factor

REPORT_PATH = os.path.join("reports", "ea_analysis.json")
MIN_TRADES_EA = 30
MIN_TRADES_CELL = 20


def session_of(hour_utc: np.ndarray) -> np.ndarray:
    """ASIA 00-07, LONDON 07-12, NEW_YORK 12-17, LATE 17-24 (UTC)."""
    h = np.asarray(hour_utc)
    return np.select([h < 7, h < 12, h < 17], ["ASIA", "LONDON", "NEW_YORK"], "LATE")


def _utc_hour(open_time_server: pd.Series, server: pd.Series) -> np.ndarray:
    """Deal times are broker server time; convert with the known rule, else the FTMO default."""
    from data_center.time_utils import ServerTimeRule, rule_for_server
    out = np.empty(len(open_time_server), dtype=np.int64)
    ts = open_time_server.to_numpy(np.int64)
    srv = server.astype(str).to_numpy()
    for s in np.unique(srv):
        m = srv == s
        try:
            rule = rule_for_server(s)
        except KeyError:
            rule = ServerTimeRule("FIXED", fixed_offset_hours=0) if "exness" in s.lower() else ServerTimeRule("NY_CLOSE", 2, 3)
        out[m] = rule.server_to_utc(ts[m])
    return (out % 86400) // 3600


def _stats(ret_pct: np.ndarray, hold_h: np.ndarray, seed: int = 0) -> Dict[str, Any]:
    n = len(ret_pct)
    if n == 0:
        return {"trades": 0}
    if n >= 10:
        m, lo, hi = block_bootstrap_ci(ret_pct, np.mean, alpha=0.1, seed=seed)
    else:
        m, lo, hi = float(np.mean(ret_pct)), float("nan"), float("nan")
    return {"trades": int(n), "win_rate": float((ret_pct > 0).mean()), "net_pct": float(ret_pct.sum()),
            "expectancy_pct": float(m), "ci90_pct": [float(lo), float(hi)],
            "profit_factor": float(profit_factor(ret_pct)), "max_dd_pct": float(max_drawdown_r(ret_pct)),
            "avg_hold_h": float(np.mean(hold_h)),
            "verdict": ("EDGE" if n >= MIN_TRADES_EA and lo > 0 else
                        "LOSING" if n >= MIN_TRADES_EA and hi < 0 else
                        "NOT_ENOUGH_TRADES" if n < MIN_TRADES_EA else "NO_CLEAR_EDGE")}


def prepare(positions: pd.DataFrame, accounts: pd.DataFrame) -> pd.DataFrame:
    if positions.empty:
        return positions
    p = positions.merge(accounts[["login", "balance"]], on="login", how="left")
    p["ret_pct"] = p["net"] / p["balance"].replace(0, np.nan) * 100.0
    p["hold_h"] = (p["close_time"] - p["open_time"]) / 3600.0
    p["session"] = session_of(_utc_hour(p["open_time"], p["server"]))
    return p.dropna(subset=["ret_pct"]).sort_values("close_time").reset_index(drop=True)


def analyze(positions: pd.DataFrame, accounts: pd.DataFrame, now_epoch: Optional[float] = None) -> Dict[str, Any]:
    now_epoch = now_epoch or datetime.now(timezone.utc).timestamp()
    p = prepare(positions, accounts)
    out: Dict[str, Any] = {"generated_utc": datetime.now(timezone.utc).isoformat(), "eas": [], "cells": [],
                           "insights": [], "avoid_cells": []}
    if p.empty:
        return out
    for (login, magic), g in p.groupby(["login", "magic"]):
        r, h = g["ret_pct"].to_numpy(), g["hold_h"].to_numpy()
        recent = g[g["close_time"] >= now_epoch - 30 * 86400]
        row = {"login": int(login), "server": str(g["server"].iloc[0]), "magic": int(magic),
               "ea_name": str(g["ea_name"].iloc[0]), "all": _stats(r, h),
               "last_30d": _stats(recent["ret_pct"].to_numpy(), recent["hold_h"].to_numpy()),
               "by_symbol": {s: _stats(x["ret_pct"].to_numpy(), x["hold_h"].to_numpy())
                             for s, x in g.groupby("symbol")},
               "by_session": {s: _stats(x["ret_pct"].to_numpy(), x["hold_h"].to_numpy())
                              for s, x in g.groupby("session")}}
        out["eas"].append(row)
    out["eas"].sort(key=lambda e: e["all"].get("expectancy_pct", -1e9), reverse=True)

    # Cross-EA (symbol, session) cells
    for (sym, ses), g in p.groupby(["symbol", "session"]):
        per_ea = g.groupby(["login", "magic"])["ret_pct"].agg(["size", "mean"])
        st = _stats(g["ret_pct"].to_numpy(), g["hold_h"].to_numpy())
        cell = {"symbol": str(sym), "session": str(ses), "eas": int(len(per_ea)),
                "eas_losing": int((per_ea["mean"] < 0).sum()), **st}
        out["cells"].append(cell)
        enough = per_ea[per_ea["size"] >= 5]
        if (st["trades"] >= MIN_TRADES_CELL and st["ci90_pct"][1] < 0 and len(enough) >= 1
                and (enough["mean"] < 0).all()):
            out["avoid_cells"].append({"symbol": str(sym), "session": str(ses), "trades": st["trades"],
                                       "expectancy_pct": st["expectancy_pct"], "ci90_pct": st["ci90_pct"],
                                       "eas": int(len(per_ea))})
    out["insights"] = _insights(out)
    return out


def _insights(a: Dict[str, Any]) -> List[str]:
    msgs = []
    for e in a["eas"]:
        s = e["all"]
        if s["trades"] == 0:
            continue
        msgs.append(f"{e['ea_name']} ({e['login']}): {s['trades']} trades, expectancy {s['expectancy_pct']:+.3f}% "
                    f"per trade, PF {s['profit_factor']:.2f} -> {s['verdict']}")
        best = [(k, v) for k, v in e["by_symbol"].items() if v.get("trades", 0) >= MIN_TRADES_CELL]
        if best:
            k, v = max(best, key=lambda kv: kv[1]["expectancy_pct"])
            w, wv = min(best, key=lambda kv: kv[1]["expectancy_pct"])
            msgs.append(f"   best symbol {k} ({v['expectancy_pct']:+.3f}%), worst {w} ({wv['expectancy_pct']:+.3f}%)")
    for c in a["avoid_cells"]:
        msgs.append(f"AVOID {c['symbol']} in {c['session']}: every EA loses there "
                    f"({c['trades']} trades, {c['expectancy_pct']:+.3f}% per trade, CI {c['ci90_pct'][0]:+.3f}..{c['ci90_pct'][1]:+.3f})")
    return msgs


def run(store=None, path: str = REPORT_PATH) -> Dict[str, Any]:
    from execution.terminal_monitor import EAPerformanceStore
    store = store or EAPerformanceStore()
    pos, acc = store.positions(), store.accounts()
    try:                       # backtests of uploaded EAs (login < 0) are evidence too
        from execution.ea_shadow_tester import backtest_positions
        bpos, bacc = backtest_positions()
        if not bpos.empty:
            pos = pd.concat([pos, bpos[[c for c in bpos.columns if c in pos.columns or pos.empty]]], ignore_index=True)
            acc = pd.concat([acc, bacc], ignore_index=True)
    except Exception:  # noqa: BLE001 - live analysis must not depend on backtests
        pass
    res = analyze(pos, acc)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2, default=float)
    os.replace(path + ".tmp", path)
    return res


def load_avoid_cells(path: str = REPORT_PATH) -> List[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f).get("avoid_cells", [])
    except (OSError, ValueError):
        return []


def signal_in_avoid_cell(symbol: str, hour_utc: int, avoid: List[Dict[str, Any]]) -> bool:
    ses = str(session_of(np.array([hour_utc]))[0])
    return any(c["symbol"] == symbol and c["session"] == ses for c in avoid)
