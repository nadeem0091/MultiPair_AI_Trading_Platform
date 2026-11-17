"""Daily Strategy Lab: 1-2 new strategies per day from the day's experience, validated honestly.

1. **Experience** (idea source): the last 48 h of live closed candles for every pair (M15 + H1).
   All 60 rules are evaluated on them (vectorised engine, proven identical to the live engine) and
   each candidate's outcome is simulated with the EA exit policy.
2. **Hypotheses**: a base rule x timeframe plus one or two conditions known at signal time:
   FX session, volatility regime (ATR rank), trend strength (ADX) and direction. They are ranked by
   the day's shrunk mean R. A good day means nothing yet: one day of data selects noise.
3. **Validation**: every hypothesis is tested on the *development* ledger (2010 -> holdout start,
   net of costs) with the same promotion gate as Phase 1: OOS after the Phase 1 cut, DSR counting
   every trial ever run (Phase 1 + all lab trials), bootstrap CI and Monte Carlo breach.
   The holdout period is never read. The idea comes from new live data, and the test from older data.
4. **Selection**: at most ``max_new`` per day, PASS first, then WATCH, then the best REJECT. All are
   logged with their status. Only PASS becomes ``SHADOW_CANDIDATE``. Nothing here trades:
   promotion beyond SHADOW follows ``config/deployment_ladder.yaml`` and needs a person.
"""
from __future__ import annotations

import itertools
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import duckdb
import numpy as np
import pandas as pd

from backtester.advanced_validation import PromotionGate, monte_carlo_breach, promotion_decision
from data_center.lake import LAKE_ROOT

logger = logging.getLogger("AI_Trading_Platform.StrategyLab")

LAB_LOG = os.path.join("database", "research", "strategy_lab.jsonl")
LAB_REPORT = os.path.join("reports", "strategy_lab_latest.json")
P1_REPORT = os.path.join("reports", "phase1_promotion_report.json")
TF_SEC = {"M15": 900, "H1": 3600}
SESSIONS = {"ASIA": (0, 7), "LONDON": (7, 12), "NEW_YORK": (12, 17), "LATE": (17, 24)}

Cond = Tuple[str, str]
CONDITIONS: List[Cond] = ([("session", s) for s in SESSIONS] + [("vol", v) for v in ("low", "mid", "high")]
                          + [("trend", t) for t in ("strong", "weak")] + [("dir", d) for d in ("BUY", "SELL")])


# ---------------------------------------------------------------- condition grammar

def cond_mask(df: pd.DataFrame, c: Cond) -> np.ndarray:
    kind, v = c
    if kind == "session":
        a, b = SESSIONS[v]
        h = df["f_hour"].to_numpy()
        return (h >= a) & (h < b)
    if kind == "vol":
        r = df["f_atr_rank"].to_numpy(float)
        return {"low": r < 1 / 3, "mid": (r >= 1 / 3) & (r < 2 / 3), "high": r >= 2 / 3}[v]
    if kind == "trend":
        a = df["f_adx"].to_numpy(float)
        return a >= 25 if v == "strong" else a < 20
    if kind == "dir":
        return (df["direction"].astype(str) == v).to_numpy()
    raise ValueError(c)


def cond_sql(c: Cond) -> str:
    kind, v = c
    if kind == "session":
        a, b = SESSIONS[v]
        return f"(f_hour >= {a} AND f_hour < {b})"
    if kind == "vol":
        return {"low": "(f_atr_rank < 0.3333333)", "mid": "(f_atr_rank >= 0.3333333 AND f_atr_rank < 0.6666667)",
                "high": "(f_atr_rank >= 0.6666667)"}[v]
    if kind == "trend":
        return "(f_adx >= 25)" if v == "strong" else "(f_adx < 20)"
    if kind == "dir":
        return f"(direction = '{v}')"
    raise ValueError(c)


