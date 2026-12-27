"""Reading the till's end-of-day report (CSV) and turning it into a draft entry."""

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy.orm import Session

from app import dates
from app.models import DRAFT, IN, SALES_REPORT, Attachment, Entry, EntryEvent, EntryLine, User
from app.money import MoneyError, format_pesos, parse_pesos
from app.services.categories import Suggester
from app.services.files import FileStore

MAX_BYTES = 2_000_000
KNOWN_SECTIONS = {"sales", "payment", "discount", "expense", "item"}


class ReportError(ValueError):
    """The file is not a sales report. Message is safe to show to the user."""


@dataclass
class ReportRow:
    name: str
    count: str
    amount: int


@dataclass
class SalesReport:
    store: str
    day: date
    items: list[ReportRow]
    payments: list[ReportRow]
    gross: int | None = None
    discount: int | None = None
    net: int | None = None
    receipts: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(item.amount for item in self.items)

    def paid(self) -> tuple[int, int, int]:
        cash = gcash = other = 0
        for row in self.payments:
            name = row.name.casefold()
            if name == "cash":
                cash += row.amount
            elif "gcash" in name:
                gcash += row.amount
            else:
                other += row.amount
        return cash, gcash, other


def _decode(content: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16", "cp1252"):
        if encoding == "utf-16" and not content.startswith((b"\xff\xfe", b"\xfe\xff")):
            continue
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ReportError("This file could not be read. Export the report from the till again.")


def _blocks(text: str) -> list[list[list[str]]]:
    """Split the file at its blank rows. Cells are trimmed; empty end cells are dropped."""
    blocks: list[list[list[str]]] = [[]]
    for raw in csv.reader(io.StringIO(text)):
        row = [" ".join(cell.split()) for cell in raw]
        while row and not row[-1]:
            row.pop()
        if row:
            blocks[-1].append(row)
        elif blocks[-1]:
            blocks.append([])
    return [block for block in blocks if block]


def _amount(cell: str, where: str) -> int:
    try:
        return parse_pesos(cell)
    except MoneyError as exc:
        raise ReportError(f"The amount for “{where}” is not a number: “{cell}”.") from exc


def _table(block: list[list[str]]) -> tuple[list[ReportRow], ReportRow | None]:
    """Rows of `name, count, amount`, with the closing Total row kept apart."""
    rows: list[ReportRow] = []
    total = None
    for row in block[1:]:
        if len(row) < 3:
            continue
        parsed = ReportRow(row[0], row[1], _amount(row[2], row[0]))
        if parsed.name.casefold() == "total":
            total = parsed
        else:
            rows.append(parsed)
    return rows, total


def _header_day(header: list[list[str]], label: str) -> date | None:
    for row in header:
        match = re.match(rf"(?i){label}\s*:\s*(\d{{4}}-\d{{2}}-\d{{2}})", row[0])
        if match:
            return dates.parse_date(match.group(1))
    return None


def parse(content: bytes) -> SalesReport:
    blocks = _blocks(_decode(content))
    sections: dict[str, list[list[str]]] = {}
    warnings: list[str] = []
    for block in blocks[1:]:
        name = block[0][0]
        if name.casefold() in KNOWN_SECTIONS:
            sections[name.casefold()] = block
        elif any(len(row) >= 3 for row in block):
            warnings.append(
                f"The report has a part the app does not know, “{name}”. It was left out."
            )
    if not blocks or "item" not in sections:
        raise ReportError(
            "This does not look like the till's daily report. "
            "Export the “Company Report” as a CSV file and try again."
        )

    header = blocks[0]
    start, end = _header_day(header, "From"), _header_day(header, "To")
    if start is None:
        warnings.append("The report has no date on it. Check the date below.")
    elif end and end != start:
        warnings.append(
            f"This report covers {dates.short_day(start)} to {dates.short_day(end)}. "
            f"It will all be recorded on {dates.short_day(start)}."
        )

    items, items_total = _table(sections["item"])
    items = [item for item in items if item.amount]
    if not items:
        raise ReportError("This report has no sales on it.")
    payments, _ = _table(sections.get("payment", [["Payment"]]))
    report = SalesReport(
        store=header[0][0],
        day=start or dates.today(),
        items=items,
        payments=payments,
        warnings=warnings,
    )

    for row in sections.get("sales", [])[1:]:
        label = row[0].casefold()
        if len(row) < 3:
            continue
        if label == "sales":
            report.gross = _amount(row[2], row[0])
        elif "discount" in label:
            report.discount = _amount(row[2], row[0])
        elif label == "net sales":
            report.net = _amount(row[2], row[0])
        elif label == "count":
            report.receipts = row[2]

    if items_total and items_total.amount != report.total:
        warnings.append(
            f"The items add up to {format_pesos(report.total)}, but the report's own total "
            f"is {format_pesos(items_total.amount)}."
        )
    if report.net is not None and report.net != report.total:
        warnings.append(
            f"The items add up to {format_pesos(report.total)}, but net sales is "
            f"{format_pesos(report.net)}."
        )
    paid = sum(row.amount for row in payments)
    if paid != report.total:
        warnings.append(
            f"The payments add up to {format_pesos(paid)}, but the items add up to "
            f"{format_pesos(report.total)}. Correct how it was paid before saving."
        )
    listed = [row for row in sections.get("expense", [])[1:] if len(row) >= 2]
    if listed:
        names = ", ".join(row[0] for row in listed if row[0].casefold() != "total")
        warnings.append(
            f"The report also lists expenses ({names}). They are not included here. "
            "Add them as money out."
        )
    return report


def import_report(
    session: Session, files: FileStore, user: User, filename: str, content: bytes
) -> Entry:
    """Make a draft from the file. Nothing counts until someone confirms it."""
    if len(content) > MAX_BYTES:
        raise ReportError("This file is too big to be a daily report.")
    report = parse(content)
    suggester = Suggester(session, IN)
    cash, gcash, other = report.paid()
    entry = Entry(
        kind=IN,
        status=DRAFT,
        source=SALES_REPORT,
        business_date=report.day,
        party=report.store[:120],
        total=report.total,
        paid_cash=max(cash, 0),
        paid_gcash=max(gcash, 0),
        paid_other=max(other, 0),
        printed_total=report.net,
        warnings=report.warnings,
        raw={
            "gross": report.gross,
            "discount": report.discount,
            "receipts": report.receipts,
        },
        created_by_id=user.id,
        lines=[
            EntryLine(
                position=index,
                description=item.name[:200],
                quantity=item.count[:20],
                amount=item.amount,
                category_id=suggester.suggest(item.name),
            )
            for index, item in enumerate(report.items)
        ],
    )
    stored = files.save(content, ".csv")
    entry.attachments.append(
        Attachment(
            kind="report",
            original_name=filename[:200] or "report.csv",
            stored_name=stored.name,
            content_type="text/csv",
            sha256=stored.sha256,
        )
    )
    entry.events.append(EntryEvent(user_id=user.id, text="Imported the sales report"))
    session.add(entry)
    session.commit()
    return entry
