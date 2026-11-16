from __future__ import annotations
import logging
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Tuple, Any

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None

logger = logging.getLogger("AI_Trading_Platform.SymbolDiscovery")

ISO_FOREX_CURRENCIES = {
    "USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF",
    "SGD", "HKD", "NOK", "SEK", "DKK", "PLN", "TRY", "ZAR",
    "MXN", "CNH", "CZK", "HUF", "ILS", "THB",
}

G8_MAJOR_CURRENCIES = {"USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF"}

FOREX_MAJORS_SET = {
    "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "NZDUSD", "USDCAD", "USDCHF"
}

METAL_CODES = {"XAU", "XAG", "XPT", "XPD", "GOLD", "SILVER"}
CRYPTO_CODES = {"BTC", "ETH", "SOL", "XRP", "BNB", "ADA", "DOGE", "LTC"}
ENERGY_CODES = {"WTI", "BRENT", "XTI", "XBR", "USOIL", "UKOIL", "NGAS"}
INDEX_CODES = {
    "US30", "US100", "NAS100", "USTEC", "US500", "SPX500",
    "GER40", "DE40", "UK100", "FRA40", "JP225", "AUS200", "EU50"
}


@dataclass
class SymbolSpecification:
    broker_symbol: str
    canonical_pair: str
    asset_class: str
    base_currency: str
    quote_currency: str
    prefix: str
    suffix: str
    digits: int
    point: float
    pip_size: float
    contract_size: float
    tick_size: float
    tick_value: float
    volume_min: float
    volume_max: float
    volume_step: float
    stops_level_points: int
    spread_points: int
    spread_pips: float
    bid: float
    ask: float
    trade_mode: int
    is_tradable: bool
    eligible_for_scanner: bool
    filter_reason: str
    mt5_path: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def classify_symbol_name(
    raw_symbol: str,
    mt5_path: str = "",
    currency_base: str = "",
    currency_profit: str = "",
) -> Tuple[str, str, str, str, str, str]:
    upper = raw_symbol.upper()
    path_upper = mt5_path.upper()

    for m_code in METAL_CODES:
        if m_code in upper or "METAL" in path_upper or ("SPOT" in path_upper and "XAU" in upper):
            return raw_symbol, "METAL", currency_base or m_code, currency_profit or "USD", "", ""

    for c_code in CRYPTO_CODES:
        if upper.startswith(c_code) or "CRYPTO" in path_upper:
            return raw_symbol, "CRYPTO", currency_base or c_code, currency_profit or "USD", "", ""

    for e_code in ENERGY_CODES:
        if e_code in upper or "ENERG" in path_upper or "OIL" in path_upper:
            return raw_symbol, "ENERGY", currency_base or e_code, currency_profit or "USD", "", ""

    for idx_code in INDEX_CODES:
        if idx_code in upper or "INDIC" in path_upper or "INDEX" in path_upper or "CASH" in path_upper:
            return raw_symbol, "INDEX", currency_base, currency_profit, "", ""

    for idx in range(len(upper) - 5):
        candidate = upper[idx : idx + 6]
        base_c = candidate[:3]
        quote_c = candidate[3:]
        if (
            base_c in ISO_FOREX_CURRENCIES
            and quote_c in ISO_FOREX_CURRENCIES
            and base_c != quote_c
        ):
            prefix = raw_symbol[:idx]
            suffix = raw_symbol[idx + 6 :]
            if len(prefix) <= 2 and len(suffix) <= 6:
                if candidate in FOREX_MAJORS_SET:
                    a_class = "FOREX_MAJOR"
                elif base_c in G8_MAJOR_CURRENCIES and quote_c in G8_MAJOR_CURRENCIES:
                    a_class = "FOREX_CROSS"
                else:
                    a_class = "FOREX_EXOTIC"
                return candidate, a_class, base_c, quote_c, prefix, suffix

    return raw_symbol, "OTHER", currency_base, currency_profit, "", ""


def compute_pip_size(digits: int, point: float, asset_class: str) -> float:
    if asset_class.startswith("FOREX"):
        if digits in (5, 3):
            return round(point * 10.0, 10)
        return round(point, 10)
    if asset_class == "METAL":
        return round(point * 10.0, 10) if digits >= 2 else round(point, 10)
    return round(point, 10)


