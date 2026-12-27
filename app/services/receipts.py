"""Receipt photos: keep them, have Claude read them, fill in a draft."""

import base64
import logging
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Literal, Protocol

import anthropic
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from app import dates
from app.models import (
    DRAFT,
    OUT,
    RECEIPT,
    SCAN_DONE,
    SCAN_FAILED,
    SCAN_NONE,
    SCAN_READING,
    Attachment,
    Entry,
    EntryEvent,
    EntryLine,
    User,
)
from app.money import MoneyError, parse_pesos
from app.services.categories import Choice, Suggester
from app.services.files import FileStore, prepare_photo

log = logging.getLogger(__name__)

MAX_PHOTOS = 6

# Models that accept the server-side "fallbacks" setting: if a safety check
# wrongly declines a receipt, another Claude model reads it in the same call.
FALLBACK_MODELS = {
    "claude-opus-5",
    "claude-opus-5-5",
    "claude-opus-5-6",
    "claude-sonnet-5-5",
    "claude-sonnet-5-6",
    "claude-fable-5-1",
    "claude-fable-5-2",
}


class ReadLine(BaseModel):
    description: str = Field(description="The item as printed, with obvious abbreviations kept")
    quantity: str | None = Field(description="Quantity as printed, such as 2 or 1.5 kg, or null")
    amount: str = Field(description="Line total in pesos as printed, such as 1,234.50 or -50.00")
    category_id: int | None = Field(description="id of the best category from the list, or null")
    hard_to_read: bool = Field(description="True if any part of this line was a guess")


class ReadReceipt(BaseModel):
    is_receipt: bool = Field(description="False if the photos do not show a receipt or invoice")
    merchant: str | None = Field(description="Shop or supplier name, or null")
    date: str | None = Field(description="Date of purchase as YYYY-MM-DD, or null if not shown")
    total: str | None = Field(description="Amount due in pesos as printed, or null")
    payment: Literal["cash", "gcash", "bank_or_card", "unknown"]
    lines: list[ReadLine]


class ReceiptReadError(Exception):
    """The receipt could not be read. Message is safe to show to the user."""


class ReceiptReader(Protocol):
    def read(
        self, photos: Sequence[bytes], choices: Sequence[Choice], today: date
    ) -> ReadReceipt: ...


INSTRUCTIONS = """\
You read receipts for the bookkeeping of a family-run resort in the Philippines. \
The photos show one receipt, possibly in several parts. Receipts may be printed or \
handwritten, in English, Filipino or both, and may be creased or faded.

Copy what the receipt says. A person will check your reading against the photo, so an \
honest "hard to read" is more useful than a confident guess.

- List every purchased item once, in order. If photos overlap, do not repeat items.
- `amount` is the line's total, not the unit price. Copy the digits as printed.
- List a discount (Senior, PWD, promo) as its own line with a negative amount, unless the \
line totals already include it.
- Leave out subtotals, VAT breakdowns, cash tendered and change. In the Philippines VAT is \
normally already inside the prices. Add a tax or service charge line only if it is added on \
top of the items to reach the total.
- `total` is the final amount due.
- Dates are usually month/day/year. Use today's date to judge an unclear year.
- Choose the most specific category that fits. Use null when none clearly fits. Give a \
discount line the category of the items it applies to.
- If the photos do not show a receipt, set is_receipt to false and leave lines empty."""


