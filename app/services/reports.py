"""Totals for a day, a month and a year. Only confirmed entries are counted."""

import csv
import io
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import extract, func, select
from sqlalchemy.orm import Session, selectinload

from app import dates
from app.models import (
    CONFIRMED,
    IN,
    MANUAL,
    OUT,
    RECEIPT,
    SALES_REPORT,
    Category,
    Entry,
    EntryLine,
)
from app.services import cash

SOURCE_NAMES = {MANUAL: "Typed in", RECEIPT: "Receipt photo", SALES_REPORT: "Sales report"}


@dataclass
class Totals:
    money_in: int = 0
    money_out: int = 0

    @property
    def left(self) -> int:
        return self.money_in - self.money_out

    def add(self, kind: str, amount: int) -> None:
        if kind == IN:
            self.money_in += amount
        else:
            self.money_out += amount


@dataclass
class DayTotals(Totals):
    day: date = date.min
    entries: int = 0


@dataclass
class CategoryTotal:
    id: int
    name: str
    amount: int = 0
    before: int = 0
    children: list["CategoryTotal"] = field(default_factory=list)


@dataclass
class MonthReport:
    first: date
    last: date
    totals: Totals
    before: Totals
    before_label: str  # empty when there is nothing fair to compare with
    days: list[DayTotals]
    money_in: list[CategoryTotal]
    money_out: list[CategoryTotal]
    empty_days: list[date]
    drawer: list[tuple[date, int]]


@dataclass
class DayReport:
    day: date
    totals: Totals
    entries: list[Entry]


def day_report(session: Session, day: date) -> DayReport:
    entries = list(
        session.scalars(
            select(Entry)
            .where(Entry.status == CONFIRMED, Entry.business_date == day)
            .options(selectinload(Entry.lines).selectinload(EntryLine.category))
            .order_by(Entry.kind, Entry.id)
        )
    )
    totals = Totals()
    for entry in entries:
        totals.add(entry.kind, entry.total)
    return DayReport(day, totals, entries)


def _totals(session: Session, start: date, end: date) -> Totals:
    totals = Totals()
    rows = session.execute(
        select(Entry.kind, func.sum(Entry.total))
        .where(Entry.status == CONFIRMED, Entry.business_date.between(start, end))
        .group_by(Entry.kind)
    )
    for kind, amount in rows:
        totals.add(kind, amount)
    return totals


def _by_category(session: Session, start: date, end: date) -> dict[int, int]:
    rows = session.execute(
        select(EntryLine.category_id, func.sum(EntryLine.amount))
        .join(EntryLine.entry)
        .where(Entry.status == CONFIRMED, Entry.business_date.between(start, end))
        .group_by(EntryLine.category_id)
    )
    return {category_id: amount for category_id, amount in rows}


def _category_totals(
    session: Session, kind: str, now: dict[int, int], before: dict[int, int]
) -> list[CategoryTotal]:
    """Main categories with their subcategories added in, largest first."""
    result = []
    parents = session.scalars(
        select(Category)
        .where(Category.kind == kind, Category.parent_id.is_(None))
        .options(selectinload(Category.children))
        .order_by(Category.position, Category.id)
    )
    for parent in parents:
        children = [
            CategoryTotal(child.id, child.name, now.get(child.id, 0), before.get(child.id, 0))
            for child in parent.children
            if now.get(child.id) or before.get(child.id)
        ]
        own_now, own_before = now.get(parent.id, 0), before.get(parent.id, 0)
        row = CategoryTotal(
            parent.id,
            parent.name,
            own_now + sum(child.amount for child in children),
            own_before + sum(child.before for child in children),
        )
        if children and (own_now or own_before):
            # Booked straight to the main category: show it, so the parts add up.
            children.append(CategoryTotal(parent.id, "Not specified", own_now, own_before))
        row.children = sorted(children, key=lambda child: -child.amount)
        if row.amount or row.before:
            result.append(row)
    return sorted(result, key=lambda row: -row.amount)


