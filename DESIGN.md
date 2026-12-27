# Chateau Leonor money book: design

A web app that records every peso in and out of Chateau Leonor Resort, from a
phone, and answers two questions: *how did we do this month?* and *is the cash
in the drawer right today?*

This replaces the earlier Java / Spring Boot plan. The whole app is Python.

## Who uses it

Two or three family members, mostly on phones, some of them not comfortable with
software. So: large type, plain words ("Money in", "Money out", not "debit"),
one obvious action per screen, and nothing that needs training.

## What it does

1. **Scan a receipt.** Take one or more photos. Claude reads the shop, date,
   items and prices and suggests a category for each line. A person checks it
   against the photo and saves it.
2. **Import the daily sales report.** The resort's till already exports a CSV
   (`docs/samples/`). Upload it, check it, save it. The app remembers which
   category each till item belongs to.
3. **Type it in.** For anything without paper.
4. **Count the drawer.** Cash at the start of the day, plus cash in, minus cash
   out, minus cash taken to the bank, is what should be there. Type what is
   there and the app shows the difference.
5. **See the month.** In, out and what is left; each day; each category against
   last month; days with nothing recorded. Export to a spreadsheet.

Not in this version: payroll, stock levels, room bookings, tax forms, more than
one resort, or staff accounts with fewer permissions.

## Decisions

| Decision | Choice | Why |
|---|---|---|
| Backend | Python 3.12+, FastAPI, SQLAlchemy | Requested |
| Frontend | Server-rendered HTML (Jinja), one stylesheet, small plain JavaScript files | No Node, no build step, one process. Small pages for slow mobile data |
| Database | SQLite, one file | Three users and one server. A backup is a file copy |
| Receipt reading | Claude (`claude-opus-5-6`, configurable) with structured output | One call returns items and categories, and it copes with creased or handwritten receipts. If a safety check wrongly declines a photo, another Claude model reads it in the same call |
| Sign-in | One account per person, all with the same powers | Family only, but every change is signed |
| Hosting | Any machine that runs a container and keeps a folder | See `docs/DEPLOY.md` |

## Data model

Everything is an **entry** with **lines**. A receipt, a day's sales report and a
typed-in expense are the same thing with a different `source`.

```
entries ──< entry_lines >── categories (two levels)
   │
   ├──< attachments      receipt photos, the original CSV
   └──< entry_events     who did what, when

item_rules    "Evening: Adult 180" → Entrance › Evening, learned from corrections
cash_counts   one per day
users
```

- `entries.kind` is `in` or `out`. `entries.status` is `draft`, `confirmed` or
  `void`.
- `entries.paid_cash + paid_gcash + paid_other` equals the total.
- Reports group **lines** by category. The cash count adds up **`paid_cash`**.

## Rules that must hold

1. **Money is whole centavos** (`int`). It is parsed from text with `Decimal`
   and never passes through `float`.
2. **Only confirmed entries count.** Scans and imports arrive as drafts. A
   person must confirm them before they reach any total.
3. **An entry's total is the sum of its lines, and is always more than zero.**
   `kind` carries direction. A single line may be negative, because receipts
   print discounts that way.
4. **Nothing is deleted.** Entries are voided and can be restored. Categories
   are archived. Every change is written to `entry_events`.
5. **`business_date` is the day the money moved, in Asia/Manila.** It is chosen
   by the user and is separate from when the record was typed.
6. **The till's amounts are final.** They already include Senior/PWD discounts,
   so `count × price` is never recalculated.
7. **Claude copies amounts as printed text;** the app converts them. Every
   category it returns is checked against the real list.
8. **A second report for the same day never doubles the sales by accident.** The
   app asks whether to use the new one instead (already picked) or keep both. The
   till can export at 8 pm and again at midnight.
9. **Two people cannot overwrite each other.** Every change raises
   `entries.version`; saving over a newer version is refused and shows it.

## Sales report format

Learned from the real sample:

- UTF-8 with a byte-order mark, sections in one CSV: header, `Sales`, `Payment`,
  `Discount`, `Expense`, `Item`.
- Each section ends with a `Total` row. The parser checks that items add up to
  net sales and that payments do too, and shows a warning if they do not.
- `Expense` says `No Records` in the only sample available. If a report ever
  lists expenses there, the app tells the user and does not guess.

## Layout

```
app/
  main.py          builds the app; starts migrations and backups
  config.py        settings from environment variables
  web.py forms.py  sign-in, safety checks, templates; reading the entry form
  models.py        tables
  money.py dates.py
  services/        all the rules; no web code
  routes/          thin: read the form, call a service, render a page
  templates/ static/
  migrations/      Alembic
tests/
docs/DEPLOY.md
```

## Look

The resort's books were kept by hand, so the app looks like the columnar pad they
were kept in: green-ruled paper, blue ink for money in, red ink for money out,
a double rule under totals, and yellow highlighter on anything that still needs
checking. Blue and red also stay distinct for colour-blind readers, and every
amount carries a sign, so colour is never the only cue.
