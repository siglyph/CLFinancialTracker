"""Saving, confirming, changing and voiding entries.

Every rule about what may enter the books lives here.
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.exc import StaleDataError

from app import dates
from app.models import (
    CONFIRMED,
    DRAFT,
    MANUAL,
    SALES_REPORT,
    SCAN_READING,
    VOID,
    Attachment,
    Category,
    Entry,
    EntryEvent,
    EntryLine,
    User,
)
from app.money import MAX_CENTAVOS, format_pesos
from app.services import categories


class EntryError(ValueError):
    """The entry cannot be saved. `messages` are safe to show to the user."""

    def __init__(self, *messages: str) -> None:
        super().__init__(" ".join(messages))
        self.messages = list(messages)


class EntryConflict(EntryError):
    """Someone else changed the entry first."""

    def __init__(self) -> None:
        super().__init__(
            "Someone else changed this entry while you had it open. "
            "Here is the latest version; make your change again."
        )


@dataclass
class LineInput:
    description: str
    amount: int
    category_id: int | None = None
    quantity: str = ""
    uncertain: bool = False


@dataclass
class EntryInput:
    business_date: date
    lines: list[LineInput]
    party: str = ""
    note: str = ""
    paid_cash: int = 0
    paid_gcash: int = 0
    paid_other: int = 0
    printed_total: int | None = None
    accept_mismatch: bool = False

    @property
    def total(self) -> int:
        return sum(line.amount for line in self.lines)


@dataclass
class Filters:
    text: str = ""
    kind: str = ""
    category_id: int | None = None
    start: date | None = None
    end: date | None = None
    status: str = CONFIRMED
    page: int = 1
    page_size: int = field(default=50)


def _log(entry: Entry, user: User | None, text: str) -> None:
    entry.events.append(EntryEvent(user_id=user.id if user else None, text=text))


@contextmanager
def _saving(session: Session) -> Iterator[None]:
    """Make changes and save them, unless someone saved a newer version a moment ago."""
    try:
        yield
        session.commit()
    except StaleDataError as exc:
        session.rollback()
        raise EntryConflict() from exc


def _check_version(entry: Entry, version: int | None) -> None:
    if version is not None and entry.version != version:
        raise EntryConflict()


def _allowed_categories(session: Session, kind: str, entry: Entry | None) -> set[int]:
    keep = [line.category_id for line in entry.lines] if entry else []
    return {choice.id for choice in categories.choices(session, kind, keep)}


def _check(
    session: Session, kind: str, data: EntryInput, entry: Entry | None, *, complete: bool
) -> None:
    """Raise if the data breaks a rule. Drafts (`complete=False`) may be unfinished."""
    problems: list[str] = []
    allowed = _allowed_categories(session, kind, entry)
    if any(line.category_id is not None and line.category_id not in allowed for line in data.lines):
        problems.append("One of the categories is no longer available. Choose another.")
    if data.business_date > dates.today():
        problems.append("The date is in the future. Check it.")
    if min(data.paid_cash, data.paid_gcash, data.paid_other) < 0:
        problems.append("A payment cannot be less than zero.")
    if abs(data.total) > MAX_CENTAVOS:
        problems.append("The total is too large. Check the amounts.")

    if complete:
        if not data.lines:
            problems.append("Add at least one item with an amount.")
        elif data.total <= 0:
            problems.append("The total must be more than zero.")
        if any(line.amount == 0 for line in data.lines):
            problems.append("One of the items has no amount.")
        missing = sum(1 for line in data.lines if line.category_id is None)
        if missing:
            problems.append(
                "Choose a category for every item. "
                + ("1 is missing one." if missing == 1 else f"{missing} are missing one.")
            )
        paid = data.paid_cash + data.paid_gcash + data.paid_other
        if data.total > 0 and paid != data.total:
            problems.append(
                f"Cash, GCash and bank add up to {format_pesos(paid)}, "
                f"but the total is {format_pesos(data.total)}."
            )
        if (
            data.printed_total is not None
            and data.printed_total != data.total
            and not data.accept_mismatch
        ):
            gap = data.total - data.printed_total
            problems.append(
                f"The items add up to {format_pesos(data.total)}, but the paper says "
                f"{format_pesos(data.printed_total)}. That is {format_pesos(abs(gap))} too "
                f"{'much' if gap > 0 else 'little'}. Fix the items, or tick “Save it anyway”."
            )
    if problems:
        raise EntryError(*problems)


def _apply(entry: Entry, data: EntryInput) -> None:
    entry.business_date = data.business_date
    entry.party = data.party.strip()[:120]
    entry.note = data.note.strip()[:2000]
    entry.paid_cash = data.paid_cash
    entry.paid_gcash = data.paid_gcash
    entry.paid_other = data.paid_other
    entry.printed_total = data.printed_total
    entry.total = data.total
    entry.lines = [
        EntryLine(
            position=index,
            description=line.description.strip()[:200],
            quantity=line.quantity.strip()[:20],
            amount=line.amount,
            category_id=line.category_id,
            uncertain=line.uncertain,
        )
        for index, line in enumerate(data.lines)
    ]


def _describe_changes(entry: Entry, data: EntryInput) -> str:
    changes: list[str] = []
    if entry.total != data.total:
        changes.append(f"total from {format_pesos(entry.total)} to {format_pesos(data.total)}")
    if entry.business_date != data.business_date:
        changes.append(f"date from {entry.business_date} to {data.business_date}")
    if entry.party != data.party.strip():
        changes.append(f"name from “{entry.party}” to “{data.party.strip()}”")
    before = (entry.paid_cash, entry.paid_gcash, entry.paid_other)
    if entry.total == data.total and before != (data.paid_cash, data.paid_gcash, data.paid_other):
        changes.append("how it was paid")
    old = [(ln.description, ln.quantity, ln.amount, ln.category_id) for ln in entry.lines]
    new = [(ln.description, ln.quantity, ln.amount, ln.category_id) for ln in data.lines]
    if old != new:
        changes.append("items")
    if entry.note != data.note.strip():
        changes.append("note")
    return "Changed " + ", ".join(changes) if changes else ""


def _remember_categories(session: Session, entry: Entry) -> None:
    if entry.source == MANUAL:
        return
    categories.remember(
        session,
        entry.kind,
        [
            (line.description, line.category_id)
            for line in entry.lines
            if line.category_id is not None and line.amount > 0
        ],
    )


def _saved_with(session: Session, token: str | None) -> Entry | None:
    return session.scalar(select(Entry).where(Entry.client_token == token)) if token else None


def create_manual(
    session: Session, user: User, kind: str, data: EntryInput, token: str | None
) -> Entry:
    """Save a typed entry. The same token twice returns the first entry."""
    already = _saved_with(session, token)
    if already:
        return already
    _check(session, kind, data, None, complete=True)
    entry = Entry(
        kind=kind,
        status=CONFIRMED,
        source=MANUAL,
        business_date=data.business_date,
        client_token=token or None,
        created_by_id=user.id,
        confirmed_at=dates.now_utc(),
    )
    _apply(entry, data)
    _log(entry, user, "Added")
    session.add(entry)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        already = _saved_with(session, token)
        if already is None:
            raise
        return already  # the same form arrived twice at the same instant
    return entry


def save_draft(
    session: Session, user: User, entry: Entry, data: EntryInput, version: int | None
) -> None:
    _check_version(entry, version)
    if entry.status != DRAFT:
        raise EntryError("This entry is already saved in the books.")
    _check(session, entry.kind, data, entry, complete=False)
    with _saving(session):
        _apply(entry, data)
        entry.version += 1


def other_reports_for_day(session: Session, entry: Entry, day: date) -> list[Entry]:
    """Confirmed sales reports for the same day, other than this one."""
    if entry.source != SALES_REPORT:
        return []
    return list(
        session.scalars(
            select(Entry).where(
                Entry.source == SALES_REPORT,
                Entry.status == CONFIRMED,
                Entry.business_date == day,
                Entry.id != entry.id,
            )
        )
    )


def confirm(
    session: Session,
    user: User,
    entry: Entry,
    data: EntryInput,
    version: int | None,
    *,
    same_day: str = "",
) -> None:
    """Move a draft into the books.

    `same_day` answers what to do with a sales report already saved for that day:
    "replace" it or "keep" both. It has to be chosen, because the date can be changed
    on the form after the question was first shown.
    """
    if entry.status == CONFIRMED and version is not None and entry.version == version + 1:
        return  # a second tap on the same button
    _check_version(entry, version)
    if entry.status != DRAFT:
        raise EntryError("This entry is not waiting to be checked.")
    if entry.scan_state == SCAN_READING:
        raise EntryError("The receipt is still being read. Wait a moment.")
    _check(session, entry.kind, data, entry, complete=True)
    others = other_reports_for_day(session, entry, data.business_date)
    if others and same_day not in ("replace", "keep"):
        raise EntryError(
            f"There is already a sales report for {dates.long_day(data.business_date)}. "
            "Choose below whether to use this one instead or keep both."
        )
    with _saving(session):
        if same_day == "replace":
            for other in others:
                other.status = VOID
                other.version += 1
                _log(other, user, f"Replaced by the newer report, No. {entry.id}")
        _apply(entry, data)
        entry.status = CONFIRMED
        entry.confirmed_at = dates.now_utc()
        entry.version += 1
        _remember_categories(session, entry)
        _log(entry, user, "Checked and saved")


def edit(session: Session, user: User, entry: Entry, data: EntryInput, version: int | None) -> None:
    """Change an entry that is already in the books."""
    _check_version(entry, version)
    if entry.status != CONFIRMED:
        raise EntryError("Only entries in the books can be changed. Bring this one back first.")
    _check(session, entry.kind, data, entry, complete=True)
    clash = data.business_date != entry.business_date and other_reports_for_day(
        session, entry, data.business_date
    )
    if clash:
        raise EntryError(
            f"There is already a sales report for {dates.long_day(data.business_date)}. "
            "Remove that one first."
        )
    summary = _describe_changes(entry, data)
    if not summary:
        return
    with _saving(session):
        _apply(entry, data)
        entry.version += 1
        _remember_categories(session, entry)
        _log(entry, user, summary)


def void(session: Session, user: User, entry: Entry) -> None:
    if entry.status == VOID:
        return
    with _saving(session):
        _log(entry, user, "Removed" if entry.status == CONFIRMED else "Discarded")
        entry.status = VOID
        entry.version += 1


def restore(session: Session, user: User, entry: Entry) -> None:
    """Bring back a removed entry: to the books if it was there, else as a draft."""
    if entry.status != VOID:
        return
    if entry.confirmed_at and other_reports_for_day(session, entry, entry.business_date):
        raise EntryError(
            f"There is already a sales report for {dates.long_day(entry.business_date)}. "
            "Remove that one before bringing this back."
        )
    with _saving(session):
        entry.status = CONFIRMED if entry.confirmed_at else DRAFT
        entry.version += 1
        _log(entry, user, "Brought back")


# --- finding ----------------------------------------------------------------


def drafts(session: Session) -> list[Entry]:
    return list(
        session.scalars(
            select(Entry).where(Entry.status == DRAFT).order_by(Entry.business_date, Entry.id)
        )
    )


def draft_count(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(Entry).where(Entry.status == DRAFT)) or 0


def possible_duplicates(session: Session, entry: Entry) -> list[Entry]:
    """Entries that may be the same purchase: same photo, or same day and total."""
    hashes = [attachment.sha256 for attachment in entry.attachments]
    same_file = select(Attachment.entry_id).where(Attachment.sha256.in_(hashes))
    same_amount = (
        (Entry.kind == entry.kind)
        & (Entry.business_date == entry.business_date)
        & (Entry.total == entry.total)
        & (Entry.total > 0)
    )
    return list(
        session.scalars(
            select(Entry)
            .where(
                Entry.id != entry.id,
                Entry.status != VOID,
                or_(Entry.id.in_(same_file), same_amount) if hashes else same_amount,
            )
            .order_by(Entry.id)
        )
    )


def search(session: Session, filters: Filters) -> tuple[Sequence[Entry], int, int, int]:
    """One page of entries, plus how many matched and the money in and out they come to.

    With a category filter, the money counts only the matching lines.
    """
    where = [Entry.status == filters.status]
    if filters.kind:
        where.append(Entry.kind == filters.kind)
    if filters.start:
        where.append(Entry.business_date >= filters.start)
    if filters.end:
        where.append(Entry.business_date <= filters.end)
    if filters.text:
        escaped = filters.text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{escaped}%"
        where.append(
            or_(
                Entry.party.ilike(like, escape="\\"),
                Entry.note.ilike(like, escape="\\"),
                Entry.lines.any(EntryLine.description.ilike(like, escape="\\")),
            )
        )
    line_filter = None
    if filters.category_id:
        ids = select(Category.id).where(
            or_(Category.id == filters.category_id, Category.parent_id == filters.category_id)
        )
        line_filter = EntryLine.category_id.in_(ids)
        where.append(Entry.lines.any(line_filter))

    if line_filter is None:
        sums = select(Entry.kind, func.sum(Entry.total)).where(*where).group_by(Entry.kind)
    else:
        sums = (
            select(Entry.kind, func.sum(EntryLine.amount))
            .join(EntryLine.entry)
            .where(*where, line_filter)
            .group_by(Entry.kind)
        )
    totals = {kind: amount for kind, amount in session.execute(sums)}
    count = session.scalar(select(func.count()).select_from(Entry).where(*where)) or 0
    rows = session.scalars(
        select(Entry)
        .where(*where)
        .options(selectinload(Entry.lines).selectinload(EntryLine.category))
        .order_by(Entry.business_date.desc(), Entry.id.desc())
        .limit(filters.page_size)
        .offset((filters.page - 1) * filters.page_size)
    ).all()
    return rows, count, totals.get("in", 0), totals.get("out", 0)