class ClaudeReceiptReader:
    def __init__(self, api_key: str, model: str, client: anthropic.Anthropic | None = None) -> None:
        self.model = model
        self.client = client or anthropic.Anthropic(api_key=api_key, timeout=120.0)

    def read(self, photos: Sequence[bytes], choices: Sequence[Choice], today: date) -> ReadReceipt:
        menu = "\n".join(f"{choice.id}: {choice.full_name}" for choice in choices)
        content: list[anthropic.types.beta.BetaContentBlockParam] = [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(photo).decode("ascii"),
                },
            }
            for photo in photos
        ]
        content.append(
            {
                "type": "text",
                "text": f"Today is {today.isoformat()}.\n\nCategories:\n{menu}\n\n"
                "Read this receipt.",
            }
        )
        for attempt in (1, 2):
            reading = self._ask(content)
            if reading is not None:
                return reading
            log.warning("Receipt reading came back unusable (attempt %d)", attempt)
        raise ReceiptReadError("The receipt could not be read. Try again, or type it in.")

    def _ask(self, content: list[anthropic.types.beta.BetaContentBlockParam]) -> ReadReceipt | None:
        """One request. None means the answer was incomplete and is worth asking again."""
        with_fallback = self.model in FALLBACK_MODELS
        try:
            response = self.client.beta.messages.parse(
                model=self.model,
                max_tokens=16000,
                system=INSTRUCTIONS,
                messages=[{"role": "user", "content": content}],
                output_config={"effort": "medium"},
                output_format=ReadReceipt,
                betas=["server-side-fallback-2026-07-01"] if with_fallback else anthropic.omit,
                fallbacks="default" if with_fallback else anthropic.omit,
            )
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            log.error("Claude rejected the API key: %s", exc)
            raise ReceiptReadError(
                "The receipt reader is not set up correctly: the Anthropic API key was refused."
            ) from exc
        except anthropic.NotFoundError as exc:
            log.error("Claude model %s was not found: %s", self.model, exc)
            raise ReceiptReadError(
                "The receipt reader is not set up correctly: the model name is wrong."
            ) from exc
        except anthropic.RateLimitError as exc:
            raise ReceiptReadError("The receipt reader is busy. Try again in a minute.") from exc
        except anthropic.APIStatusError as exc:
            log.error("Claude returned %s: %s", exc.status_code, exc)
            if exc.status_code >= 500:
                raise ReceiptReadError(
                    "The receipt reader is not available right now. Try again in a few minutes."
                ) from exc
            detail = exc.message.lower()
            if "credit" in detail or "billing" in detail:
                raise ReceiptReadError(
                    "The Anthropic account has run out of credit, so receipts cannot be read."
                ) from exc
            raise ReceiptReadError(
                "The receipt could not be read. Try again, or type it in."
            ) from exc
        except anthropic.APIConnectionError as exc:
            log.error("Could not reach Claude: %s", exc)
            raise ReceiptReadError(
                "The receipt reader could not be reached. Check the internet and try again."
            ) from exc
        except (ValidationError, ValueError):
            return None  # the answer was cut short

        if response.stop_reason == "refusal":
            log.warning("Claude declined to read a receipt: %s", response.stop_details)
            raise ReceiptReadError("The receipt reader would not read this photo. Type it in.")
        if response.stop_reason != "end_turn":
            return None
        return response.parsed_output


# --- drafts -----------------------------------------------------------------


def create_draft(
    session: Session, files: FileStore, user: User, photos: Sequence[tuple[str, bytes]]
) -> Entry:
    """Keep the photos as a new draft. Raises PhotoError before saving anything."""
    prepared = [(name, prepare_photo(content)) for name, content in photos]
    entry = Entry(
        kind=OUT,
        status=DRAFT,
        source=RECEIPT,
        business_date=dates.today(),
        created_by_id=user.id,
    )
    for name, content in prepared:
        stored = files.save(content, ".jpg")
        entry.attachments.append(
            Attachment(
                kind="photo",
                original_name=name[:200] or "receipt.jpg",
                stored_name=stored.name,
                content_type="image/jpeg",
                sha256=stored.sha256,
            )
        )
    entry.events.append(EntryEvent(user_id=user.id, text="Photographed the receipt"))
    session.add(entry)
    session.commit()
    return entry


def start_reading(session: Session, entry: Entry) -> None:
    entry.scan_state = SCAN_READING
    entry.scan_message = ""
    entry.version += 1
    session.commit()


