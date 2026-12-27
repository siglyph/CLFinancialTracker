from datetime import date, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models import CONFIRMED, VOID, Entry
from app.services import cash, categories, entries, reports
from app.services.categories import CategoryError
from app.services.entries import EntryConflict, EntryError, EntryInput, Filters, LineInput
from tests.conftest import TODAY


@pytest.fixture
def add(session, user, category):
    def make(kind="out", pesos=100, day=TODAY, where=None, token=None, **extra):
        where = where or (("Food", "Employees") if kind == "out" else ("Other income",))
        amount = pesos * 100
        data = EntryInput(day, [LineInput("Rice", amount, category(kind, *where))], **extra)
        if not (data.paid_cash or data.paid_gcash or data.paid_other):
            data.paid_cash = amount
        return entries.create_manual(session, user, kind, data, token)

    return make


def test_saves_and_logs(session, add):
    entry = add(pesos=250, party="Puregold")
    assert (entry.status, entry.total, entry.paid_cash) == (CONFIRMED, 25000, 25000)
    assert [event.text for event in entry.events] == ["Added"]


def test_double_tap_saves_once(session, add):
    assert add(token="abc").id == add(token="abc").id
    assert len(session.scalars(select(Entry)).all()) == 1


def test_everything_wrong_is_reported_at_once(session, user):
    data = EntryInput(TODAY + timedelta(days=1), [LineInput("Rice", 5000)], paid_cash=4000)
    with pytest.raises(EntryError) as caught:
        entries.create_manual(session, user, "out", data, None)
    text = " ".join(caught.value.messages)
    assert "in the future" in text
    assert "Choose a category" in text
    assert "add up to ₱40, but the total is ₱50" in text


@pytest.mark.parametrize("amounts", [[], [0], [5000, -5000], [5000, -6000]])
def test_total_must_be_more_than_zero(session, user, category, amounts):
    food = category("out", "Food")
    data = EntryInput(TODAY, [LineInput("x", amount, food) for amount in amounts])
    with pytest.raises(EntryError):
        entries.create_manual(session, user, "out", data, None)


def test_discount_line_lowers_the_total(session, user, category):
    food = category("out", "Food")
    lines = [LineInput("Rice", 50000, food), LineInput("Senior discount", -5000, food)]
    entry = entries.create_manual(
        session, user, "out", EntryInput(TODAY, lines, paid_cash=45000), None
    )
    assert entry.total == 45000


def test_income_category_cannot_be_used_for_an_expense(session, user, category):
    data = EntryInput(TODAY, [LineInput("x", 100, category("in", "Entrance"))], paid_cash=100)
    with pytest.raises(EntryError, match="no longer available"):
        entries.create_manual(session, user, "out", data, None)


def test_database_itself_refuses_an_unbalanced_entry(session):
    session.add(
        Entry(kind="out", status=CONFIRMED, source="manual", business_date=TODAY, total=100)
    )
    with pytest.raises(IntegrityError):
        session.commit()


def test_paper_total_must_match_unless_accepted(session, user, category):
    data = EntryInput(
        TODAY, [LineInput("x", 10000, category("out", "Food"))], paid_cash=10000, printed_total=9000
    )
    with pytest.raises(EntryError, match="₱10 too much"):
        entries.create_manual(session, user, "out", data, None)
    data.accept_mismatch = True
    assert entries.create_manual(session, user, "out", data, None).total == 10000


def test_edit_records_what_changed(session, user, add, category):
    entry = add(pesos=100)
    food = category("out", "Food", "Employees")
    data = EntryInput(TODAY, [LineInput("Rice", 12000, food)], paid_cash=12000)
    entries.edit(session, user, entry, data, 1)
    assert entry.events[-1].text == "Changed total from ₱100 to ₱120, items"
    entries.edit(session, user, entry, data, 2)  # nothing different, nothing logged
    assert len(entry.events) == 2


def test_two_people_editing_at_once(session, user, add):
    entry = add()
    data = EntryInput(TODAY, [LineInput("Rice", 200, entry.lines[0].category_id)], paid_cash=200)
    entries.edit(session, user, entry, data, 1)
    with pytest.raises(EntryConflict):
        entries.edit(session, user, entry, data, 1)


def test_saves_at_the_same_instant(factory, session, user, add):
    entry = add()
    line = entry.lines[0]
    with factory() as other:
        # Both people opened version 1 before either saved.
        theirs = other.get(Entry, entry.id)
        assert theirs.version == 1
        mine = EntryInput(TODAY, [LineInput("Rice", 200, line.category_id)], paid_cash=200)
        entries.edit(session, user, entry, mine, 1)
        yours = EntryInput(TODAY, [LineInput("Rice", 300, line.category_id)], paid_cash=300)
        with pytest.raises(EntryConflict):
            entries.edit(other, user, theirs, yours, 1)
    session.expire_all()
    assert session.get(Entry, entry.id).total == 200


def test_same_form_twice_at_the_same_instant(monkeypatch, session, add):
    first = add(token="abc")
    answers = iter([None, first])  # the second request looks before the first has saved
    monkeypatch.setattr(entries, "_saved_with", lambda *_: next(answers))
    assert add(token="abc").id == first.id
    assert len(session.scalars(select(Entry)).all()) == 1


def test_remove_and_bring_back(session, user, add):
    entry = add(pesos=100)
    entries.void(session, user, entry)
    assert entry.status == VOID
    assert reports.day_report(session, TODAY).totals.money_out == 0
    entries.restore(session, user, entry)
    assert reports.day_report(session, TODAY).totals.money_out == 10000
    assert [event.text for event in entry.events] == ["Added", "Removed", "Brought back"]