def hypothesis_key(sid: str, tf: str, conds: List[Cond]) -> str:
    return f"LAB|{sid}|{tf}|" + "&".join(f"{k}={v}" for k, v in conds)


def _compatible(a: Cond, b: Cond) -> bool:
    return a[0] != b[0]


# ---------------------------------------------------------------- 1. experience

def todays_experience(window_h: int = 48, now_utc: Optional[float] = None, bars: int = 1500) -> pd.DataFrame:
    """Candidates of the last ``window_h`` hours on live closed candles, with EA-policy gross R."""
    from core.symbol_discovery import compute_pip_size
    from data_center.duckdb_store import DuckDBStore
    from data_center.feature_engineer import FeatureEngineer
    from data_center.time_utils import ServerTimeRule, rule_for_server, to_epoch_seconds
    from research.build_ledger import research_genome, signal_features
    from research.trade_simulator import Bars, simulate
    from strategies.engine_60_vectorized import generate_candidates

    with open(os.path.join("reports", "phase2_broker_audit.json"), "r", encoding="utf-8-sig") as f:
        p2 = json.load(f)
    server = p2.get("readiness", {}).get("account", {}).get("server", "FTMO-Demo")
    try:
        rule = rule_for_server(server)
    except KeyError:
        rule = ServerTimeRule("NY_CLOSE", 2, 3)
    now_utc = now_utc or datetime.now(timezone.utc).timestamp()
    genome = research_genome()
    store = DuckDBStore()
    parts = []
    try:
        for s in p2.get("eligible_forex_symbols", []):
            pip = compute_pip_size(int(s["digits"]), float(s["point"]), s["asset_class"])
            for tf in TF_SEC:
                raw = store.load_ohlc(s["broker_symbol"], tf, limit=bars)
                if len(raw) < 400:
                    continue
                utc = rule.server_to_utc(to_epoch_seconds(raw["timestamp_utc"]))
                raw = raw.assign(timestamp_utc=pd.to_datetime(utc, unit="s", utc=True))
                # closed candles only (the live store may hold the forming one)
                raw = raw[utc + TF_SEC[tf] <= now_utc].reset_index(drop=True)
                feat = FeatureEngineer.compute_features(raw)
                cand = generate_candidates(feat, s["broker_symbol"], s["asset_class"], tf, pip, genome)
                if cand.empty:
                    continue
                sim = simulate(Bars.from_frame(feat, TF_SEC[tf], ts_col="timestamp_utc"), cand["bar_idx"].to_numpy(),
                               cand["direction"].to_numpy(), cand["sl_distance_price"].to_numpy(),
                               cand["rr_ratio"].to_numpy(), float(s["point"]), max_hold=32)
                led = pd.concat([cand.reset_index(drop=True), sim], axis=1)
                led = led[led["complete"] & (led["entry_ts"] >= now_utc - window_h * 3600)].reset_index(drop=True)
                if led.empty:
                    continue
                fe = signal_features(feat).iloc[led["bar_idx"].to_numpy()].reset_index(drop=True)
                led = pd.concat([led, fe[["f_hour", "f_atr_rank", "f_adx"]]], axis=1)
                led["symbol"], led["timeframe"] = s["broker_symbol"], tf
                parts.append(led[["symbol", "timeframe", "strategy_id", "direction", "entry_ts", "ea_gross_r",
                                  "f_hour", "f_atr_rank", "f_adx"]])
    finally:
        store.close()
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


# ---------------------------------------------------------------- 2. hypotheses

