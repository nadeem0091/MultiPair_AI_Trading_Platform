"""Phase 0-B: server time -> UTC and closed-bar discipline (audit L-1, L-2)."""
from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pytest

from data_center.time_utils import (
    ServerTimeRule, bar_is_closed, rule_for_server, verify_weekly_open,
)

NY = ServerTimeRule("NY_CLOSE", 2, 3)


def _ep(*a: int) -> int:
    return int(datetime(*a, tzinfo=timezone.utc).timestamp())


def test_observed_ftmo_offset_2026_11_16() -> None:
    # Measured: server bar 11:30 was written at ~09:44 UTC -> offset +2 h in November.
    assert NY.server_to_utc(np.array([_ep(2026, 11, 16, 11, 30)]))[0] == _ep(2026, 11, 16, 9, 30)


@pytest.mark.parametrize("server,utc", [
    # 2026 US DST: 8 Mar 07:00 UTC -> 1 Nov 06:00 UTC
    ((2026, 3, 6, 23, 0), (2026, 3, 6, 21, 0)),   # Friday before switch: +2
    ((2026, 3, 9, 0, 0), (2026, 3, 8, 21, 0)),    # Monday after switch: +3
    ((2026, 3, 23, 12, 0), (2026, 3, 23, 9, 0)),  # US DST, EU winter (mismatch week): +3 under NY_CLOSE
    ((2026, 10, 30, 12, 0), (2026, 10, 30, 9, 0)),  # EU winter, US DST (mismatch week): +3
    ((2026, 11, 2, 0, 0), (2026, 11, 1, 22, 0)),  # after US fall back: +2
])
def test_ny_close_dst_boundaries(server, utc) -> None:
    assert NY.server_to_utc(np.array([_ep(*server)]))[0] == _ep(*utc)


def test_eet_differs_in_mismatch_week() -> None:
    eet = ServerTimeRule("EET", 2, 3)
    s = np.array([_ep(2026, 3, 23, 12, 0)])
    assert eet.server_to_utc(s)[0] == _ep(2026, 3, 23, 10, 0)   # EU still winter -> +2


def test_roundtrip_over_many_years() -> None:
    utc = np.arange(_ep(2010, 1, 4), _ep(2026, 11, 1), 3600 * 7, dtype=np.int64)
    assert np.array_equal(NY.server_to_utc(NY.utc_to_server(utc)), utc)


def test_weekly_open_verification_scores_rule() -> None:
    # Synthetic weekly opens: Monday 00:00 server under NY_CLOSE for 2 years
    opens = []
    for week_utc in range(_ep(2024, 1, 7, 22), _ep(2025, 12, 28), 7 * 86400):
        srv = NY.utc_to_server(np.array([week_utc]))[0]
        opens.append(srv - (srv % 86400))  # snap to server midnight
    hourly = np.concatenate([np.arange(o, o + 5 * 86400, 3600) for o in opens])
    assert verify_weekly_open(hourly, NY) > 0.95
    assert verify_weekly_open(hourly, ServerTimeRule("FIXED", fixed_offset_hours=2)) < 0.8


def test_unknown_server_is_not_guessed() -> None:
    assert rule_for_server("FTMO-Demo2") is not None
    with pytest.raises(KeyError):
        rule_for_server("SomeBroker-Live")


def test_candle_only_usable_after_close() -> None:
    open_utc = _ep(2026, 11, 16, 9, 30)
    m15 = 900
    assert not bar_is_closed(np.array([open_utc]), m15, open_utc + 899)[0]
    assert bar_is_closed(np.array([open_utc]), m15, open_utc + 900)[0]


def test_to_epoch_seconds_any_resolution() -> None:
    import pandas as pd
    from data_center.time_utils import to_epoch_seconds

    t = pd.Series(pd.to_datetime(["2026-11-16 09:30"], utc=True))
    want = _ep(2026, 11, 16, 9, 30)
    for unit in ("ns", "us", "ms", "s"):
        assert to_epoch_seconds(t.dt.as_unit(unit))[0] == want, unit
    assert to_epoch_seconds(["2026-11-16T09:30:00+00:00"])[0] == want
