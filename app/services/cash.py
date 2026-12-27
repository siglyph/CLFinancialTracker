"""The daily drawer count: what should be there against what is."""

from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import dates
from app.models import CONFIRMED, IN, CashCount, Entry, User


class CashError(ValueError):
    """Message is safe to show to the user."""


@dataclass
class DrawerDay:
    day: date
    cash_in: int
    cash_out: int
    opening: int
    taken_out: int
    count: CashCount | None
    previous: CashCount | None  # where the suggested opening amount came from

    @property
    def expected(self) -> int:
        return self.opening + self.cash_in - self.cash_out - self.taken_out

    @property
    def difference(self) -> int | None:
        """Positive: more cash than the records explain. Negative: some is missing."""
        return self.count.counted - self.expected if self.count else None


def _cash_moved(session: Session, day: date) -> tuple[int, int]:
    rows = session.execute(
        select(Entry.kind, func.sum(Entry.paid_cash))
        .where(Entry.status == CONFIRMED, Entry.business_date == day)
        .group_by(Entry.kind)
    )
    sums = {kind: amount for kind, amount in rows}
    return sums.get("in", 0), sums.get("out", 0)


def drawer(session: Session, day: date) -> DrawerDay:
    cash_in, cash_out = _cash_moved(session, day)
    count = session.get(CashCount, day)
    previous = session.scalar(
        select(CashCount)
        .where(CashCount.business_date < day)
        .order_by(CashCount.business_date.desc())
        .limit(1)
    )
    if count:
        opening, taken_out = count.opening, count.taken_out
    else:
        opening, taken_out = (previous.counted if previous else 0), 0
    return DrawerDay(day, cash_in, cash_out, opening, taken_out, count, previous)


def save_count(
    session: Session, user: User, day: date, opening: int, taken_out: int, counted: int, note: str
) -> DrawerDay:
    if day > dates.today():
        raise CashError("That day has not happened yet.")
    if min(opening, taken_out, counted) < 0:
        raise CashError("Cash amounts cannot be less than zero.")
    count = session.get(CashCount, day)
    if count is None:
        count = CashCount(business_date=day)
        session.add(count)
    count.opening, count.taken_out, count.counted = opening, taken_out, counted
    count.note = note.strip()[:1000]
    count.counted_by_id = user.id
    session.commit()
    return drawer(session, day)


def differences(session: Session, start: date, end: date) -> list[tuple[date, int]]:
    """Counted days in the range where the drawer was over or short.

    Worked out from the entries as they are now, so correcting an entry
    corrects the difference too.
    """
    counts = session.scalars(
        select(CashCount)
        .where(CashCount.business_date.between(start, end))
        .order_by(CashCount.business_date)
    ).all()
    moved: dict[date, int] = {}
    rows = session.execute(
        select(Entry.business_date, Entry.kind, func.sum(Entry.paid_cash))
        .where(Entry.status == CONFIRMED, Entry.business_date.between(start, end))
        .group_by(Entry.business_date, Entry.kind)
    )
    for day, kind, amount in rows:
        moved[day] = moved.get(day, 0) + (amount if kind == IN else -amount)
    result = []
    for count in counts:
        expected = count.opening + moved.get(count.business_date, 0) - count.taken_out
        if count.counted != expected:
            result.append((count.business_date, count.counted - expected))
    return result
