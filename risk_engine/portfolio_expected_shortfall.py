"""Portfolio Expected Shortfall, currency clusters and stress tests (Phase 3.1).

* Every position is decomposed into **currency factor exposures** in USD:
  EURUSD long 1 lot = +EUR / -USD notional; XAUUSD long = +XAU / -USD.
* Portfolio ES (CVaR 95 / 97.5%) by historical simulation and filtered historical
  simulation (returns rescaled by current / then EWMA volatility); **incremental ES**
  of a proposed trade = ES(with) - ES(without).
* Cluster cap: the summed stop-risk of all same-sign legs of one currency must stay
  below ``max_cluster_x`` times one trade's risk. This replaces the fixed 0.75 H1 correlation.
* Stress scenarios: a trade is rejected when the stressed loss of portfolio + trade
  exceeds the remaining daily or overall room, whatever its ML score.

Stops are not applied in the historical simulation (losses can exceed the stop
risk), which makes ES conservative. The stop-out stress scenarios cover the
stop-limited case.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class Position:
    symbol: str
    base: str
    quote: str
    direction: str          # BUY / SELL
    lots: float
    contract_size: float
    price: float            # current price (quote per base)
    quote_to_usd: float
    stop_risk_usd: float    # loss at the stop

    @property
    def notional_usd(self) -> float:
        return self.lots * self.contract_size * self.price * self.quote_to_usd


def currency_exposures(positions: List[Position]) -> Dict[str, float]:
    """Net USD exposure per currency (USD itself included, so the sum is ~0)."""
    exp: Dict[str, float] = {}
    for p in positions:
        s = 1.0 if p.direction == "BUY" else -1.0
        exp[p.base] = exp.get(p.base, 0.0) + s * p.notional_usd
        exp[p.quote] = exp.get(p.quote, 0.0) - s * p.notional_usd
    return exp


def currency_returns_from_pairs(closes: Dict[str, pd.Series]) -> pd.DataFrame:
    """Daily (or bar) return of each currency's USD value from USD-pair closes; USD = 0."""
    out = {}
    for sym, s in closes.items():
        base, quote = sym[:3], sym[3:6]
        r = np.log(s).diff()
        if quote == "USD":
            out[base] = r
        elif base == "USD":
            out[quote] = -r
    df = pd.DataFrame(out).dropna(how="all")
    df["USD"] = 0.0
    return df.fillna(0.0)


def _ewma_vol(r: pd.DataFrame, lam: float = 0.94) -> pd.DataFrame:
    return np.sqrt((r ** 2).ewm(alpha=1 - lam, adjust=False).mean().shift(1)).bfill()


def portfolio_pnl_scenarios(exposures: Dict[str, float], ccy_returns: pd.DataFrame, filtered: bool = True) -> np.ndarray:
    cols = [c for c in exposures if c in ccy_returns.columns]
    missing = [c for c in exposures if c not in ccy_returns.columns and abs(exposures[c]) > 0]
    if missing:
        raise KeyError(f"No return history for currencies {missing}")
    R = ccy_returns[cols]
    if filtered:
        vol = _ewma_vol(R)
        cur = np.sqrt((R ** 2).ewm(alpha=0.06, adjust=False).mean()).iloc[-1]
        R = R / vol.replace(0, np.nan) * cur
        R = R.fillna(0.0)
    e = np.array([exposures[c] for c in cols])
    return (np.expm1(R.to_numpy()) * e).sum(axis=1)


def expected_shortfall(pnl: np.ndarray, level: float = 0.975) -> float:
    """Average loss beyond the (1-level) quantile, reported as a positive number."""
    pnl = np.asarray(pnl, float)
    if len(pnl) == 0:
        return 0.0
    q = np.quantile(pnl, 1 - level)
    tail = pnl[pnl <= q]
    return float(-tail.mean()) if len(tail) else 0.0


def incremental_es(book: List[Position], candidate: Position, ccy_returns: pd.DataFrame,
                   level: float = 0.975, filtered: bool = True) -> Dict[str, float]:
    base = expected_shortfall(portfolio_pnl_scenarios(currency_exposures(book), ccy_returns, filtered), level) if book else 0.0
    new = expected_shortfall(portfolio_pnl_scenarios(currency_exposures(book + [candidate]), ccy_returns, filtered), level)
    return {"es_before": base, "es_after": new, "incremental_es": new - base}