def hypotheses(exp: pd.DataFrame, max_h: int = 10, min_n: int = 3, prior_n: int = 3,
               exclude: Optional[set] = None) -> List[Dict[str, Any]]:
    """Best (rule, TF, conditions) of the day by shrunk mean R = sum / (n + prior_n)."""
    exclude = exclude or set()
    out = []
    if exp.empty:
        return out
    for (sid, tf), g in exp.groupby(["strategy_id", "timeframe"]):
        masks = {c: cond_mask(g, c) for c in CONDITIONS}
        combos: List[List[Cond]] = [[c] for c in CONDITIONS]
        combos += [[a, b] for a, b in itertools.combinations(CONDITIONS, 2) if _compatible(a, b)]
        r = g["ea_gross_r"].to_numpy()
        for conds in combos:
            m = np.logical_and.reduce([masks[c] for c in conds])
            n = int(m.sum())
            if n < min_n:
                continue
            key = hypothesis_key(str(sid), str(tf), conds)
            if key in exclude:
                continue
            out.append({"key": key, "strategy_id": str(sid), "timeframe": str(tf), "conditions": conds,
                        "today_n": n, "today_mean_r": float(r[m].mean()),
                        "today_score": float(r[m].sum() / (n + prior_n)),
                        "today_symbols": sorted(set(g.loc[m, "symbol"].astype(str)))})
    out.sort(key=lambda h: h["today_score"], reverse=True)
    # one hypothesis per base rule x TF in the shortlist (avoid 10 near-copies)
    seen, short = set(), []
    for h in out:
        if (h["strategy_id"], h["timeframe"]) in seen or h["today_score"] <= 0:
            continue
        seen.add((h["strategy_id"], h["timeframe"]))
        short.append(h)
        if len(short) >= max_h:
            break
    return short


# ---------------------------------------------------------------- 3. validation

def phase1_context(path: str = P1_REPORT) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            p = json.load(f)
        ea = p["policies"]["ea"]
        return {"n_trials": int(p["n_trials"]), "var_sr": float(ea["var_sr_cells"]),
                "pbo": float(ea["pbo_selection"]["pbo"]),
                "oos_cut": int(pd.Timestamp(ea["oos_start_utc"]).timestamp())}
    except (OSError, KeyError, ValueError, TypeError):
        return {"n_trials": 6371, "var_sr": 0.01, "pbo": float("nan"), "oos_cut": None}


def load_hypothesis_trades(h: Dict[str, Any], root: str = LAKE_ROOT) -> pd.DataFrame:
    """Non-overlapping dev-period trades of the hypothesis across all pairs (EA policy, net of costs)."""
    from research.ledger_io import non_overlapping_codes
    pat = os.path.join(root, "ledger", "symbol=*", f"timeframe={h['timeframe']}", "*", "*.parquet").replace("\\", "/")
    where = " AND ".join(["period = 'dev'", "strategy_id = ?"] + [cond_sql(tuple(c)) for c in h["conditions"]])
    con = duckdb.connect()
    try:
        df = con.execute(f"SELECT symbol, entry_ts, ea_exit_ts, ea_net_r FROM read_parquet('{pat}', hive_partitioning=false) "
                         f"WHERE {where} ORDER BY symbol, entry_ts", [h["strategy_id"]]).df()
    finally:
        con.close()
    if df.empty:
        return df
    codes = pd.factorize(df["symbol"], sort=True)[0]
    keep = non_overlapping_codes(codes, df["entry_ts"].to_numpy(np.int64), df["ea_exit_ts"].to_numpy(np.int64))
    return df[keep].sort_values("entry_ts", kind="mergesort").reset_index(drop=True)


