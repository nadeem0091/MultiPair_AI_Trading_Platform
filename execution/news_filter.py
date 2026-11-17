"""High-impact news filter: no new entries on a pair within +/- N minutes of a high-impact release
for either of its currencies (FTMO Standard funded rule: 2 minutes before/after).

Calendar: the public weekly JSON feed used by many EAs (ForexFactory export), cached in
``database/news_calendar.json`` and refreshed every 6 hours. If the feed cannot be fetched and no
cache exists, the filter blocks nothing and says so in the reason log.
Settings: ``config/ea_lab.json`` -> ``news_filter_enabled``, ``news_window_min``, ``news_impacts``.
"""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger("AI_Trading_Platform.News")

FEED_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
CACHE = os.path.join("database", "news_calendar.json")
MAX_AGE_SEC = 6 * 3600


def parse_events(raw: List[Dict[str, Any]], impacts=("High",)) -> List[Dict[str, Any]]:
    out = []
    for e in raw:
        if str(e.get("impact", "")) not in impacts:
            continue
        try:
            ts = datetime.fromisoformat(str(e["date"])).astimezone(timezone.utc).timestamp()
        except (KeyError, ValueError):
            continue
        out.append({"title": str(e.get("title", "")), "currency": str(e.get("country", "")).upper(),
                    "impact": str(e.get("impact")), "utc_epoch": int(ts)})
    return out


def load_calendar(cache: str = CACHE, fetch: bool = True, now: Optional[float] = None) -> Dict[str, Any]:
    now = now or time.time()
    cached = None
    if os.path.isfile(cache):
        try:
            with open(cache, "r", encoding="utf-8") as f:
                cached = json.load(f)
        except (OSError, ValueError):
            cached = None
    if cached and now - cached.get("fetched_epoch", 0) < MAX_AGE_SEC:
        return cached
    if fetch:
        try:
            req = urllib.request.Request(FEED_URL, headers={"User-Agent": "MultiPairPlatform/1.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                raw = json.loads(r.read().decode("utf-8"))
            cached = {"fetched_epoch": now, "source": FEED_URL, "events": raw}
            os.makedirs(os.path.dirname(cache) or ".", exist_ok=True)
            with open(cache + ".tmp", "w", encoding="utf-8") as f:
                json.dump(cached, f)
            os.replace(cache + ".tmp", cache)
        except Exception as exc:  # noqa: BLE001 - keep the stale cache if any
            logger.warning("news feed fetch failed: %s", exc)
    return cached or {"fetched_epoch": 0, "events": []}


def blocking_event(symbol: str, now_utc: float, events: List[Dict[str, Any]], window_min: int = 2) -> Optional[Dict[str, Any]]:
    base, quote = symbol[:3].upper(), symbol[3:6].upper()
    w = window_min * 60
    for e in events:
        if e["currency"] in (base, quote) and abs(e["utc_epoch"] - now_utc) <= w:
            return e
    return None


def news_block_reason(symbol: str, now_utc: Optional[float] = None) -> Optional[str]:
    from core.ea_lab_config import EALabConfig
    cfg = EALabConfig.load()
    if not cfg.news_filter_enabled:
        return None
    now_utc = now_utc or time.time()
    events = parse_events(load_calendar().get("events", []), tuple(cfg.news_impacts))
    e = blocking_event(symbol, now_utc, events, cfg.news_window_min)
    if e:
        return f"NEWS {e['currency']} {e['title']} at {datetime.fromtimestamp(e['utc_epoch'], timezone.utc):%H:%M} UTC"
    return None
