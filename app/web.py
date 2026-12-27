"""Shared pieces for every page: templates, sessions, who is signed in, safety headers."""

import hashlib
import secrets
from collections.abc import Iterator
from functools import lru_cache
from itertools import groupby
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import dates, money
from app.config import Settings
from app.models import Category, Entry, User
from app.services import entries, reports
from app.services.categories import Choice
from app.services.files import FileStore

HERE = Path(__file__).parent
STATIC = HERE / "static"
MAX_REQUEST_BYTES = 80_000_000

templates = Jinja2Templates(directory=HERE / "templates")


@lru_cache(maxsize=256)
def _static_url(name: str) -> str:
    digest = hashlib.sha256((STATIC / name).read_bytes()).hexdigest()[:10]
    return f"/static/{name}?v={digest}"


def _menu(choices: list[Choice]) -> list[tuple[str, list[tuple[int, str]]]]:
    """Category choices as (group label, options). A lone category has no label."""
    result: list[tuple[str, list[tuple[int, str]]]] = []
    for label, members in groupby(choices, key=lambda choice: choice.group or choice.name):
        rows = list(members)
        if len(rows) == 1 and not rows[0].group:
            result.append(("", [(rows[0].id, rows[0].name)]))
        else:
            options = [(row.id, row.name if row.group else f"{row.name}: general") for row in rows]
            result.append((label, options))
    return result


def _title(entry: Entry) -> str:
    """What to call an entry in a list."""
    if entry.source == "sales_report":
        return "Sales report"
    if entry.party:
        return entry.party
    for line in entry.lines:
        if line.description:
            return line.description
    for line in entry.lines:
        if line.category:
            return line.category.name
    return "Receipt" if entry.source == "receipt" else "Entry"


def _paid_with(entry: Entry) -> str:
    parts = [("Cash", entry.paid_cash), ("GCash", entry.paid_gcash), ("Bank", entry.paid_other)]
    return " + ".join(name for name, amount in parts if amount)


def _category_summary(entry: Entry) -> str:
    names: list[str] = []
    for line in entry.lines:
        name = _short_name(line.category)
        if name and name not in names:
            names.append(name)
    return ", ".join(names[:2]) + (f" and {len(names) - 2} more" if len(names) > 2 else "")


def _short_name(category: Category | None) -> str:
    return category.name if category else ""


templates.env.globals.update(
    static=_static_url,
    menu=_menu,
    today=lambda: dates.today(),
    source_names=reports.SOURCE_NAMES,
)
templates.env.filters.update(
    pesos=money.format_pesos,
    signed=lambda value: money.format_pesos(value, sign=True),
    plain=money.format_plain,
    long_day=dates.long_day,
    plain_day=dates.plain_day,
    short_day=dates.short_day,
    moment=dates.in_manila,
    title_of=_title,
    paid_with=_paid_with,
    category_summary=_category_summary,
)


# --- request helpers ----------------------------------------------------------


class LoginRequired(Exception):
    pass


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_files(request: Request) -> FileStore:
    return request.app.state.files


def get_db(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


Db = Annotated[Session, Depends(get_db)]
Files = Annotated[FileStore, Depends(get_files)]
Config = Annotated[Settings, Depends(get_settings)]


def sign_in(request: Request, user: User) -> None:
    request.session.clear()
    request.session.update(user=user.id, epoch=user.session_epoch)


def current_user(request: Request, db: Db) -> User:
    user_id = request.session.get("user")
    user = db.get(User, user_id) if user_id else None
    if user is None or not user.active or user.session_epoch != request.session.get("epoch"):
        raise LoginRequired()
    request.state.user = user
    return user


Me = Annotated[User, Depends(current_user)]


def safe_next(target: str | None) -> str:
    """Only paths on this site, so a link cannot send people elsewhere after signing in."""
    if not target or not target.startswith("/") or target.startswith(("//", "/\\")):
        return "/"
    parts = urlsplit(target)
    if parts.scheme or parts.netloc or any(ord(char) < 32 for char in target):
        return "/"
    return target


def login_redirect(request: Request) -> Response:
    target = request.url.path
    if request.url.query:
        target += f"?{request.url.query}"
    suffix = f"?next={quote(target)}" if request.method == "GET" and target != "/" else ""
    return RedirectResponse(f"/login{suffix}", status_code=303)


def flash(request: Request, text: str) -> None:
    request.session["flash"] = text


def go(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


def new_token() -> str:
    return secrets.token_urlsafe(18)


def render(
    request: Request, template: str, db: Session | None = None, status: int = 200, **values: Any
) -> HTMLResponse:
    user = getattr(request.state, "user", None)
    context: dict[str, Any] = {
        "user": user,
        "waiting": entries.draft_count(db) if db is not None and user else 0,
        "flash": request.session.pop("flash", None),
        **values,
    }
    return templates.TemplateResponse(request, template, context, status_code=status)


def find_entry(entry_id: int, db: Db, _: Me) -> Entry:
    entry = db.get(Entry, entry_id)
    if entry is None:
        raise HTTPException(404)
    return entry


OneEntry = Annotated[Entry, Depends(find_entry)]


# --- safety ---------------------------------------------------------------------


class SafetyMiddleware:
    """Refuses form posts from other sites and oversized uploads, and adds headers."""

    HEADERS = {
        b"content-security-policy": (
            b"default-src 'none'; script-src 'self'; style-src 'self'; "
            b"style-src-attr 'unsafe-inline'; img-src 'self' blob: data:; font-src 'self'; "
            b"connect-src 'self'; manifest-src 'self'; form-action 'self'; "
            b"base-uri 'none'; frame-ancestors 'none'"
        ),
        b"x-content-type-options": b"nosniff",
        b"referrer-policy": b"same-origin",
        b"cross-origin-opener-policy": b"same-origin",
    }

    def __init__(self, app: ASGIApp, production: bool) -> None:
        self.app = app
        self.production = production

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path: str = scope["path"]

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = message["headers"] = list(message.get("headers", []))
                present = {name.lower() for name, _ in headers}
                extra = dict(self.HEADERS)
                if self.production:
                    extra[b"strict-transport-security"] = b"max-age=31536000"
                if path.startswith("/static/"):
                    # Only addresses that carry the file's fingerprint can be kept for good.
                    fixed = b"v=" in scope["query_string"]
                    extra[b"cache-control"] = (
                        b"public, max-age=31536000, immutable" if fixed else b"no-cache"
                    )
                else:
                    extra[b"cache-control"] = b"no-store"
                headers.extend(item for item in extra.items() if item[0] not in present)
            await send(message)

        problem = self._problem(scope)
        if problem:
            await problem(scope, receive, send_with_headers)
            return
        await self.app(scope, receive, send_with_headers)

    @staticmethod
    def _problem(scope: Scope) -> Response | None:
        if scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return None
        headers = dict(scope["headers"])
        site = headers.get(b"sec-fetch-site")
        origin = headers.get(b"origin")
        if site is not None:
            same_site = site in (b"same-origin", b"none")
        else:  # older browsers: compare the sending page's address with ours
            host = headers.get(b"host", b"").decode("latin-1")
            same_site = origin is None or urlsplit(origin.decode("latin-1")).netloc == host
        if not same_site:
            return PlainTextResponse("This form was sent from another website.", 403)
        length = headers.get(b"content-length")
        if length is None and b"transfer-encoding" in headers:
            return PlainTextResponse("The size of the upload is missing.", 411)
        if length is not None and (not length.isdigit() or int(length) > MAX_REQUEST_BYTES):
            return PlainTextResponse("That upload is too big.", 413)
        return None