def stop_reading(session: Session, entry: Entry) -> None:
    """The user would rather type it in."""
    if entry.scan_state in (SCAN_READING, SCAN_FAILED):
        entry.scan_state = SCAN_NONE
        entry.scan_message = ""
        entry.version += 1
        session.commit()


def read_into_draft(
    session_factory: sessionmaker[Session], files: FileStore, reader: ReceiptReader, entry_id: int
) -> None:
    """Runs after the page has been sent. Always leaves the draft in a finished state."""
    with session_factory() as session:
        entry = session.get(Entry, entry_id)
        if entry is None or entry.scan_state != SCAN_READING:
            return
        photos = [files.read(item.stored_name) for item in entry.attachments]
        suggester = Suggester(session, OUT)
        session.rollback()  # do not hold the database while waiting for Claude
    try:
        reading = reader.read(photos, suggester.choices, dates.today())
        failure = ""
    except ReceiptReadError as exc:
        reading, failure = None, str(exc)
    except Exception:
        log.exception("Reading receipt %d failed", entry_id)
        reading, failure = None, "Something went wrong while reading. Try again, or type it in."

    with session_factory() as session:
        entry = session.get(Entry, entry_id)
        if entry is None or entry.scan_state != SCAN_READING or entry.status != DRAFT:
            return  # the user went ahead without us
        if reading is not None and not (reading.is_receipt and reading.lines):
            failure = (
                "No items could be read from this photo. Take it again in better light, "
                "or type it in."
            )
        if failure or reading is None:
            entry.scan_state = SCAN_FAILED
            entry.scan_message = failure
        else:
            fill_in(entry, reading, suggester)
            entry.scan_state = SCAN_DONE
        entry.version += 1
        try:
            session.commit()
        except StaleDataError:
            session.rollback()  # the user chose to type it in at this very moment


def fill_in(entry: Entry, reading: ReadReceipt, suggester: Suggester) -> None:
    """Copy a reading into the draft, checking everything Claude returned."""
    warnings: list[str] = []
    today = dates.today()
    day = dates.parse_date(reading.date)
    if day is None:
        warnings.append("No date could be read, so today's date is filled in. Check it.")
        day = today
    elif day > today:
        warnings.append(f"The date was read as {day}, which is in the future. Check it.")
        day = today
    elif day < today - timedelta(days=180):
        warnings.append(f"The date was read as {dates.long_day(day)}. Check the year.")

    lines: list[EntryLine] = []
    for index, item in enumerate(reading.lines):
        uncertain = item.hard_to_read
        try:
            amount = parse_pesos(item.amount)
        except MoneyError:
            amount, uncertain = 0, True
        category = suggester.remembered(item.description) if amount > 0 else None
        if category is None and item.category_id in suggester.allowed:
            category = item.category_id
        lines.append(
            EntryLine(
                position=index,
                description=item.description.strip()[:200],
                quantity=(item.quantity or "").strip()[:20],
                amount=amount,
                category_id=category,
                uncertain=uncertain,
            )
        )

    printed = None
    if reading.total:
        try:
            printed = parse_pesos(reading.total)
        except MoneyError:
            warnings.append("The total could not be read. Compare it with the photo.")

    total = sum(line.amount for line in lines)
    paid = max(total, 0)
    entry.business_date = day
    entry.party = (reading.merchant or "").strip()[:120]
    entry.lines = lines
    entry.total = total
    entry.printed_total = printed
    entry.paid_cash = paid if reading.payment in ("cash", "unknown") else 0
    entry.paid_gcash = paid if reading.payment == "gcash" else 0
    entry.paid_other = paid if reading.payment == "bank_or_card" else 0
    entry.warnings = warnings
    entry.raw = reading.model_dump()


def recover_interrupted(session: Session) -> None:
    """At start-up: readings cut off by a restart become 'try again'."""
    session.execute(
        update(Entry)
        .where(Entry.scan_state == SCAN_READING)
        .values(
            scan_state=SCAN_FAILED,
            scan_message="Reading was interrupted. Try again, or type it in.",
        )
    )
    session.commit()
