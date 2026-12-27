import io
import json
from datetime import date

import anthropic
import httpx2
import pytest
from PIL import Image

from app.models import SCAN_DONE, SCAN_FAILED, Category, Entry
from app.services import categories, entries, receipts
from app.services.entries import EntryInput, LineInput
from app.services.files import PhotoError, prepare_photo
from app.services.receipts import ClaudeReceiptReader, ReadLine, ReadReceipt, ReceiptReadError
from tests.conftest import TODAY


def photo(size=(400, 800), kind="JPEG", **extra) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, "white").save(buffer, kind, **extra)
    return buffer.getvalue()


def line(description="Rice 25kg", amount="1,250.00", category_id=None, **extra):
    values = {"quantity": "1", "hard_to_read": False, **extra}
    return ReadLine(description=description, amount=amount, category_id=category_id, **values)


def reading(*lines, **extra):
    values = dict(
        is_receipt=True, merchant="Puregold", date="2026-06-18", total="1,250.00", payment="cash"
    )
    return ReadReceipt(lines=list(lines) or [line()], **{**values, **extra})


class FakeReader:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def read(self, photos, choices, today):
        self.calls.append((photos, choices, today))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.fixture
def scan(session, factory, files, user):
    def run(result) -> Entry:
        entry = receipts.create_draft(session, files, user, [("a.jpg", photo())])
        receipts.start_reading(session, entry)
        receipts.read_into_draft(factory, files, FakeReader(result), entry.id)
        session.expire_all()
        return session.get(Entry, entry.id)

    return run


def test_fills_in_a_draft(scan, category):
    food = category("out", "Food", "Employees")
    entry = scan(reading(line(category_id=food)))
    assert (entry.status, entry.scan_state) == ("draft", SCAN_DONE)
    assert (entry.party, entry.business_date) == ("Puregold", date(2026, 6, 18))
    assert (entry.total, entry.printed_total, entry.paid_cash) == (125000, 125000, 125000)
    assert entry.lines[0].category_id == food
    assert entry.warnings == []


def test_checks_what_claude_returns(scan, category):
    entry = scan(
        reading(
            line(amount="1,2S0.00"),
            line("Soap", "80", category_id=99999),
            line("Oil", "20", category_id=category("in", "Entrance")),
            date="2026-07-30",
            payment="gcash",
        )
    )
    first, soap, oil = entry.lines
    assert (first.amount, first.uncertain) == (0, True)
    assert (soap.category_id, oil.category_id) == (None, None)
    assert entry.business_date == TODAY
    assert "in the future" in entry.warnings[0]
    assert (entry.paid_cash, entry.paid_gcash) == (0, 10000)


def test_missing_and_old_dates_are_pointed_out(scan):
    assert "No date could be read" in scan(reading(date=None)).warnings[0]
    assert "Check the year" in scan(reading(date="2025-06-18")).warnings[0]


def test_a_past_correction_beats_claude(session, scan, category):
    chlorine = category("out", "Resort Expenses", "Chlorine for Pool")
    categories.remember(session, "out", [("SureClean Granules 1kg", chlorine)])
    session.commit()
    guess = category("out", "Utilities")
    entry = scan(reading(line("SURECLEAN GRANULES 1KG", category_id=guess)))
    assert entry.lines[0].category_id == chlorine


def test_failure_keeps_the_photo(session, scan):
    entry = scan(ReceiptReadError("The receipt reader is busy."))
    assert (entry.scan_state, entry.scan_message) == (SCAN_FAILED, "The receipt reader is busy.")
    assert len(entry.attachments) == 1
    assert "No items could be read" in scan(reading(is_receipt=False)).scan_message
    assert "Something went wrong" in scan(RuntimeError("boom")).scan_message


def test_reading_that_finishes_late_does_not_overwrite(session, factory, files, user):
    entry = receipts.create_draft(session, files, user, [("a.jpg", photo())])
    receipts.start_reading(session, entry)
    receipts.stop_reading(session, entry)
    receipts.read_into_draft(factory, files, FakeReader(reading()), entry.id)
    session.expire_all()
    assert session.get(Entry, entry.id).lines == []


def test_restart_in_the_middle_of_reading(session, files, user):
    entry = receipts.create_draft(session, files, user, [("a.jpg", photo())])
    receipts.start_reading(session, entry)
    receipts.recover_interrupted(session)
    session.expire_all()
    assert session.get(Entry, entry.id).scan_state == SCAN_FAILED


def test_same_photo_twice_is_noticed(scan):
    first, second = scan(reading()), scan(reading(date="2026-06-10", total="5"))
    from sqlalchemy.orm import object_session

    found = entries.possible_duplicates(object_session(second), second)
    assert [entry.id for entry in found] == [first.id]


