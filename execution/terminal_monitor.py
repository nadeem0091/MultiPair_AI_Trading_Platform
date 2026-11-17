"""Read-only monitor of every running MT5 terminal and every EA on it.

For each running ``terminal64.exe`` (other EAs, other prop firms, Exness, ...):
account info, open positions and closed deals of the last ``days``. Deals are folded into one
row per position (entry deal + all exit deals: profit + swap + commission + fee), keyed by
(login, position_id), and stored in ``database/ea_performance.sqlite``.

An "EA" is identified by (login, magic). Magic 0 = manual trades. Names can be given in
``config/ea_labels.yaml``::

    1515250040:          # account login
      903001: "MPAT Execution EA"
      0: "Manual"

The AI bridge EA (magic 960000-969999) is labelled automatically.
Only running terminals are attached: ``mt5.initialize`` would otherwise start a closed terminal.
Nothing here sends an order.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import subprocess
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pandas as pd

from core.mt5_session import terminal_session

logger = logging.getLogger("AI_Trading_Platform.TerminalMonitor")

DB_PATH = os.path.join("database", "ea_performance.sqlite")
LABELS_PATH = os.path.join("config", "ea_labels.yaml")
AI_MAGIC = (960000, 969999)
DEAL_ENTRY_IN, DEAL_ENTRY_OUT, DEAL_ENTRY_INOUT, DEAL_ENTRY_OUT_BY = 0, 1, 2, 3
DEAL_TYPE_BUY, DEAL_TYPE_SELL = 0, 1


def running_terminals() -> List[str]:
    """Paths of running terminal64.exe processes (Windows)."""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-Process terminal64 -ErrorAction SilentlyContinue | ForEach-Object { $_.Path }"],
            capture_output=True, text=True, timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    seen, paths = set(), []
    for line in out.splitlines():
        p = line.strip()
        if p and p.lower() not in seen:
            seen.add(p.lower())
            paths.append(p)
    return paths


def load_labels(path: str = LABELS_PATH) -> Dict[int, Dict[int, str]]:
    if not os.path.isfile(path):
        return {}
    try:
        import yaml
        with open(path, "r", encoding="utf-8-sig") as f:
            raw = yaml.safe_load(f) or {}
        return {int(k): {int(m): str(n) for m, n in (v or {}).items()} for k, v in raw.items()}
    except Exception as exc:  # noqa: BLE001 - labels are cosmetic
        logger.warning("ea_labels.yaml unreadable: %s", exc)
        return {}


AI_EA_NAME = "AI_Execution_Bridge"


def ai_logins(common_dir: Optional[str] = None) -> set:
    """Accounts that really run the AI bridge EA: logins in any AI_Trading_Bridge*/ea_heartbeat.json.

    Magic numbers alone are not enough: another EA may use 96xxxx magics on another account.
    """
    if common_dir is None:
        from core.profiles import common_files_dir
        common_dir = common_files_dir()
    out = set()
    for d in (os.listdir(common_dir) if os.path.isdir(common_dir) else []):
        if not d.startswith("AI_Trading_Bridge"):
            continue
        try:
            with open(os.path.join(common_dir, d, "ea_heartbeat.json"), "r", encoding="utf-8-sig") as f:
                out.add(int(json.load(f).get("login", 0)))
        except (OSError, ValueError, TypeError):
            continue
    out.discard(0)
    return out


def ea_name(login: int, magic: int, labels: Dict[int, Dict[int, str]], ai_accounts: Optional[set] = None) -> str:
    if magic in labels.get(login, {}):
        return labels[login][magic]
    if AI_MAGIC[0] <= magic <= AI_MAGIC[1] and (ai_accounts is None or login in ai_accounts):
        return AI_EA_NAME
    return "Manual" if magic == 0 else f"EA magic {magic}"


def positions_from_deals(deals: pd.DataFrame) -> pd.DataFrame:
    """One row per closed position: direction, symbol, magic, open/close time, volume, net money."""
    if deals.empty:
        return pd.DataFrame()
    d = deals[deals["type"].isin([DEAL_TYPE_BUY, DEAL_TYPE_SELL])].copy()
    if d.empty:
        return pd.DataFrame()
    d["net"] = d["profit"] + d["swap"] + d["commission"] + d.get("fee", 0.0)
    rows = []
    for pid, g in d.groupby("position_id", sort=False):
        ins = g[g["entry"].isin([DEAL_ENTRY_IN, DEAL_ENTRY_INOUT])]
        outs = g[g["entry"].isin([DEAL_ENTRY_OUT, DEAL_ENTRY_OUT_BY, DEAL_ENTRY_INOUT])]
        if ins.empty or outs.empty:
            continue                                   # still open, or opened before the window
        first = ins.sort_values("time").iloc[0]
        vol_in, vol_out = float(ins["volume"].sum()), float(outs["volume"].sum())
        if vol_out + 1e-9 < vol_in:
            continue                                   # partially closed, still open
        rows.append({
            "position_id": int(pid), "symbol": str(first["symbol"]), "magic": int(first["magic"]),
            "direction": "BUY" if int(first["type"]) == DEAL_TYPE_BUY else "SELL",
            "open_time": int(first["time"]), "close_time": int(outs["time"].max()),
            "volume": vol_in, "open_price": float(first["price"]),
            "close_price": float(outs.sort_values("time").iloc[-1]["price"]),
            "net": float(g["net"].sum()), "commission": float(g["commission"].sum()), "swap": float(g["swap"].sum()),
            "exit_reason": int(outs.sort_values("time").iloc[-1]["reason"]),
            "comment": str(first.get("comment", "")),
        })
    return pd.DataFrame(rows)


class EAPerformanceStore:
    def __init__(self, path: str = DB_PATH) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.path = path
        with self._con() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS positions (
                login INTEGER, position_id INTEGER, server TEXT, terminal TEXT, symbol TEXT, magic INTEGER,
                ea_name TEXT, direction TEXT, open_time INTEGER, close_time INTEGER, volume REAL,
                open_price REAL, close_price REAL, net REAL, commission REAL, swap REAL, exit_reason INTEGER,
                comment TEXT, currency TEXT, PRIMARY KEY (login, position_id))""")
            c.execute("""CREATE TABLE IF NOT EXISTS accounts (
                login INTEGER PRIMARY KEY, server TEXT, company TEXT, terminal TEXT, currency TEXT,
                balance REAL, equity REAL, is_demo INTEGER, open_positions INTEGER, open_json TEXT,
                updated_utc TEXT)""")

    def _con(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=30)
        c.execute("PRAGMA journal_mode=WAL")
        return c

    def upsert_positions(self, rows: pd.DataFrame) -> int:
        if rows.empty:
            return 0
        cols = ["login", "position_id", "server", "terminal", "symbol", "magic", "ea_name", "direction", "open_time",
                "close_time", "volume", "open_price", "close_price", "net", "commission", "swap", "exit_reason",
                "comment", "currency"]
        with self._con() as c:
            c.executemany(f"INSERT OR REPLACE INTO positions ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                          rows[cols].itertuples(index=False, name=None))
        return len(rows)

    def upsert_account(self, acc: Dict[str, Any]) -> None:
        with self._con() as c:
            c.execute("INSERT OR REPLACE INTO accounts VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (acc["login"], acc["server"], acc["company"], acc["terminal"], acc["currency"], acc["balance"],
                       acc["equity"], int(acc["is_demo"]), acc["open_positions"], json.dumps(acc["open"]),
                       datetime.now(timezone.utc).isoformat()))

    def positions(self, since_epoch: Optional[int] = None) -> pd.DataFrame:
        q, args = "SELECT * FROM positions", []
        if since_epoch is not None:
            q, args = q + " WHERE close_time >= ?", [int(since_epoch)]
        with self._con() as c:
            return pd.read_sql_query(q, c, params=args)

    def accounts(self) -> pd.DataFrame:
        with self._con() as c:
            return pd.read_sql_query("SELECT * FROM accounts", c)