def test_search(session, add, category):
    add(pesos=100, party="Puregold 100%")
    add(pesos=200, party="Shell", where=("Gasoline and car",), day=date(2026, 5, 1))
    add("in", pesos=300)

    def total(**filters):
        _, count, money_in, money_out = entries.search(session, Filters(**filters))
        return count, money_in, money_out

    assert total() == (3, 30000, 30000)
    assert total(text="gold") == (1, 0, 10000)
    assert total(text="100%") == (1, 0, 10000)
    assert total(text="%") == (1, 0, 10000)
    assert total(text="rice") == (3, 30000, 30000)
    assert total(kind="in") == (1, 30000, 0)
    assert total(start=date(2026, 6, 1)) == (2, 30000, 10000)
    assert total(category_id=category("out", "Food")) == (1, 0, 10000)


def test_hidden_category_stays_on_old_entries(session, user, add, category):
    entry = add()
    line = entry.lines[0]
    categories.set_archived(session, line.category, True)
    assert line.category_id not in {c.id for c in categories.choices(session, "out")}
    kept = categories.choices(session, "out", [line.category_id])
    assert line.category_id in {c.id for c in kept}
    data = EntryInput(TODAY, [LineInput("Rice", 5000, line.category_id)], paid_cash=5000)
    entries.edit(session, user, entry, data, 1)
    assert entry.total == 5000


def test_category_names_are_unique_within_their_group(session, category):
    food = category("out", "Food")
    with pytest.raises(CategoryError, match="already"):
        categories.add(session, "out", " employees ", food)
    assert categories.add(session, "out", "Guests", food).full_name == "Food › Guests"
    with pytest.raises(CategoryError, match="main category"):
        categories.add(session, "in", "Guests", food)


# --- the drawer ---------------------------------------------------------------


def test_drawer_counts_only_cash(session, user, add):
    add("in", pesos=1000, paid_cash=80000, paid_gcash=20000)
    add("out", pesos=300)
    day = cash.save_count(session, user, TODAY, 50000, 40000, 60000, "")
    assert day.expected == 500_00 + 800_00 - 300_00 - 400_00
    assert day.difference == 0


def test_drawer_difference_follows_corrections(session, user, add):
    entry = add("in", pesos=1000)
    day = cash.save_count(session, user, TODAY, 0, 0, 90000, "")
    assert day.difference == -10000
    assert cash.differences(session, TODAY, TODAY) == [(TODAY, -10000)]
    data = EntryInput(TODAY, [LineInput("x", 90000, entry.lines[0].category_id)], paid_cash=90000)
    entries.edit(session, user, entry, data, 1)
    assert cash.drawer(session, TODAY).difference == 0
    assert cash.differences(session, TODAY, TODAY) == []


def test_drawer_starts_with_the_last_count(session, user):
    cash.save_count(session, user, date(2026, 6, 17), 0, 0, 123400, "")
    assert cash.drawer(session, TODAY).opening == 123400


# --- reports ------------------------------------------------------------------


def test_month_report(session, add):
    add("in", pesos=1000, day=date(2026, 6, 2), where=("Entrance", "Evening"))
    add("in", pesos=500, day=date(2026, 6, 2), where=("Entrance",))
    add("out", pesos=300, day=date(2026, 6, 5))
    add("out", pesos=50, day=date(2026, 5, 1))
    add("out", pesos=20, day=date(2026, 5, 10))
    add("out", pesos=999, day=date(2026, 5, 25))  # after the 20th: not a fair comparison
    report = reports.month_report(session, date(2026, 6, 1))
    assert (report.totals.money_in, report.totals.money_out) == (150000, 30000)
    assert report.totals.left == 120000
    assert (report.before.money_out, report.before_label) == (7000, "May 1–20")

    entrance = report.money_in[0]
    assert (entrance.name, entrance.amount) == ("Entrance", 150000)
    assert [(c.name, c.amount) for c in entrance.children] == [
        ("Evening", 100000),
        ("Not specified", 50000),
    ]
    assert sum(row.amount for row in report.money_out) == report.totals.money_out
    assert date(2026, 6, 3) in report.empty_days
    assert date(2026, 6, 2) not in report.empty_days
    assert TODAY not in report.empty_days
    assert max(report.empty_days) == date(2026, 6, 19)


def test_finished_month_compares_with_the_whole_month_before(session, add):
    add("out", pesos=70, day=date(2026, 4, 5))
    report = reports.month_report(session, date(2026, 5, 1))
    assert (report.before.money_out, report.before_label) == (7000, "April")


def test_no_comparison_with_a_month_the_books_missed(session, add):
    add("out", pesos=70, day=date(2026, 5, 28))
    assert reports.month_report(session, date(2026, 6, 1)).before_label == ""


def test_year_report(session, add):
    add("in", pesos=10, day=date(2026, 1, 31))
    add("out", pesos=4, day=date(2026, 6, 1))
    add("out", pesos=9, day=date(2025, 12, 31))
    months = reports.year_report(session, 2026)
    assert [(m.month, t.left) for m, t in months if t.left] == [(1, 1000), (6, -400)]


def test_export(session, add):
    add("out", pesos=100, party="=HYPERLINK(1)")
    text = reports.export_csv(session, date(2026, 6, 1), date(2026, 6, 30)).decode("utf-8-sig")
    header, row = text.splitlines()
    assert header.startswith("Date,Entry no.,Main category,Category,Item")
    assert row == "2026-06-20,1,Food,Employees,Rice,,,100.00,'=HYPERLINK(1),Typed in,"
