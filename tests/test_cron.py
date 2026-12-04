"""Testy wyrażeń cron: dzień tygodnia jak w cronie (0 i 7 = niedziela)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.config import RuntimeConfig
from app.cron import crontab_trigger
from app.scheduler import CleanupScheduler

# Poniedziałek 2026-11-30, 12:00 UTC.
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def _fire_times(expr: str, count: int) -> list[str]:
    """Kolejne uruchomienia od NOW jako ``RRRR-MM-DD GG:MM`` (UTC)."""
    trigger = crontab_trigger(expr, timezone="UTC")
    times, previous, now = [], None, NOW
    for _ in range(count):
        previous = trigger.get_next_fire_time(previous, now)
        times.append(previous.strftime("%Y-%m-%d %H:%M"))
        now = previous + timedelta(seconds=1)
    return times


MON_FRI = ["2026-12-01 03:00", "2026-12-02 03:00", "2026-12-03 03:00",
           "2026-12-04 03:00", "2026-12-07 03:00"]


@pytest.mark.parametrize(
    "expr,expected",
    [
        ("0 3 * * 0", ["2026-12-06 03:00"]),                    # niedziela
        ("0 3 * * 7", ["2026-12-06 03:00"]),                    # 7 to też niedziela
        ("0 3 * * 1", ["2026-12-07 03:00"]),                    # poniedziałek
        ("0 3 * * 6", ["2026-12-05 03:00"]),                    # sobota
        ("0 3 * * sun", ["2026-12-06 03:00"]),
        ("0 3 * * 1-5", MON_FRI),                               # pn–pt
        ("0 3 * * mon-fri", MON_FRI),
        ("0 3 * * 1,3", ["2026-12-02 03:00", "2026-12-07 03:00", "2026-12-09 03:00"]),
        ("0 3 * * 0-2", ["2026-12-01 03:00", "2026-12-06 03:00", "2026-12-07 03:00"]),
        # */2 w cronie = 0,2,4,6: niedziela, wtorek, czwartek, sobota
        ("0 3 * * */2", ["2026-12-01 03:00", "2026-12-03 03:00",
                         "2026-12-05 03:00", "2026-12-06 03:00"]),
        ("0 3 * * sat-sun", ["2026-12-05 03:00", "2026-12-06 03:00", "2026-12-12 03:00"]),
    ],
)
def test_day_of_week_follows_cron(expr, expected):
    assert _fire_times(expr, len(expected)) == expected


def test_minute_hour_day_and_month_keep_their_positions():
    assert _fire_times("30 4 15 12 *", 1) == ["2026-12-15 04:30"]


@pytest.mark.parametrize(
    "expr",
    ["@daily", "0 3 * *", "0 3 * * 8", "0 3 * * 1#2", "0 3 * * 1-x", "59/15 * * * *"],
)
def test_expressions_the_scheduler_cannot_run_raise_value_error(expr):
    with pytest.raises(ValueError):
        crontab_trigger(expr, timezone="UTC")


def test_scheduler_runs_numeric_sunday_on_sunday():
    scheduler = CleanupScheduler(lambda: None, timezone="UTC")
    try:
        scheduler.start(RuntimeConfig(auto_clean=True, clean_cron="0 3 * * 0"))
        assert scheduler.next_run().weekday() == 6  # niedziela
    finally:
        scheduler.shutdown()
