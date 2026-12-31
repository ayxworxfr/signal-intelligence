from __future__ import annotations

from datetime import datetime, timezone

import pytest

from sie.errors import ConfigError
from sie.sources.schedule import next_run_at, validate_schedule


def test_interval_next_run():
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    assert next_run_at({"kind": "interval", "minutes": 60}, now) == "2026-12-17T13:00:00Z"


def test_daily_cst_to_utc_boundaries():
    # 02:19 Asia/Shanghai on Dec 17 == 18:19 UTC Dec 16
    before = datetime(2026, 12, 16, 18, 19, tzinfo=timezone.utc)
    assert next_run_at({"kind": "daily", "at": "02:20", "tz": "Asia/Shanghai"}, before) == "2026-12-16T18:20:00Z"
    # exactly 02:20 local moves to the next day
    exact = datetime(2026, 12, 16, 18, 20, tzinfo=timezone.utc)
    assert next_run_at({"kind": "daily", "at": "02:20", "tz": "Asia/Shanghai"}, exact) == "2026-12-17T18:20:00Z"


def test_weekly_next_run():
    weekly = {"kind": "weekly", "weekday": 1, "at": "08:10", "tz": "Asia/Shanghai"}
    # Friday 2026-12-18 03:00 CST -> next Monday 2026-12-21 08:10 CST
    friday = datetime(2026, 12, 17, 19, 0, tzinfo=timezone.utc)
    assert next_run_at(weekly, friday) == "2026-12-21T00:10:00Z"
    # Exactly at the scheduled time advances to the following week.
    exact = datetime(2026, 12, 21, 0, 10, tzinfo=timezone.utc)
    assert next_run_at(weekly, exact) == "2026-12-28T00:10:00Z"


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "interval", "minutes": 0},
        {"kind": "interval", "minutes": -5},
        {"kind": "interval", "minutes": 5, "extra": 1},
        {"kind": "daily", "at": "25:00", "tz": "Asia/Shanghai"},
        {"kind": "daily", "at": "02:20"},
        {"kind": "daily", "at": "02:20", "tz": "Not/AZone"},
        {"kind": "weekly", "at": "02:20"},
        {"kind": "weekly", "weekday": 0, "at": "08:10", "tz": "Asia/Shanghai"},
        {"kind": "weekly", "weekday": 8, "at": "08:10", "tz": "Asia/Shanghai"},
        {"kind": "weekly", "weekday": True, "at": "08:10", "tz": "Asia/Shanghai"},
        {"kind": "weekly", "weekday": 1, "at": "08:10", "tz": "Asia/Shanghai", "extra": 1},
        {},
    ],
)
def test_invalid_schedule_rejected(bad):
    with pytest.raises(ConfigError):
        validate_schedule(bad)
