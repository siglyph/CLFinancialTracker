from datetime import date

import pytest

from app.models import CONFIRMED, VOID, Category
from app.services import entries, sales_report
from app.services.entries import EntryError, EntryInput, LineInput
from app.services.sales_report import ReportError
from tests.conftest import SAMPLE


def as_input(entry, **changes):
    values = dict(
        business_date=entry.business_date,
        lines=[
            LineInput(line.description, line.amount, line.category_id, line.quantity)
            for line in entry.lines
        ],
        party=entry.party,
        paid_cash=entry.paid_cash,
        paid_gcash=entry.paid_gcash,
        paid_other=entry.paid_other,
        printed_total=entry.printed_total,
    )
    return EntryInput(**{**values, **changes})


def imported(session, files, user, content=None):
    content = content or SAMPLE.read_bytes()
    return sales_report.import_report(session, files, user, "Report.csv", content)


def test_reads_the_real_report():
    report = sales_report.parse(SAMPLE.read_bytes())
    assert report.store == "Lucky Store"
    assert report.day == date(2026, 6, 19)
    assert len(report.items) == 22
    assert report.total == 46_636_00
    assert (report.gross, report.discount, report.net) == (46_780_00, 144_00, 46_636_00)
    assert report.paid() == (45_916_00, 720_00, 0)
    assert report.receipts == "49"
    assert report.warnings == []


def test_uses_the_tills_amount_not_count_times_price():
    report = sales_report.parse(SAMPLE.read_bytes())
    adults = next(item for item in report.items if item.name == "Evening: Adult 180")
    assert adults.count == "141"
    assert adults.amount == 25_236_00  # 141 at 180 would be 25,380


def test_first_import_already_finds_every_category(session, files, user):
    entry = imported(session, files, user)
    found = {line.description: session.get(Category, line.category_id) for line in entry.lines}
    names = {name: category.full_name for name, category in found.items()}
    assert names["Evening: Adult 180"] == "Entrance › Evening"
    assert names["Evening: Kid's 120"] == "Entrance › Evening"
    assert names["Morning: Adult 150"] == "Entrance › Morning"
    assert names["Kubo 10"] == "Rentals › Kubo"
    assert names["Tent 7"] == "Rentals › Tents"
    assert names["Table"] == "Rentals › Umbrellas and tables"
    assert names["Rent videoke"] == "Rentals › Videoke"
    assert names["SoftDrinks"] == "Resort Store"


def test_import_waits_for_a_person(session, files, user):
    entry = imported(session, files, user)
    assert entry.status == "draft"
    rows, count, money_in, _ = entries.search(session, entries.Filters())
    assert (list(rows), count, money_in) == ([], 0, 0)
    entries.confirm(session, user, entry, as_input(entry), entry.version)
    assert entries.search(session, entries.Filters())[2] == 46_636_00


def test_remembers_a_correction_even_after_a_price_change(session, files, user, category):
    entry = imported(session, files, user)
    data = as_input(entry)
    other = category("in", "Other income")
    for line in data.lines:
        if line.description == "Evening: Kid's 120":
            line.category_id = other
    entries.confirm(session, user, entry, data, entry.version)

    dearer = SAMPLE.read_bytes().replace(b"Kid's 120", b"Kid's 140").replace(b"-06-19", b"-06-20")
    again = imported(session, files, user, dearer)
    line = next(item for item in again.lines if item.description == "Evening: Kid's 140")
    assert line.category_id == other


def test_second_report_for_the_day_replaces_the_first(session, files, user):
    first = imported(session, files, user)
    entries.confirm(session, user, first, as_input(first), first.version)
    second = imported(session, files, user)
    assert entries.other_reports_for_day(session, second, second.business_date) == [first]
    with pytest.raises(EntryError, match="Choose below"):
        entries.confirm(session, user, second, as_input(second), second.version)
    assert first.status == CONFIRMED
    entries.confirm(session, user, second, as_input(second), second.version, same_day="replace")
    assert (first.status, second.status) == (VOID, CONFIRMED)
    assert entries.search(session, entries.Filters())[2] == 46_636_00
    with pytest.raises(EntryError, match="already a sales report"):
        entries.restore(session, user, first)


def test_can_keep_both_reports(session, files, user):
    first, second = imported(session, files, user), imported(session, files, user)
    entries.confirm(session, user, first, as_input(first), first.version)
    entries.confirm(session, user, second, as_input(second), second.version, same_day="keep")
    assert entries.search(session, entries.Filters())[2] == 2 * 46_636_00


@pytest.mark.parametrize(
    ("old", "new", "warning"),
    [
        (b'"Kubo 10","1","800"', b'"Kubo 10","1","900"', "items add up to ₱46,736"),
        (b'"Gcash","1","720"', b'"Gcash","1","700"', "payments add up to ₱46,616"),
        (b"To:2026-06-19", b"To:2026-06-21", "covers Fri, Jun 19 to Sun, Jun 21"),
        (b'"No Records"', b'"Ice","2","100"', "also lists expenses (Ice)"),
    ],
)
def test_points_out_what_does_not_add_up(old, new, warning):
    report = sales_report.parse(SAMPLE.read_bytes().replace(old, new))
    assert any(warning in text for text in report.warnings), report.warnings


def test_unknown_payment_and_section():
    content = (
        SAMPLE.read_bytes()
        .replace(b'"Gcash","1","720"', b'"Maya","1","720"')
        .replace(b'"Expense"', b'"Refund"\r\n"Tent","1","5"\r\n"",""\r\n"Expense"')
    )
    report = sales_report.parse(content)
    assert report.paid() == (45_916_00, 0, 720_00)
    assert any("does not know, “Refund”" in text for text in report.warnings)


@pytest.mark.parametrize(
    "content",
    [b"", b"hello", b"\x89PNG\r\n\x1a\n\x00\x01", b"a,b\n1,2\n", b'"Shop"\n"",""\n"Item"\n'],
)
def test_refuses_other_files(content):
    with pytest.raises(ReportError):
        sales_report.parse(content)


def test_refuses_an_unreadable_amount():
    with pytest.raises(ReportError, match="Kubo 10"):
        sales_report.parse(
            SAMPLE.read_bytes().replace(b'"Kubo 10","1","800"', b'"Kubo 10","1","x"')
        )
