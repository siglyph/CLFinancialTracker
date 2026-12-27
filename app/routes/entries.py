"""Typing, checking, viewing, changing and finding entries."""

from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app import dates
from app.forms import MAX_LINES, METHODS, EntryForm, has_paper
from app.models import (
    CONFIRMED,
    DRAFT,
    IN,
    OUT,
    SCAN_FAILED,
    SCAN_READING,
    VOID,
    Attachment,
    Entry,
)
from app.services import categories, entries
from app.services.entries import EntryConflict, EntryError, Filters
from app.web import Db, Files, Me, OneEntry, flash, go, new_token, render

router = APIRouter()


async def form_data(request: Request) -> FormData:
    return await request.form(max_fields=MAX_LINES * 5 + 50)


Posted = Depends(form_data)


def _form_page(
    request: Request,
    db: Session,
    template_mode: str,
    kind: str,
    form: EntryForm,
    entry: Entry | None = None,
    status: int = 200,
) -> Response:
    keep = [row.category_id for row in form.rows]
    context: dict[str, Any] = {}
    if entry is not None and template_mode == "check":
        day = dates.parse_date(form.date) or entry.business_date
        context["same_day_reports"] = entries.other_reports_for_day(db, entry, day)
        context["duplicates"] = [
            other
            for other in entries.possible_duplicates(db, entry)
            if other not in context["same_day_reports"]
        ]
    return render(
        request,
        "entry_form.html",
        db,
        status,
        mode=template_mode,
        kind=kind,
        form=form,
        entry=entry,
        choices=categories.choices(db, kind, keep),
        methods=METHODS,
        paper=has_paper(entry),
        section="add" if template_mode == "new" else "entries",
        **context,
    )


# --- new ---------------------------------------------------------------------------


@router.get("/entries/new")
def new_page(request: Request, db: Db, _: Me, kind: str = OUT, date: str = "") -> Response:
    if kind not in (IN, OUT):
        raise HTTPException(404)
    day = dates.parse_date(date)
    if day is None or day > dates.today():
        day = dates.today()
    form = EntryForm(date=day.isoformat(), token=new_token())
    return _form_page(request, db, "new", kind, form)


@router.post("/entries/new")
def create(request: Request, db: Db, me: Me, data: FormData = Posted) -> Response:
    kind = data.get("kind")
    if kind not in (IN, OUT):
        raise HTTPException(422)
    form = EntryForm.from_request(data)
    parsed = form.read()
    if parsed is not None:
        try:
            entry = entries.create_manual(db, me, kind, parsed, form.token)
        except EntryError as exc:
            form.problems = exc.messages
        else:
            flash(request, "Saved.")
            if data.get("then") == "another":
                return go(f"/entries/new?kind={kind}&date={entry.business_date}")
            return go(f"/day/{entry.business_date}")
    return _form_page(request, db, "new", kind, form, status=422)


# --- checking a draft ----------------------------------------------------------------


@router.get("/waiting")
def waiting(request: Request, db: Db, _: Me) -> Response:
    return render(request, "waiting.html", db, drafts=entries.drafts(db), section="entries")


@router.get("/entries/{entry_id}/check")
def check_page(request: Request, entry: OneEntry, db: Db) -> Response:
    if entry.status != DRAFT:
        return go(f"/entries/{entry.id}")
    if entry.scan_state in (SCAN_READING, SCAN_FAILED):
        return render(
            request,
            "reading.html",
            db,
            entry=entry,
            section="add",
            can_read=request.app.state.reader is not None,
        )
    return _form_page(request, db, "check", entry.kind, EntryForm.from_entry(entry), entry)


@router.post("/entries/{entry_id}/check")
def check(request: Request, entry: OneEntry, db: Db, me: Me, data: FormData = Posted) -> Response:
    form = EntryForm.from_request(data)
    parsed = form.read()
    later = data.get("then") == "later"
    status = 422
    if parsed is not None:
        try:
            if later:
                entries.save_draft(db, me, entry, parsed, form.version)
                flash(request, "Kept for later. It is not in the books yet.")
                return go("/waiting")
            entries.confirm(
                db,
                me,
                entry,
                parsed,
                form.version,
                same_day=str(data.get("same_day", "")),
            )
        except EntryConflict as exc:
            return _conflict(request, db, entry, exc, was_draft=True)
        except EntryError as exc:
            db.rollback()
            form.problems = exc.messages
        else:
            return _after_check(request, db, entry)
    if entry.status != DRAFT:
        return go(f"/entries/{entry.id}")
    return _form_page(request, db, "check", entry.kind, form, entry, status)


def _after_check(request: Request, db: Session, entry: Entry) -> Response:
    left = [draft for draft in entries.drafts(db) if draft.scan_state != SCAN_READING]
    if left:
        flash(request, f"Saved. {len(left)} more to check; here is the next one.")
        return go(f"/entries/{left[0].id}/check")
    flash(request, "Saved in the books.")
    return go(f"/day/{entry.business_date}")