def month_report(session: Session, first: date) -> MonthReport:
    today = dates.today()
    last = dates.month_end(first)
    before_first = dates.add_months(first, -1)
    before_last = dates.month_end(before_first)
    in_progress = first <= today < last
    if in_progress:
        # Compare the same number of days, or a new month always looks bad.
        before_last = min(before_last, before_first.replace(day=min(today.day, before_last.day)))
    label = f"{before_first:%B}"
    if in_progress:
        label = f"{before_first:%b} 1–{before_last.day}"
    started = session.scalar(select(func.min(Entry.business_date)).where(Entry.status == CONFIRMED))
    if started is None or started > before_first.replace(day=7):
        label = ""  # the books began part-way through that month

    by_day = {day: DayTotals(day=day) for day in dates.days_between(first, last)}
    rows = session.execute(
        select(Entry.business_date, Entry.kind, func.sum(Entry.total), func.count())
        .where(Entry.status == CONFIRMED, Entry.business_date.between(first, last))
        .group_by(Entry.business_date, Entry.kind)
    )
    totals = Totals()
    for day, kind, amount, count in rows:
        by_day[day].add(kind, amount)
        by_day[day].entries += count
        totals.add(kind, amount)

    # Days with nothing recorded, but only once the books have started, and not
    # today, which is not over yet.
    empty = [
        day
        for day, row in by_day.items()
        if row.entries == 0 and started is not None and started < day < today
    ]

    now, before = (
        _by_category(session, first, last),
        _by_category(session, before_first, before_last),
    )
    return MonthReport(
        first=first,
        last=last,
        totals=totals,
        before=_totals(session, before_first, before_last),
        before_label=label,
        days=list(by_day.values()),
        money_in=_category_totals(session, IN, now, before),
        money_out=_category_totals(session, OUT, now, before),
        empty_days=empty,
        drawer=cash.differences(session, first, last),
    )


def year_report(session: Session, year: int) -> list[tuple[date, Totals]]:
    months: dict[int, Totals] = defaultdict(Totals)
    rows = session.execute(
        select(extract("month", Entry.business_date), Entry.kind, func.sum(Entry.total))
        .where(
            Entry.status == CONFIRMED,
            Entry.business_date.between(date(year, 1, 1), date(year, 12, 31)),
        )
        .group_by(extract("month", Entry.business_date), Entry.kind)
    )
    for month, kind, amount in rows:
        months[int(month)].add(kind, amount)
    return [(date(year, month, 1), months[month]) for month in range(1, 13)]


def _cell(text: str) -> str:
    """Stop a spreadsheet from running text that starts like a formula."""
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _number(centavos: int) -> str:
    sign = "-" if centavos < 0 else ""
    return f"{sign}{abs(centavos) // 100}.{abs(centavos) % 100:02d}"


def export_csv(session: Session, start: date, end: date) -> bytes:
    """One row per item, ready for Excel or Google Sheets."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "Date",
            "Entry no.",
            "Main category",
            "Category",
            "Item",
            "Quantity",
            "Money in",
            "Money out",
            "Shop or customer",
            "Where it came from",
            "Note",
        ]
    )
    entries = session.scalars(
        select(Entry)
        .where(Entry.status == CONFIRMED, Entry.business_date.between(start, end))
        .options(
            selectinload(Entry.lines).selectinload(EntryLine.category).selectinload(Category.parent)
        )
        .order_by(Entry.business_date, Entry.id)
    )
    for entry in entries:
        for line in entry.lines:
            category = line.category
            parent = category.parent if category else None
            writer.writerow(
                [
                    entry.business_date.isoformat(),
                    entry.id,
                    _cell(parent.name if parent else (category.name if category else "")),
                    _cell(category.name if category and parent else ""),
                    _cell(line.description),
                    _cell(line.quantity),
                    _number(line.amount) if entry.kind == IN else "",
                    _number(line.amount) if entry.kind == OUT else "",
                    _cell(entry.party),
                    SOURCE_NAMES[entry.source],
                    _cell(entry.note),
                ]
            )
    return buffer.getvalue().encode("utf-8-sig")  # the mark makes Excel read ñ and ₱