def cluster_risk(positions: List[Position]) -> Dict[str, float]:
    """Summed stop risk of all same-sign legs per currency, keyed like 'USD-' / 'EUR+'."""
    out: Dict[str, float] = {}
    for p in positions:
        s = 1 if p.direction == "BUY" else -1
        for ccy, sign in ((p.base, s), (p.quote, -s)):
            k = f"{ccy}{'+' if sign > 0 else '-'}"
            out[k] = out.get(k, 0.0) + p.stop_risk_usd
    return out


STRESS_SCENARIOS: Dict[str, Dict[str, float]] = {
    # currency USD-value moves (fraction); USD rally = every other currency falls vs USD
    "USD_RALLY_3PCT": {c: -0.03 for c in ("EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF", "XAU")},
    "JPY_SPIKE_5PCT": {"JPY": 0.05},
    "CHF_SAFE_HAVEN_4PCT": {"CHF": 0.04},
    "CB_SURPRISE_GBP_2PCT": {"GBP": -0.02},
    "CB_SURPRISE_EUR_2PCT": {"EUR": -0.02},
    "RISK_OFF_COMMODITY_FX": {"AUD": -0.03, "NZD": -0.03, "CAD": -0.02, "JPY": 0.03, "CHF": 0.02},
    "NFP_CPI_USD_1_5PCT": {c: -0.015 for c in ("EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF")},
}


def stress_losses(positions: List[Position], stop_slippage_r: float = 0.5, gap_multiple: float = 1.5) -> Dict[str, float]:
    """Loss (positive USD) per scenario, including the stop-based ones."""
    exp = currency_exposures(positions)
    out = {}
    for name, shock in STRESS_SCENARIOS.items():
        pnl = sum(exp.get(c, 0.0) * m for c, m in shock.items())
        out[name] = max(0.0, -pnl)
    total_stop = sum(p.stop_risk_usd for p in positions)
    out["ALL_STOPPED_OUT_WITH_SLIPPAGE"] = total_stop * (1 + stop_slippage_r)
    out["LIQUIDITY_VANISH_SPREAD_X5"] = total_stop * (1 + 2 * stop_slippage_r)
    out["WEEKEND_GAP_THROUGH_STOPS"] = total_stop * gap_multiple
    return out


@dataclass
class PortfolioCheck:
    approved: bool
    reasons: List[str]
    metrics: Dict[str, float]


def check_trade(book: List[Position], candidate: Position, daily_room_usd: float, overall_room_usd: float,
                single_trade_risk_usd: float, max_cluster_x: float, ccy_returns: Optional[pd.DataFrame] = None,
                max_incremental_es_usd: Optional[float] = None) -> PortfolioCheck:
    reasons: List[str] = []
    metrics: Dict[str, float] = {}
    new_book = book + [candidate]
    clusters = cluster_risk(new_book)
    cap = max_cluster_x * single_trade_risk_usd
    for k, v in clusters.items():
        if v > cap + 1e-9:
            reasons.append(f"CLUSTER_{k} risk {v:.0f} > {cap:.0f} USD")
    stress = stress_losses(new_book)
    worst_name = max(stress, key=stress.get)
    metrics.update({f"stress_{k}": v for k, v in stress.items()})
    room = min(daily_room_usd, overall_room_usd)
    if stress[worst_name] > room:
        reasons.append(f"STRESS_{worst_name} loss {stress[worst_name]:.0f} > remaining room {room:.0f} USD")
    if ccy_returns is not None:
        ies = incremental_es(book, candidate, ccy_returns)
        metrics.update(ies)
        if max_incremental_es_usd is not None and ies["incremental_es"] > max_incremental_es_usd:
            reasons.append(f"INCREMENTAL_ES {ies['incremental_es']:.0f} > {max_incremental_es_usd:.0f} USD")
    return PortfolioCheck(not reasons, reasons, metrics)
