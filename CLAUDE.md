# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Income and expense book for a family resort in the Philippines. Two or three family
members use it, mostly on phones. `DESIGN.md` holds the spec, the data model and the
reasons; read it before changing behaviour.

Claude builds and maintains the whole app. Jude, the owner, is new to programming:
explain in plain words, one step at a time, when he asks how something works.

## Commands

```bash
uv run cl-books                                   # http://localhost:8000, data in ./data
DATA_DIR=/tmp/books PORT=8010 uv run cl-books     # throwaway copy
uv run pytest                                     # parallel by default
uv run pytest -n0 tests/test_web.py -k drawer     # one test, no workers
uv run ruff check && uv run ruff format
uv run alembic revision --autogenerate -m "..."   # after editing models.py
```

The app applies migrations when it starts. Review generated ones: SQLite needs batch
operations, and `env.py` already turns them on.

## How it fits together

- An `Entry` with `EntryLine`s is the only money record. Typed entries, receipts and
  till reports differ only in `source`. Receipts and reports start as `draft`.
- `app/services/` holds every rule and knows nothing about the web. `app/routes/` reads
  the form, calls a service and renders. `app/forms.py` keeps the user's raw text so a
  page with a mistake comes back exactly as typed.
- `services/entries.py` is the only place that may set `status = confirmed`.
- Receipt reading: `routes/capture.py` saves the photo, then
  `receipts.read_into_draft` runs after the response with its own session. The
  `reading.html` page polls until `scan_state` changes. `ReceiptReader` is a protocol;
  tests pass a fake into `create_app(settings, reader)`.
- `web.py` holds templates, sign-in, the cross-site form check and security headers.
  The content policy forbids inline scripts and `<style>` blocks; `style=""` is allowed.

## Easy to get wrong

- Money is `int` centavos everywhere. Parse with `money.parse_pesos`, show with the
  `pesos` or `signed` filters. Never `float`.
- "Today" is `dates.today()`, which is Manila time. Never `date.today()`.
- Confirmed totals only: any new query on money needs `Entry.status == CONFIRMED`.
- Never recalculate a till amount from count and price. Discounts are already in it.
- Void entries and archive categories. Do not delete rows.
- `cash_counts` stores what was typed; the expected amount and difference are always
  worked out from entries, so corrections flow through.
- Changing a confirmed entry goes through `entries.edit`, which checks `version` and
  writes the history.
- This repository is public. `data/` and `.env` must never be committed, and neither
  should real receipts.

## Looks and words

Green-ruled paper, blue ink for money in, red for money out, double rule under totals,
yellow highlighter only for "needs checking". Say "money in" and "money out", never
"debit" or "credit". Tap targets are at least 44px. Check pages at 360px wide.