def _conflict(
    request: Request, db: Session, entry: Entry, problem: EntryConflict, *, was_draft: bool
) -> Response:
    db.rollback()
    db.refresh(entry)
    if entry.status == VOID or (was_draft and entry.status != DRAFT):
        return go(f"/entries/{entry.id}")
    form = EntryForm.from_entry(entry)
    form.problems = problem.messages
    mode = "check" if entry.status == DRAFT else "edit"
    return _form_page(request, db, mode, entry.kind, form, entry, 409)


# --- one entry -----------------------------------------------------------------------


@router.get("/entries/{entry_id}")
def entry_page(request: Request, entry: OneEntry, db: Db) -> Response:
    if entry.status == DRAFT:
        return go(f"/entries/{entry.id}/check")
    return render(request, "entry.html", db, entry=entry, section="entries", problem="")


@router.get("/entries/{entry_id}/edit")
def edit_page(request: Request, entry: OneEntry, db: Db) -> Response:
    if entry.status != CONFIRMED:
        return go(f"/entries/{entry.id}")
    return _form_page(request, db, "edit", entry.kind, EntryForm.from_entry(entry), entry)


@router.post("/entries/{entry_id}/edit")
def edit(request: Request, entry: OneEntry, db: Db, me: Me, data: FormData = Posted) -> Response:
    form = EntryForm.from_request(data)
    parsed = form.read()
    if parsed is not None:
        try:
            entries.edit(db, me, entry, parsed, form.version)
        except EntryConflict as exc:
            return _conflict(request, db, entry, exc, was_draft=False)
        except EntryError as exc:
            db.rollback()
            form.problems = exc.messages
        else:
            flash(request, "Changes saved.")
            return go(f"/entries/{entry.id}")
    return _form_page(request, db, "edit", entry.kind, form, entry, 422)


@router.post("/entries/{entry_id}/remove")
def remove(request: Request, entry: OneEntry, db: Db, me: Me) -> Response:
    was_draft = entry.status == DRAFT
    try:
        entries.void(db, me, entry)
    except EntryConflict:
        flash(request, "This changed a moment ago. Look at it again before removing it.")
        return go(f"/entries/{entry.id}")
    if was_draft:
        flash(request, f"Discarded. It is under Entries, Removed, as No. {entry.id}.")
        return go("/waiting" if entries.draft_count(db) else "/")
    flash(request, "Removed from the books. You can bring it back from this page.")
    return go(f"/entries/{entry.id}")


@router.post("/entries/{entry_id}/restore")
def restore(request: Request, entry: OneEntry, db: Db, me: Me) -> Response:
    try:
        entries.restore(db, me, entry)
    except EntryError as exc:
        db.rollback()
        return render(
            request, "entry.html", db, 409, entry=entry, section="entries", problem=str(exc)
        )
    flash(request, "Brought back.")
    return go(f"/entries/{entry.id}")


@router.get("/files/{file_id}")
def attachment(file_id: int, db: Db, files: Files, _: Me) -> Response:
    item = db.get(Attachment, file_id)
    if item is None:
        raise HTTPException(404)
    path = files.path(item.stored_name)
    if not path.is_file():
        raise HTTPException(404)
    if item.kind == "photo":
        headers = {"cache-control": "private, max-age=86400"}
        return FileResponse(path, media_type="image/jpeg", headers=headers)
    return FileResponse(path, media_type="text/csv", filename=item.original_name)


# --- finding ---------------------------------------------------------------------------


@router.get("/entries")
def list_page(
    request: Request,
    db: Db,
    _: Me,
    q: str = "",
    kind: str = "",
    category: str = "",
    start: str = "",
    end: str = "",
    status: str = CONFIRMED,
    page: int = 1,
) -> Response:
    filters = Filters(
        text=q.strip()[:100],
        kind=kind if kind in (IN, OUT) else "",
        category_id=int(category) if category.isdecimal() else None,
        start=dates.parse_date(start),
        end=dates.parse_date(end),
        status=VOID if status == VOID else CONFIRMED,
        page=max(page, 1),
    )
    rows, count, money_in, money_out = entries.search(db, filters)
    pages = max((count + filters.page_size - 1) // filters.page_size, 1)
    if filters.page > pages:
        filters.page = pages
        rows, count, money_in, money_out = entries.search(db, filters)
    query = {
        "q": filters.text,
        "kind": filters.kind,
        "category": filters.category_id or "",
        "start": filters.start or "",
        "end": filters.end or "",
        "status": VOID if filters.status == VOID else "",
    }
    used = {name: value for name, value in query.items() if value}
    menus = {
        name: categories.choices(db, value, [filters.category_id])
        for name, value in (("Money in", IN), ("Money out", OUT))
    }
    return render(
        request,
        "entries.html",
        db,
        rows=rows,
        count=count,
        money_in=money_in,
        money_out=money_out,
        filters=filters,
        filtered=bool(used),
        pages=pages,
        base_query=urlencode(used),
        category_menus=menus,
        section="entries",
    )
