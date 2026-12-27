# Chateau Leonor money book

A web app for the income and expenses of Chateau Leonor Resort. Made for phones.

- **Scan a receipt.** Photograph it; the items, prices and categories are filled in
  for you to check.
- **Import the till's daily report.** Upload the CSV; every sale lands in the right
  category.
- **Count the drawer.** See at once whether the cash matches the day's entries.
- **See the month.** What came in, what went out, where it went, and which days have
  nothing written down. Download it for Excel.

## Run it on your Mac

You need [Homebrew](https://brew.sh). Then, in Terminal:

```bash
brew install uv                # runs Python projects; installs Python for you
git clone https://github.com/siglyph/CLFinancialTracker.git
cd CLFinancialTracker
uv run cl-books
```

Open <http://localhost:8000> and create your account. Press Control-C in Terminal to
stop it.

To try it on a phone, connect the phone to the same Wi-Fi and open
`http://YOUR-MAC-NAME.local:8000`. The name is in System Settings, General, Sharing.

Everything you enter is kept in the `data` folder: the database, the photos and a
copy of the database for each day. Git ignores that folder. **This repository is
public, so never add `data` to it.**

## Turn on receipt reading

The app sends receipt photos to Claude, made by Anthropic, to read them.

1. Get an API key at [platform.claude.com](https://platform.claude.com) and add some
   credit.
2. Copy `.env.example` to `.env` and paste the key after `ANTHROPIC_API_KEY=`.
3. Start the app again.

Expect a few pesos per receipt with the default model. Photos are sent to Anthropic,
which can keep them for up to 30 days. Without a key everything else still works: the
photo is kept and you type the amounts beside it.

## Put it online

So the family can use it from anywhere: [docs/DEPLOY.md](docs/DEPLOY.md).

## Work on the code

```bash
uv run pytest           # all tests
uv run ruff check       # style
uv run ruff format
```

[DESIGN.md](DESIGN.md) explains how it is put together and the rules it must keep.
