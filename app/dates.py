"""Business dates are always Manila dates, whatever clock the server runs on."""

import calendar
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

MANILA = ZoneInfo("Asia/Manila")
EARLIEST = date(2000, 1, 1)


def now_utc() -> datetime:
    return datetime.now(UTC)


def today() -> date:
    return now_utc().astimezone(MANILA).date()


def parse_date(text: str | None) -> date | None:
    try:
        value = date.fromisoformat((text or "").strip())
    except ValueError:
        return None
    return value if EARLIEST <= value <= date(2100, 1, 1) else None


def parse_month(text: str) -> date | None:
    """'2026-06' to the first of that month."""
    return parse_date(f"{text}-01") if len(text) == 7 else None


def month_end(first: date) -> date:
    return first.replace(day=calendar.monthrange(first.year, first.month)[1])


def add_months(first: date, count: int) -> date:
    index = first.year * 12 + first.month - 1 + count
    return date(index // 12, index % 12 + 1, 1)


def days_between(start: date, end: date) -> list[date]:
    return [start + timedelta(days=n) for n in range((end - start).days + 1)]


def long_day(value: date) -> str:
    return f"{value:%A}, {value:%B} {value.day}, {value.year}"


def plain_day(value: date) -> str:
    return f"{value:%B} {value.day}, {value.year}"


def short_day(value: date) -> str:
    return f"{value:%a}, {value:%b} {value.day}"


def in_manila(value: datetime) -> str:
    local = value.astimezone(MANILA)
    hour = local.hour % 12 or 12
    return f"{local:%b} {local.day}, {local.year}, {hour}:{local:%M} {local:%p}"