def snapshot_terminal(path: str, days: int, labels: Dict[int, Dict[int, str]],
                      ai_accounts: Optional[set] = None) -> Dict[str, Any]:
    with terminal_session(path) as mt5:
        info = mt5.account_info()
        if info is None:
            raise RuntimeError(f"{path}: not logged in")
        login = int(info.login)
        try:                                   # strategy names of the EAs attached in this terminal
            from execution.ea_discovery import discover
            auto = {s["magic"]: s["label"] for ea in discover(path) for s in ea["strategies"]}
            labels = {**labels, login: {**auto, **labels.get(login, {})}}
        except Exception as exc:  # noqa: BLE001 - names are cosmetic
            logger.warning("EA discovery failed for %s: %s", path, exc)
        now = datetime.now(timezone.utc)
        # Deal times are broker server time; ask a day beyond now so the latest deals are included
        raw = mt5.history_deals_get(now - timedelta(days=days), now + timedelta(days=1))
        deals = pd.DataFrame([d._asdict() for d in raw]) if raw else pd.DataFrame()
        open_pos = [{"symbol": p.symbol, "magic": int(p.magic), "ea_name": ea_name(login, int(p.magic), labels, ai_accounts),
                     "direction": "BUY" if p.type == 0 else "SELL", "volume": float(p.volume),
                     "profit": float(p.profit), "sl": float(p.sl), "tp": float(p.tp)}
                    for p in (mt5.positions_get() or [])]
        acc = {"login": login, "server": str(info.server), "company": str(info.company), "terminal": path,
               "currency": str(info.currency), "balance": float(info.balance), "equity": float(info.equity),
               "is_demo": int(info.trade_mode) in (0, 1), "open_positions": len(open_pos), "open": open_pos}
    pos = positions_from_deals(deals)
    if not pos.empty:
        pos["login"], pos["server"], pos["terminal"], pos["currency"] = login, acc["server"], path, acc["currency"]
        pos["ea_name"] = [ea_name(login, m, labels, ai_accounts) for m in pos["magic"]]
    return {"account": acc, "positions": pos}


def scan_all(days: int = 90, store: Optional[EAPerformanceStore] = None,
             paths: Optional[List[str]] = None) -> Dict[str, Any]:
    """Snapshot every running terminal. Returns a per-terminal summary; errors are reported, not raised."""
    store = store or EAPerformanceStore()
    labels = load_labels()
    ai_accounts = ai_logins()
    out = {"scanned_utc": datetime.now(timezone.utc).isoformat(), "terminals": []}
    for path in (paths if paths is not None else running_terminals()):
        t0 = time.time()
        try:
            snap = snapshot_terminal(path, days, labels, ai_accounts)
            store.upsert_account(snap["account"])
            n = store.upsert_positions(snap["positions"])
            out["terminals"].append({"terminal": path, "login": snap["account"]["login"],
                                     "server": snap["account"]["server"], "closed_positions": n,
                                     "open_positions": snap["account"]["open_positions"],
                                     "seconds": round(time.time() - t0, 1)})
        except Exception as exc:  # noqa: BLE001 - one bad terminal must not stop the others
            out["terminals"].append({"terminal": path, "error": f"{type(exc).__name__}: {exc}"})
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(json.dumps(scan_all(), indent=2))
