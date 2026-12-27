import io
import zipfile
from dataclasses import replace
from datetime import date
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import load_settings
from app.main import create_app
from app.models import CONFIRMED, DRAFT, VOID, Category, Entry, User
from tests.conftest import SAMPLE
from tests.test_receipts import FakeReader, line, photo, reading


@pytest.fixture
def config(tmp_path, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "APP_ENV", "SETUP_CODE", "SECRET_KEY", "CLAUDE_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # so a developer's .env is not read
    return load_settings(tmp_path / "data")


@pytest.fixture
def reader():
    return FakeReader(reading())


@pytest.fixture
def client(config, reader):
    with TestClient(create_app(config, reader), follow_redirects=False) as active:
        active.post(
            "/setup",
            data={"display_name": "Jude", "username": "jude", "password": "correct horse"},
        )
        yield active


@pytest.fixture
def db(client):
    with client.app.state.session_factory() as session:
        yield session


def category_id(db, kind, name):
    return db.scalar(select(Category.id).where(Category.kind == kind, Category.name == name))


def expense(db, **changes):
    values = {
        "kind": "out",
        "date": "2026-06-20",
        "item": "Rice",
        "quantity": "",
        "amount": "1,250.50",
        "category": category_id(db, "out", "Employees"),
        "uncertain": "0",
        "method": "cash",
        "then": "save",
    }
    return {**values, **changes}


class FormReader(HTMLParser):
    """Collects what a browser would send back if the form were not touched."""

    def __init__(self):
        super().__init__()
        self.fields: dict[str, list[str]] = {}
        self.inside = self.skipping = False
        self.select = self.textarea = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.inside = "data-entry-form" in attrs
        elif tag == "template":
            self.skipping = True
        if not self.inside or self.skipping:
            return
        name = attrs.get("name")
        if tag == "input" and name:
            ticked = attrs.get("type") not in ("radio", "checkbox") or "checked" in attrs
            if ticked:
                self.fields.setdefault(name, []).append(attrs.get("value") or "")
        elif tag == "select":
            self.select = name
            self.fields.setdefault(name, []).append("")
        elif tag == "option" and self.select and "selected" in attrs:
            self.fields[self.select][-1] = attrs["value"]
        elif tag == "textarea":
            self.textarea = name
            self.fields.setdefault(name, []).append("")

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False
        elif tag == "template":
            self.skipping = False
        elif tag == "select":
            self.select = None
        elif tag == "textarea":
            self.textarea = None

    def handle_data(self, data):
        if self.textarea:
            self.fields[self.textarea][-1] += data


def untouched(html):
    parser = FormReader()
    parser.feed(html)
    return parser.fields


# --- signing in -----------------------------------------------------------------


PAGES = [
    "/",
    "/day/2026-06-19",
    "/add",
    "/scan",
    "/import",
    "/waiting",
    "/entries",
    "/entries/new?kind=in",
    "/entries/new?kind=out",
    "/month/2026-06",
    "/month/2026-06/export.csv",
    "/year/2026",
    "/year/2026/export.csv",
    "/settings",
    "/settings/categories",
    "/settings/people",
]


@pytest.mark.parametrize("path", PAGES)
def test_pages_open_when_signed_in_and_only_then(client, path):
    assert client.get(path).status_code == 200
    client.cookies.clear()
    response = client.get(path)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


@pytest.mark.parametrize(
    "path",
    [
        *("/scan", "/import", "/entries/new", "/entries/1/check", "/entries/1/remove"),
        *("/day/2026-06-20/cash", "/entries/1/read", "/settings/people", "/settings/backup"),
        *("/settings/people/1/password", "/settings/people/1/remove", "/settings/categories"),
    ],
)
def test_nothing_can_be_sent_without_signing_in(client, path):
    client.cookies.clear()
    response = client.post(path, data={"x": "1"})
    assert (response.status_code, response.headers["location"]) == (303, "/login")


def test_sign_in_and_out(client):
    client.post("/logout")
    assert client.get("/").status_code == 303
    wrong = client.post("/login", data={"username": "jude", "password": "nope"})
    assert wrong.status_code == 401
    right = client.post(
        "/login", data={"username": " Jude ", "password": "correct horse", "next": "/add"}
    )
    assert right.headers["location"] == "/add"


@pytest.mark.parametrize(
    "target", ["https://evil.example", "//evil.example", "/\\evil.example", "evil", "/\tx"]
)
def test_sign_in_never_leads_to_another_site(client, target):
    data = {"username": "jude", "password": "correct horse", "next": target}
    assert client.post("/login", data=data).headers["location"] == "/"


def test_guessing_passwords_is_slowed_down(client):
    client.post("/logout")
    for _ in range(8):
        client.post("/login", data={"username": "jude", "password": "guess"})
    blocked = client.post("/login", data={"username": "jude", "password": "correct horse"})
    assert blocked.status_code == 429


def test_setup_works_once(client, db):
    client.cookies.clear()
    data = {"display_name": "Eve", "username": "eve", "password": "correct horse"}
    assert client.post("/setup", data=data).headers["location"] == "/login"
    assert db.scalars(select(User.username)).all() == ["jude"]


def test_setup_on_the_internet_needs_the_code(config):
    data = {"display_name": "Jude", "username": "jude", "password": "correct horse"}
    for code in ("", "s3cret"):
        settings = replace(config, production=True, setup_code=code)
        with TestClient(create_app(settings), base_url="https://books.example") as visitor:
            assert visitor.post("/setup", data=data).status_code == 403
            assert visitor.post("/setup", data={**data, "code": "wrong"}).status_code == 403
            if code:
                assert visitor.post("/setup", data={**data, "code": code}).url.path == "/"


def test_cookie_is_locked_down(config):
    settings = replace(config, production=True, setup_code="s")
    with TestClient(create_app(settings), base_url="https://books.example") as visitor:
        response = visitor.post(
            "/setup",
            data={"display_name": "J", "username": "jj", "password": "correct horse", "code": "s"},
            follow_redirects=False,
        )
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    assert "strict-transport-security" in response.headers


def test_forms_from_other_sites_are_refused(client, db):
    data = expense(db)
    for headers in (
        {"sec-fetch-site": "cross-site"},
        {"sec-fetch-site": "same-site"},
        {"origin": "https://evil.example"},
        {"origin": "null"},
    ):
        assert client.post("/entries/new", data=data, headers=headers).status_code == 403
    assert db.scalars(select(Entry)).all() == []
    good = {"sec-fetch-site": "same-origin", "origin": "http://testserver"}
    assert client.post("/entries/new", data=data, headers=good).status_code == 303


def test_safety_headers(client):
    headers = client.get("/").headers
    assert "script-src 'self'" in headers["content-security-policy"]
    assert headers["cache-control"] == "no-store"
    assert "immutable" in client.get("/static/style.css?v=1").headers["cache-control"]
    assert client.get("/static/js/money.js").headers["cache-control"] == "no-cache"


def test_people(client, db):
    data = {"display_name": "Lola", "username": "lola", "password": "halo-halo-1"}
    client.post("/settings/people", data=data)
    lola = db.scalar(select(User).where(User.username == "lola"))
    with TestClient(client.app, follow_redirects=False) as phone:
        phone.post("/login", data=data)
        assert phone.get("/").status_code == 200
        client.post(f"/settings/people/{lola.id}/password", data={"password": "new-password"})
        assert phone.get("/").status_code == 303  # signed out everywhere
        phone.post("/login", data={"username": "lola", "password": "new-password"})
        assert phone.get("/").status_code == 200
        client.post(f"/settings/people/{lola.id}/remove")
        assert phone.get("/").status_code == 303
        again = phone.post("/login", data={"username": "lola", "password": "new-password"})
        assert again.status_code == 401
    assert client.post("/settings/people/1/remove").status_code == 422  # not yourself


def test_own_password_needs_the_current_one(client):
    url = "/settings/people/me/password"
    assert client.post("/settings/people/1/password", data={"password": "x" * 9}).status_code == 409
    assert client.post(url, data={"current": "bad", "password": "x" * 9}).status_code == 422
    assert client.post(url, data={"current": "correct horse", "password": "x"}).status_code == 422
    good = {"current": "correct horse", "password": "battery staple"}
    assert client.post(url, data=good).status_code == 303
    assert client.get("/").status_code == 200  # this device stays signed in


# --- entries ----------------------------------------------------------------------


def test_type_in_an_expense(client, db):
    response = client.post("/entries/new", data=expense(db, party="Puregold"))
    assert response.headers["location"] == "/day/2026-06-20"
    page = client.get("/").text
    assert "Puregold" in page
    assert "−₱1,250.50" in page
    entry = db.scalar(select(Entry))
    assert (entry.total, entry.paid_cash, entry.created_by.username) == (125050, 125050, "jude")


def test_mistakes_keep_what_was_typed(client, db):
    data = expense(db, amount="12x", category="", party="Tindahan ni <b>Aling</b> Nena")
    response = client.post("/entries/new", data=data)
    assert response.status_code == 422
    assert 'value="12x"' in response.text
    assert "“12x” is not an amount" in response.text
    assert "Tindahan ni &lt;b&gt;Aling&lt;/b&gt; Nena" in response.text
    assert db.scalars(select(Entry)).all() == []


def test_split_payment(client, db):
    data = expense(db, amount="100", method="split", paid_cash="60", paid_gcash="30")
    response = client.post("/entries/new", data=data)
    assert "add up to ₱90, but the total is ₱100" in response.text
    data["paid_other"] = "10"
    assert client.post("/entries/new", data=data).status_code == 303
    entry = db.scalar(select(Entry))
    assert (entry.paid_cash, entry.paid_gcash, entry.paid_other) == (6000, 3000, 1000)
    # The edit page sends back exactly what is stored.
    page = client.get(f"/entries/{entry.id}/edit").text
    assert client.post(f"/entries/{entry.id}/edit", data=untouched(page)).status_code == 303
    db.refresh(entry)
    assert (entry.version, len(entry.events)) == (1, 1)


def test_change_remove_and_bring_back(client, db):
    client.post("/entries/new", data=expense(db))
    entry = db.scalar(select(Entry))
    changed = expense(db, amount="900", version="1")
    assert client.post(f"/entries/{entry.id}/edit", data=changed).status_code == 303
    stale = client.post(f"/entries/{entry.id}/edit", data={**changed, "amount": "800"})
    assert stale.status_code == 409
    assert "Someone else changed this entry" in stale.text
    client.post(f"/entries/{entry.id}/remove")
    assert "₱900" not in client.get("/").text
    assert "Bring it back" in client.get(f"/entries/{entry.id}").text
    client.post(f"/entries/{entry.id}/restore")
    db.refresh(entry)
    assert (entry.status, entry.total) == (CONFIRMED, 90000)


def test_unknown_addresses(client):
    for path in ("/entries/999", "/entries/abc", "/day/2026-13-01", "/day/2026-06-21"):
        assert client.get(path).status_code == 404
    for path in ("/month/2026-07", "/month/x", "/year/2027", "/files/1", "/nothing"):
        assert client.get(path).status_code == 404


def test_odd_filters_do_not_break_the_list(client, db):
    client.post("/entries/new", data=expense(db))
    odd = "/entries?q=%25&kind=zz&category=abc&start=x&end=&page=99"
    assert client.get(odd).status_code == 200
    assert "Rice" in client.get("/entries?q=ric&kind=out&page=5").text


# --- the sales report -------------------------------------------------------------


def upload(client, content=None, name="Report_2026_06_19.csv"):
    content = content or SAMPLE.read_bytes()
    return client.post("/import", files=[("reports", (name, content, "text/csv"))])


def test_import_check_and_save_the_real_report(client, db):
    response = upload(client)
    url = response.headers["location"]
    page = client.get(url).text
    assert "1 waiting to be checked" in client.get("/").text
    assert "₱46,636" not in client.get("/day/2026-06-19").text

    form = untouched(page)
    assert len(form["item"]) == 22
    assert (form["method"], form["paid_cash"], form["paid_gcash"]) == (
        ["split"],
        ["45,916.00"],
        ["720.00"],
    )
    assert all(form["category"])
    saved = client.post(url, data=form)
    assert saved.headers["location"] == "/day/2026-06-19"
    day = client.get("/day/2026-06-19").text
    assert "₱46,636" in day
    entry = db.scalar(select(Entry))
    assert (entry.total, entry.paid_cash, entry.paid_gcash) == (4663600, 4591600, 72000)
    # Tapping save twice adds it once.
    assert client.post(url, data=form).headers["location"] == "/day/2026-06-19"
    assert len(db.scalars(select(Entry)).all()) == 1

    upload(client)
    second = client.get("/entries/2/check").text
    assert "already a sales report for Friday, June 19, 2026" in second
    client.post("/entries/2/check", data=untouched(second))
    db.expire_all()
    assert [e.status for e in db.scalars(select(Entry).order_by(Entry.id))] == [VOID, CONFIRMED]


def test_moving_a_report_onto_a_day_that_has_one_asks_first(client, db):
    upload(client)
    client.post("/entries/1/check", data=untouched(client.get("/entries/1/check").text))
    upload(client, SAMPLE.read_bytes().replace(b"2026-06-19", b"2026-06-18"))
    form = untouched(client.get("/entries/2/check").text)
    assert "same_day" not in form
    asked = client.post("/entries/2/check", data={**form, "date": "2026-06-19"})
    assert asked.status_code == 422
    assert "Choose below whether to use this one instead" in asked.text
    assert untouched(asked.text)["same_day"] == ["replace"]
    assert db.get(Entry, 1).status == CONFIRMED


def test_a_very_long_receipt_is_kept_whole(client, db):
    food = category_id(db, "out", "Employees")
    data = expense(db, item=["x"] * 400, amount=["1"] * 400, category=[str(food)] * 400)
    data.update(quantity=[""] * 400, uncertain=["0"] * 400)
    assert client.post("/entries/new", data=data).status_code == 303
    assert db.scalar(select(Entry)).total == 40000


def test_several_reports_at_once(client, db):
    other = SAMPLE.read_bytes().replace(b"2026-06-19", b"2026-06-18")
    files = [
        ("reports", ("a.csv", SAMPLE.read_bytes(), "text/csv")),
        ("reports", ("b.csv", other, "text/csv")),
    ]
    assert client.post("/import", files=files).headers["location"] == "/waiting"
    url = "/entries/2/check"
    after = client.post(url, data=untouched(client.get(url).text))
    assert after.headers["location"] == "/entries/1/check"


def test_wrong_file(client, db):
    response = upload(client, b"%PDF-1.7 not a report", "x.pdf")
    assert response.status_code == 422
    assert "does not look like" in response.text
    assert db.scalars(select(Entry)).all() == []


# --- receipts ----------------------------------------------------------------------


def scan(client, *photos, **headers):
    files = [("photos", ("r.jpg", content, "image/jpeg")) for content in photos or [photo()]]
    return client.post("/scan", files=files, headers=headers)


def test_scan_check_and_save(client, db, reader):
    food = category_id(db, "out", "Employees")
    reader.result = reading(line("Rice 25kg", "1,200.00", food), line("Ice", "50.00"))
    response = scan(client, photo(), photo((300, 300)))
    url = response.headers["location"]
    assert len(reader.calls[0][0]) == 2

    page = client.get(url).text
    assert "Puregold" in page and "Rice 25kg" in page
    form = untouched(page)
    refused = client.post(url, data=form)
    assert "Choose a category for every item. 1 is missing one." in refused.text
    form["category"][1] = str(food)
    assert client.post(url, data=form).headers["location"] == "/day/2026-06-18"
    entry = db.scalar(select(Entry))
    assert (entry.status, entry.total) == (CONFIRMED, 125000)
    image = client.get(f"/files/{entry.attachments[0].id}")
    assert image.headers["content-type"] == "image/jpeg"
    client.cookies.clear()
    assert client.get(f"/files/{entry.attachments[0].id}").status_code == 303


def test_scan_from_the_page_script(client):
    good = scan(client, accept="application/json").json()
    assert good == {"go": "/entries/1/check"}
    assert client.get("/entries/1/scan-state").json() == {"state": "done"}
    bad = scan(client, b"nope", accept="application/json")
    assert (bad.status_code, "not a photo" in bad.json()["problem"]) == (422, True)


def test_items_that_do_not_match_the_paper_must_be_accepted(client, db, reader):
    food = category_id(db, "out", "Employees")
    reader.result = reading(line("Rice", "1,000.00", food), total="1,250.00")
    url = scan(client).headers["location"]
    form = untouched(client.get(url).text)
    refused = client.post(url, data=form)
    assert "the paper says ₱1,250. That is ₱250 too little" in refused.text
    assert client.post(url, data={**form, "accept_mismatch": "1"}).status_code == 303


def test_failed_reading_can_be_retried_or_typed(client, db, reader):
    reader.result = RuntimeError("boom")
    url = scan(client).headers["location"]
    assert "Something went wrong while reading" in client.get(url).text
    reader.result = reading()
    client.post("/entries/1/read")
    assert "Rice 25kg" in client.get(url).text

    reader.result = RuntimeError("boom")
    second = scan(client).headers["location"]
    client.post("/entries/2/type-instead")
    assert "Check the receipt" in client.get(second).text


def test_without_a_key_the_photo_is_kept_and_typed_in(config):
    with TestClient(create_app(config), follow_redirects=False) as active:
        active.post(
            "/setup", data={"display_name": "J", "username": "jj", "password": "correct horse"}
        )
        assert "not switched on" in active.get("/scan").text
        url = scan(active).headers["location"]
        assert "Check the receipt" in active.get(url).text


def test_keep_for_later_and_discard(client, db):
    url = scan(client).headers["location"]
    form = untouched(client.get(url).text)
    later = client.post(url, data={**form, "party": "SM", "then": "later"})
    assert later.headers["location"] == "/waiting"
    entry = db.scalar(select(Entry))
    assert (entry.status, entry.party) == (DRAFT, "SM")
    client.post("/entries/1/remove")
    db.refresh(entry)
    assert entry.status == VOID
    client.post("/entries/1/restore")
    db.refresh(entry)
    assert entry.status == DRAFT


# --- drawer, month, settings ---------------------------------------------------------


def test_count_the_drawer(client, db):
    client.post("/entries/new", data=expense(db, amount="250"))
    url = "/day/2026-06-20/cash"
    assert "is not an amount" in client.post(url, data={"counted": "lots"}).text
    client.post(url, data={"opening": "1,000", "counted": "700"})
    page = client.get("/").text
    assert "₱50 short." in page
    client.post(url, data={"opening": "1,000", "counted": "750"})
    assert "Right to the peso." in client.get("/").text


def test_month_page_and_export(client, db):
    client.post("/entries/new", data=expense(db, date="2026-06-02", amount="100"))
    page = client.get("/month/2026-06").text
    assert "Employees" in page
    assert "17 days have nothing recorded" in page
    export = client.get("/month/2026-06/export.csv")
    assert "chateau-leonor-2026-06.csv" in export.headers["content-disposition"]
    assert "2026-06-02,1,Food,Employees,Rice,,,100.00" in export.content.decode("utf-8-sig")


def test_categories_page(client, db):
    food = category_id(db, "out", "Food")
    client.post("/settings/categories", data={"kind": "out", "name": "Guests", "parent": food})
    new = category_id(db, "out", "Guests")
    assert f'value="{new}"' in client.get("/entries/new?kind=out").text
    client.post(f"/settings/categories/{new}/hide")
    assert f'value="{new}"' not in client.get("/entries/new?kind=out").text
    client.post(f"/settings/categories/{new}", data={"name": "Visitors"})
    assert "Visitors" in client.get("/settings/categories").text
    twice = client.post("/settings/categories", data={"kind": "out", "name": "FOOD"})
    assert twice.status_code == 422


def test_backups(client, db, config):
    assert (config.backups_dir / "books-2026-06-20.db").is_file()
    scan(client)
    response = client.post("/settings/backup")
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    names = archive.namelist()
    assert "books.db" in names
    assert any(name.startswith("files/") and name.endswith(".jpg") for name in names)
    assert not any("secret" in name for name in names)


def test_restarting_keeps_everything(config, reader):
    account = {"display_name": "Jude", "username": "jude", "password": "correct horse"}
    with TestClient(create_app(config, reader)) as first:
        first.post("/setup", data=account)
        cookies = dict(first.cookies)
    with TestClient(create_app(load_settings(config.data_dir), reader)) as second:
        second.cookies.update(cookies)
        assert second.get("/").url.path == "/"
        with second.app.state.session_factory() as session:
            assert len(session.scalars(select(Category)).all()) == 29


def test_health(client):
    client.cookies.clear()
    assert client.get("/healthz").json() == {"status": "ok"}


def test_dates_use_manila_not_the_server_clock(monkeypatch):
    from datetime import UTC, datetime

    from app import dates

    monkeypatch.undo()
    monkeypatch.setattr(dates, "now_utc", lambda: datetime(2026, 6, 19, 16, 30, tzinfo=UTC))
    assert dates.today() == date(2026, 6, 20)
