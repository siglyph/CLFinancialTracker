"""The entry form: what the user typed, what is wrong with it, and what it means.

Keeps the raw text so a page can be shown again exactly as it was filled in.
"""

from dataclasses import dataclass, field

from starlette.datastructures import FormData

from app import dates
from app.models import RECEIPT, SALES_REPORT, Entry
from app.money import MoneyError, format_plain, parse_pesos
from app.services.entries import EntryInput, LineInput

MAX_LINES = 1000
METHODS = {"cash": "Cash", "gcash": "GCash", "other": "Bank or card", "split": "More than one"}


@dataclass
class LineRow:
    item: str = ""
    quantity: str = ""
    amount: str = ""
    category_id: int | None = None
    uncertain: bool = False
    error: str = ""

    @property
    def blank(self) -> bool:
        return not (self.item or self.quantity or self.amount or self.category_id)


@dataclass
class EntryForm:
    date: str = ""
    party: str = ""
    note: str = ""
    method: str = "cash"
    paid_cash: str = ""
    paid_gcash: str = ""
    paid_other: str = ""
    printed_total: str = ""
    accept_mismatch: bool = False
    rows: list[LineRow] = field(default_factory=lambda: [LineRow()])
    version: int | None = None
    token: str = ""
    problems: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_entry(cls, entry: Entry) -> "EntryForm":
        paid = {"cash": entry.paid_cash, "gcash": entry.paid_gcash, "other": entry.paid_other}
        used = [name for name, amount in paid.items() if amount]
        single = len(used) <= 1 and sum(paid.values()) == max(entry.total, 0)
        method = (used[0] if used else "cash") if single else "split"
        return cls(
            date=entry.business_date.isoformat(),
            party=entry.party,
            note=entry.note,
            method=method,
            paid_cash=format_plain(entry.paid_cash) if entry.paid_cash else "",
            paid_gcash=format_plain(entry.paid_gcash) if entry.paid_gcash else "",
            paid_other=format_plain(entry.paid_other) if entry.paid_other else "",
            printed_total=(
                format_plain(entry.printed_total) if entry.printed_total is not None else ""
            ),
            # Saved once already with a difference: do not ask again.
            accept_mismatch=entry.confirmed_at is not None
            and entry.printed_total is not None
            and entry.printed_total != entry.total,
            rows=[
                LineRow(
                    line.description,
                    line.quantity,
                    format_plain(line.amount) if line.amount else "",
                    line.category_id,
                    line.uncertain,
                )
                for line in entry.lines
            ]
            or [LineRow()],
            version=entry.version,
        )

    @classmethod
    def from_request(cls, data: FormData) -> "EntryForm":
        def text(name: str) -> str:
            value = data.get(name, "")
            return value.strip() if isinstance(value, str) else ""

        def column(name: str) -> list[str]:
            return [value.strip() for value in data.getlist(name) if isinstance(value, str)]

        items, quantities = column("item"), column("quantity")
        amounts, categories = column("amount"), column("category")
        uncertain = column("uncertain")
        count = max(len(items), len(amounts))

        def cell(values: list[str], index: int) -> str:
            return values[index] if index < len(values) else ""

        rows = [
            LineRow(
                cell(items, index),
                cell(quantities, index),
                cell(amounts, index),
                int(cell(categories, index)) if cell(categories, index).isdecimal() else None,
                cell(uncertain, index) == "1",
            )
            for index in range(count)
        ]
        rows = [row for row in rows if not row.blank] or [LineRow()]
        method = text("method")
        version = text("version")
        return cls(
            date=text("date"),
            party=text("party"),
            note=text("note"),
            method=method if method in METHODS else "cash",
            paid_cash=text("paid_cash"),
            paid_gcash=text("paid_gcash"),
            paid_other=text("paid_other"),
            printed_total=text("printed_total"),
            accept_mismatch=text("accept_mismatch") == "1",
            rows=rows,
            version=int(version) if version.isdecimal() else None,
            token=text("token")[:40],
        )

    def _money(self, name: str, *, blank: int | None) -> int | None:
        raw = getattr(self, name)
        if not raw:
            return blank
        try:
            return parse_pesos(raw)
        except MoneyError as exc:
            self.errors[name] = str(exc)
            return blank

    def read(self) -> EntryInput | None:
        """What the form says, or None if some of it cannot be understood."""
        day = dates.parse_date(self.date)
        if day is None:
            self.errors["date"] = "Choose the date."
        lines: list[LineInput] = []
        bad_rows = 0
        for row in self.rows:
            if row.blank:
                continue
            amount = 0
            if row.amount:
                try:
                    amount = parse_pesos(row.amount)
                except MoneyError as exc:
                    row.error = str(exc)
                    bad_rows += 1
            lines.append(LineInput(row.item, amount, row.category_id, row.quantity, row.uncertain))
        printed = self._money("printed_total", blank=None)
        total = sum(line.amount for line in lines)
        if self.method == "split":
            paid = {
                name: self._money(name, blank=0) or 0
                for name in ("paid_cash", "paid_gcash", "paid_other")
            }
        else:
            paid = {"paid_cash": 0, "paid_gcash": 0, "paid_other": 0}
            paid[f"paid_{self.method}"] = max(total, 0)
        if self.errors or bad_rows or day is None:
            self.problems = ["Some of this could not be read. Look for the red notes below."]
            return None
        return EntryInput(
            business_date=day,
            lines=lines,
            party=self.party,
            note=self.note,
            printed_total=printed,
            accept_mismatch=self.accept_mismatch,
            **paid,
        )


def has_paper(entry: Entry | None) -> bool:
    """Entries that came from a receipt or report carry the total printed on it."""
    return entry is not None and entry.source in (RECEIPT, SALES_REPORT)