def validate(h: Dict[str, Any], n_trials: int, ctx: Dict[str, Any], gate: PromotionGate = PromotionGate(),
             seed: int = 20261117, root: str = LAKE_ROOT) -> Dict[str, Any]:
    t = load_hypothesis_trades(h, root)
    if t.empty:
        return {"decision": "REJECT", "reasons": ["no development-period trades"], "metrics": {"oos_trades": 0}}
    cut = ctx.get("oos_cut") or int(np.quantile(t["entry_ts"], 0.30))
    is_, oos = t[t["entry_ts"] < cut], t[t["entry_ts"] >= cut]
    r = oos["ea_net_r"].to_numpy()
    mc = monte_carlo_breach(oos["entry_ts"].to_numpy() // 86400, r, 0.5, 3.8, 8.0, horizons=(30,), n_sims=1000,
                            seed=seed) if len(r) else {}
    res = promotion_decision(h["key"], r, n_trials, ctx["var_sr"], ctx["pbo"],
                             mc.get("30d", {}).get("p_any_breach"), gate, seed).to_dict()
    res["metrics"]["is_trades"] = int(len(is_))
    res["metrics"]["is_net_expectancy_r"] = float(is_["ea_net_r"].mean()) if len(is_) else float("nan")
    res["metrics"]["pairs"] = int(t["symbol"].nunique())
    return res


# ---------------------------------------------------------------- 4. daily run

def _read_log(path: str = LAB_LOG) -> List[Dict[str, Any]]:
    if not os.path.isfile(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


_RANK = {"PASS": 0, "WATCH": 1, "REJECT": 2}
_STATUS = {"PASS": "SHADOW_CANDIDATE", "WATCH": "WATCH", "REJECT": "REJECTED"}


def run_daily(max_new: int = 2, max_hypotheses: int = 10, exp: Optional[pd.DataFrame] = None,
              root: str = LAKE_ROOT, log_path: str = LAB_LOG, report_path: str = LAB_REPORT) -> Dict[str, Any]:
    from research.manifest import TrialsLog

    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    history = _read_log(log_path)
    exp = todays_experience() if exp is None else exp
    hyps = hypotheses(exp, max_h=max_hypotheses, exclude={h["key"] for h in history})
    ctx = phase1_context()
    n_trials = ctx["n_trials"] + len(history) + len(hyps)       # every test ever run counts
    tested = []
    for h in hyps:
        v = validate(h, n_trials, ctx, root=root)
        tested.append({**h, "date": day, "decision": v["decision"], "reasons": v.get("reasons", []),
                       "dev": v["metrics"], "n_trials": n_trials})
    tested.sort(key=lambda x: (_RANK[x["decision"]], -(x["dev"].get("net_expectancy_r") or -9)))
    for i, t in enumerate(tested):
        t["selected"] = i < max_new
        t["status"] = _STATUS[t["decision"]] if t["selected"] else "TESTED_NOT_SELECTED"
    os.makedirs(os.path.dirname(log_path) or ".", exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as f:
        for t in tested:
            f.write(json.dumps(t, default=float) + "\n")
    if tested:
        try:
            TrialsLog().log(f"strategy_lab_{day}", [{
                "trial_key": t["key"], "strategy_id": t["strategy_id"], "timeframe": t["timeframe"],
                "period": "dev_oos", "n_trades": int(t["dev"].get("oos_trades", 0)),
                "net_expectancy_r": t["dev"].get("net_expectancy_r"), "sharpe_per_trade": t["dev"].get("sharpe_per_trade")}
                for t in tested])
        except Exception as exc:  # noqa: BLE001 - the lab log above is the primary record
            logger.warning("trials log write failed: %s", exc)
    allh = history + tested
    report = {
        "date": day, "experience_candidates": int(len(exp)), "hypotheses_tested": len(tested),
        "n_trials_for_dsr": n_trials, "created_today": [t for t in tested if t["selected"]],
        "all_time": {"tested": len(allh),
                     "shadow_candidates": [t for t in allh if t.get("status") == "SHADOW_CANDIDATE"],
                     "by_decision": pd.Series([t["decision"] for t in allh]).value_counts().to_dict() if allh else {}},
        "note": ("Ideas come from the last 48 h of live candles; validation uses the 2010 -> 2026-04 development "
                 "ledger only (holdout untouched). Nothing is traded automatically."),
    }
    os.makedirs(os.path.dirname(report_path) or ".", exist_ok=True)
    with open(report_path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, default=float)
    os.replace(report_path + ".tmp", report_path)
    return report