def test_receipt_already_typed_in_by_hand_is_noticed(session, scan, user, category):
    food = category("out", "Food")
    data = EntryInput(date(2026, 6, 18), [LineInput("Rice", 125000, food)], paid_cash=125000)
    typed = entries.create_manual(session, user, "out", data, None)
    assert entries.possible_duplicates(session, scan(reading())) == [typed]


# --- photos -------------------------------------------------------------------


def test_photo_is_turned_upright_shrunk_and_stripped():
    exif = Image.Exif()
    exif[0x0112] = 6  # taken with the phone sideways
    exif[0x010F] = "PhoneMaker"
    ready = Image.open(io.BytesIO(prepare_photo(photo((4000, 3000), exif=exif))))
    assert ready.format == "JPEG"
    assert ready.size == (1650, 2200)
    assert not ready.getexif()


def test_iphone_photo():
    buffer = io.BytesIO()
    Image.new("RGB", (640, 480), "white").save(buffer, "HEIF")
    assert Image.open(io.BytesIO(prepare_photo(buffer.getvalue()))).format == "JPEG"


@pytest.mark.parametrize("content", [b"", b"not a photo", b"<svg onload=alert(1)>", b"%PDF-1.7"])
def test_refuses_files_that_are_not_photos(content):
    with pytest.raises(PhotoError):
        prepare_photo(content)


# --- the request to Claude ------------------------------------------------------


def reader_with(handler, model="claude-opus-5-6"):
    client = anthropic.Anthropic(
        api_key="test",
        max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    return ClaudeReceiptReader("test", model, client)


def message(text, stop_reason="end_turn"):
    return httpx2.Response(
        200,
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-6",
            "content": [{"type": "text", "text": text}] if text else [],
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
    )


def test_request_and_answer(session):
    sent = []

    def handler(request):
        sent.append((request.headers, json.loads(request.content)))
        return message(reading().model_dump_json())

    choices = categories.choices(session, "out")
    result = reader_with(handler).read([b"one", b"two"], choices, TODAY)
    assert result == reading()

    headers, body = sent[0]
    assert body["model"] == "claude-opus-5-6"
    assert body["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in headers["anthropic-beta"]
    assert body["output_config"]["effort"] == "medium"
    schema = body["output_config"]["format"]["schema"]
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "lines" in schema["properties"]
    assert not {"thinking", "temperature", "tool_choice", "output_format"} & set(body)
    *images, text = body["messages"][0]["content"]
    assert [image["type"] for image in images] == ["image", "image"]
    food = session.query(Category).filter_by(kind="out", name="Employees").one()
    assert f"{food.id}: Food › Employees" in text["text"]
    assert "2026-06-20" in text["text"]


def test_no_fallback_setting_for_models_without_it():
    sent = []

    def handler(request):
        sent.append((request.headers, json.loads(request.content)))
        return message(reading().model_dump_json())

    reader_with(handler, "claude-haiku-5-5").read([b"one"], [], TODAY)
    assert "fallbacks" not in sent[0][1]
    assert "server-side-fallback" not in sent[0][0].get("anthropic-beta", "")


@pytest.mark.parametrize("stop", ["schema_enforcement_failed", "max_tokens"])
def test_incomplete_answer_is_asked_again_once(stop):
    answers = [message('{"is_receipt": tr', stop), message(reading().model_dump_json())]
    assert reader_with(lambda _: answers.pop(0)).read([b"x"], [], TODAY) == reading()
    answers = [message("", stop), message("", stop)]
    with pytest.raises(ReceiptReadError, match="could not be read"):
        reader_with(lambda _: answers.pop(0)).read([b"x"], [], TODAY)
    assert answers == []


@pytest.mark.parametrize(
    ("status", "kind", "text", "expected"),
    [
        (401, "authentication_error", "invalid x-api-key", "API key was refused"),
        (404, "not_found_error", "model: nope", "model name is wrong"),
        (429, "rate_limit_error", "slow down", "busy"),
        (400, "invalid_request_error", "Your credit balance is too low", "out of credit"),
        (400, "invalid_request_error", "bad image", "could not be read"),
        (529, "overloaded_error", "Overloaded", "not available right now"),
    ],
)
def test_problems_are_explained(status, kind, text, expected):
    body = {"type": "error", "error": {"type": kind, "message": text}}
    with pytest.raises(ReceiptReadError, match=expected):
        reader_with(lambda _: httpx2.Response(status, json=body)).read([b"x"], [], TODAY)


def test_no_internet():
    def handler(request):
        raise httpx2.ConnectError("no route")

    with pytest.raises(ReceiptReadError, match="Check the internet"):
        reader_with(handler).read([b"x"], [], TODAY)


def test_refusal():
    with pytest.raises(ReceiptReadError, match="would not read"):
        reader_with(lambda _: message("", "refusal")).read([b"x"], [], TODAY)