class SymbolDiscoveryEngine:
    TIMEFRAME_MAP: Dict[str, int] = {}

    def __init__(self, settings: Dict[str, Any]) -> None:
        self.settings = settings
        self.filters = settings.get("symbol_filters", {})
        if mt5 is not None:
            self.TIMEFRAME_MAP = {
                "M1": mt5.TIMEFRAME_M1,
                "M3": mt5.TIMEFRAME_M3,
                "M5": mt5.TIMEFRAME_M5,
                "M15": mt5.TIMEFRAME_M15,
                "M30": mt5.TIMEFRAME_M30,
                "H1": mt5.TIMEFRAME_H1,
                "H4": mt5.TIMEFRAME_H4,
                "D1": mt5.TIMEFRAME_D1,
            }

    def discover_all_symbols(self) -> List[SymbolSpecification]:
        raw_symbols = mt5.symbols_get()
        if raw_symbols is None:
            logger.error("mt5.symbols_get() returned None.")
            return []

        allowlist = {s.upper() for s in self.filters.get("allowlist", [])}
        denylist = {s.upper() for s in self.filters.get("denylist", [])}

        discovered: List[SymbolSpecification] = []

        for s_info in raw_symbols:
            b_sym = s_info.name
            canonical, a_class, base_c, quote_c, prefix, suffix = classify_symbol_name(
                b_sym,
                getattr(s_info, "path", ""),
                getattr(s_info, "currency_base", ""),
                getattr(s_info, "currency_profit", ""),
            )

            class_enabled = (
                (a_class == "FOREX_MAJOR" and self.filters.get("enable_forex_majors", True))
                or (a_class == "FOREX_CROSS" and self.filters.get("enable_forex_crosses", True))
                or (a_class == "FOREX_EXOTIC" and self.filters.get("enable_forex_exotics", False))
                or (a_class == "METAL" and self.filters.get("enable_metals", False))
                or (a_class == "INDEX" and self.filters.get("enable_indices", False))
                or (a_class == "CRYPTO" and self.filters.get("enable_crypto", False))
            )

            if class_enabled and not s_info.visible:
                mt5.symbol_select(b_sym, True)

            tick = mt5.symbol_info_tick(b_sym) if class_enabled else None
            bid = float(tick.bid) if tick else 0.0
            ask = float(tick.ask) if tick else 0.0

            digits = int(s_info.digits)
            point = float(s_info.point) if s_info.point > 0 else 10.0 ** (-digits)
            pip_sz = compute_pip_size(digits, point, a_class)

            spread_pts = int(s_info.spread)
            if bid > 0 and ask >= bid and point > 0:
                live_spread_pts = int(round((ask - bid) / point))
                if live_spread_pts > 0:
                    spread_pts = live_spread_pts

            spread_pips = round((spread_pts * point) / pip_sz, 2) if pip_sz > 0 else 0.0

            is_tradable = (
                s_info.trade_mode == mt5.SYMBOL_TRADE_MODE_FULL
                and s_info.volume_min > 0
                and s_info.volume_step > 0
            )

            eligible, reason = self._evaluate_eligibility(
                b_sym, canonical, a_class, is_tradable, spread_pips, allowlist, denylist, class_enabled
            )

            spec = SymbolSpecification(
                broker_symbol=b_sym,
                canonical_pair=canonical,
                asset_class=a_class,
                base_currency=base_c,
                quote_currency=quote_c,
                prefix=prefix,
                suffix=suffix,
                digits=digits,
                point=point,
                pip_size=pip_sz,
                contract_size=float(s_info.trade_contract_size),
                tick_size=float(s_info.trade_tick_size),
                tick_value=float(s_info.trade_tick_value),
                volume_min=float(s_info.volume_min),
                volume_max=float(s_info.volume_max),
                volume_step=float(s_info.volume_step),
                stops_level_points=int(s_info.trade_stops_level),
                spread_points=spread_pts,
                spread_pips=spread_pips,
                bid=bid,
                ask=ask,
                trade_mode=int(s_info.trade_mode),
                is_tradable=is_tradable,
                eligible_for_scanner=eligible,
                filter_reason=reason,
                mt5_path=str(getattr(s_info, "path", "")),
            )
            discovered.append(spec)

        return discovered

    def _evaluate_eligibility(
        self,
        broker_sym: str,
        canonical: str,
        asset_class: str,
        is_tradable: bool,
        spread_pips: float,
        allowlist: set,
        denylist: set,
        class_enabled: bool,
    ) -> Tuple[bool, str]:
        if canonical.upper() in denylist or broker_sym.upper() in denylist:
            return False, "DENYLISTED"
        if allowlist and (canonical.upper() not in allowlist and broker_sym.upper() not in allowlist):
            return False, "NOT_IN_ALLOWLIST"
        if not class_enabled:
            return False, f"ASSET_CLASS_DISABLED ({asset_class})"
        if not is_tradable:
            return False, "NOT_TRADABLE_MODE"

        max_spread = 999.0
        if asset_class == "FOREX_MAJOR":
            max_spread = float(self.filters.get("max_spread_pips_majors", 2.5))
        elif asset_class == "FOREX_CROSS":
            max_spread = float(self.filters.get("max_spread_pips_crosses", 4.0))
        elif asset_class == "FOREX_EXOTIC":
            max_spread = float(self.filters.get("max_spread_pips_exotics", 12.0))

        if spread_pips > max_spread and spread_pips > 0:
            return False, f"SPREAD_TOO_HIGH ({spread_pips:.2f} > {max_spread:.2f} pips)"

        return True, "ELIGIBLE"

    def verify_symbol_data(
        self, broker_symbol: str, timeframes: List[str], num_bars: int = 500, tick_minutes: int = 60
    ) -> Dict[str, Any]:
        mt5.symbol_select(broker_symbol, True)
        tf_results: Dict[str, Any] = {}

        for tf_name in timeframes:
            tf_const = self.TIMEFRAME_MAP.get(tf_name)
            if tf_const is None:
                tf_results[tf_name] = {"supported": False, "bars": 0}
                continue

            rates = mt5.copy_rates_from_pos(broker_symbol, tf_const, 0, num_bars)
            if rates is None or len(rates) == 0:
                tf_results[tf_name] = {"supported": False, "bars": 0}
            else:
                first_dt = datetime.fromtimestamp(int(rates[0]["time"]), tz=timezone.utc).isoformat()
                last_dt = datetime.fromtimestamp(int(rates[-1]["time"]), tz=timezone.utc).isoformat()
                tf_results[tf_name] = {
                    "supported": True,
                    "bars_retrieved": int(len(rates)),
                    "oldest_bar_utc": first_dt,
                    "newest_bar_utc": last_dt,
                }

        utc_from = datetime.now(timezone.utc) - timedelta(minutes=tick_minutes)
        ticks = mt5.copy_ticks_from(broker_symbol, utc_from, 2000, mt5.COPY_TICKS_ALL)
        tick_count = int(len(ticks)) if ticks is not None else 0

        return {
            "broker_symbol": broker_symbol,
            "timeframes": tf_results,
            "recent_ticks_retrieved": tick_count,
        }
