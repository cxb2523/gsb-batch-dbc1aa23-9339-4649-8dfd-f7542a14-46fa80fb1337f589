"""Wyrażenia cron: jeden parser dla walidacji i dla harmonogramu."""

from __future__ import annotations

from apscheduler.triggers.cron import CronTrigger

# Numeracja dni jak w cronie: 0 = niedziela (7 to też niedziela).
_CRON_DAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")


def crontab_trigger(expr: str, timezone) -> CronTrigger:
    """Buduje ``CronTrigger`` z wyrażenia crontab (5 pól).

    ``CronTrigger.from_crontab`` w APScheduler 3.x liczy dni tygodnia od
    poniedziałku = 0, więc ``0 3 * * 0`` uruchamiałoby się w poniedziałki.
    Pole dnia tygodnia czytamy tu jak w cronie i przekazujemy jako nazwy dni,
    które APScheduler rozumie jednoznacznie. Pozostałe pola parsuje APScheduler.
    Nieprawidłowe wyrażenie rzuca ``ValueError``.
    """
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError(f"oczekiwano 5 pól, jest {len(fields)}")
    minute, hour, day, month, day_of_week = fields
    return CronTrigger(
        minute=minute,
        hour=hour,
        day=day,
        month=month,
        day_of_week=_cron_day_of_week(day_of_week),
        timezone=timezone,
    )


def _cron_day_of_week(field: str) -> str:
    """Zamienia pole dnia tygodnia z crona na listę nazw dni dla APScheduler."""
    days = set()
    for part in field.lower().split(","):
        span, _, step_text = part.partition("/")
        step = int(step_text) if step_text else 1
        if step < 1:
            raise ValueError(f"nieprawidłowy krok {part!r}")
        if span == "*":
            first, last = 0, 6
        elif "-" in span:
            start, end = span.split("-", 1)
            first, last = _cron_day(start), _cron_day(end)
        else:
            first = _cron_day(span)
            last = 6 if step_text else first  # "a/n" = od a do końca tygodnia
        if first <= last:
            sequence = list(range(first, last + 1))
        else:  # zakres przez koniec tygodnia, np. sat-sun
            sequence = list(range(first, 7)) + list(range(0, last + 1))
        days.update(value % 7 for value in sequence[::step])
    if len(days) == 7:
        return "*"
    return ",".join(_CRON_DAYS[value] for value in sorted(days))


def _cron_day(token: str) -> int:
    if token in _CRON_DAYS:
        return _CRON_DAYS.index(token)
    if token.isascii() and token.isdigit() and 0 <= int(token) <= 7:
        return int(token)
    raise ValueError(f"nieprawidłowy dzień tygodnia {token!r}")
