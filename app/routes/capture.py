"""Adding things: receipt photos and sales reports."""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, File, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response

from app.models import DRAFT, RECEIPT, SCAN_FAILED, SCAN_NONE, Entry
from app.services import receipts, sales_report
from app.services.files import MAX_PHOTO_BYTES, FileStore, PhotoError
from app.services.sales_report import ReportError
from app.web import Db, Files, Me, OneEntry, flash, go, render

router = APIRouter()
MAX_REPORTS = 62  # two months at once, for catching up


@router.get("/add")
def add_page(request: Request, db: Db, _: Me) -> Response:
    return render(
        request, "add.html", db, section="add", can_read=request.app.state.reader is not None
    )


# --- receipts -------------------------------------------------------------------


@router.get("/scan")
def scan_page(request: Request, db: Db, _: Me) -> Response:
    return render(
        request,
        "scan.html",
        db,
        section="add",
        can_read=request.app.state.reader is not None,
        problem="",
    )


def _start(
    request: Request, tasks: BackgroundTasks, files: FileStore, db: Db, entry: Entry
) -> None:
    """Read the receipt after the page is sent, so the phone is not kept waiting."""
    receipts.start_reading(db, entry)
    tasks.add_task(
        receipts.read_into_draft,
        request.app.state.session_factory,
        files,
        request.app.state.reader,
        entry.id,
    )


@router.post("/scan")
def scan(
    request: Request,
    tasks: BackgroundTasks,
    db: Db,
    files: Files,
    me: Me,
    photos: Annotated[list[UploadFile] | None, File()] = None,
) -> Response:
    wants_json = "application/json" in request.headers.get("accept", "")
    chosen = [photo for photo in photos or [] if photo.filename]
    try:
        if not chosen:
            raise PhotoError("Take or choose a photo first.")
        if len(chosen) > receipts.MAX_PHOTOS:
            raise PhotoError(f"Use {receipts.MAX_PHOTOS} photos or fewer for one receipt.")
        read = [(photo.filename or "", photo.file.read(MAX_PHOTO_BYTES + 1)) for photo in chosen]
        entry = receipts.create_draft(db, files, me, read)
    except PhotoError as exc:
        if wants_json:
            return JSONResponse({"problem": str(exc)}, 422)
        return render(
            request,
            "scan.html",
            db,
            422,
            section="add",
            can_read=request.app.state.reader is not None,
            problem=str(exc),
        )
    if request.app.state.reader is not None:
        _start(request, tasks, files, db, entry)
    target = f"/entries/{entry.id}/check"
    return JSONResponse({"go": target}) if wants_json else go(target)


@router.get("/entries/{entry_id}/scan-state")
def scan_state(entry: OneEntry) -> dict[str, str]:
    return {"state": entry.scan_state}


@router.post("/entries/{entry_id}/read")
def read_again(
    request: Request, tasks: BackgroundTasks, entry: OneEntry, db: Db, files: Files
) -> Response:
    ready = entry.source == RECEIPT and entry.status == DRAFT and request.app.state.reader
    if not ready:
        raise HTTPException(409)
    if entry.scan_state in (SCAN_FAILED, SCAN_NONE):
        _start(request, tasks, files, db, entry)
    return go(f"/entries/{entry.id}/check")


@router.post("/entries/{entry_id}/type-instead")
def type_instead(entry: OneEntry, db: Db) -> Response:
    receipts.stop_reading(db, entry)
    return go(f"/entries/{entry.id}/check")


# --- sales reports ----------------------------------------------------------------


@router.get("/import")
def import_page(request: Request, db: Db, _: Me) -> Response:
    return render(request, "import.html", db, section="add", problems=[])


@router.post("/import")
def import_reports(
    request: Request,
    db: Db,
    files: Files,
    me: Me,
    reports: Annotated[list[UploadFile] | None, File()] = None,
) -> Response:
    chosen = [report for report in reports or [] if report.filename]
    problems: list[str] = []
    made: list[Entry] = []
    if not chosen:
        problems.append("Choose the report file first.")
    elif len(chosen) > MAX_REPORTS:
        problems.append(f"Choose {MAX_REPORTS} files or fewer at a time.")
    else:
        for upload in chosen:
            name = upload.filename or "report.csv"
            content = upload.file.read(sales_report.MAX_BYTES + 1)
            try:
                made.append(sales_report.import_report(db, files, me, name, content))
            except ReportError as exc:
                problems.append(f"{name}: {exc}" if len(chosen) > 1 else str(exc))
    if problems:
        if made:
            problems.append(f"{len(made)} other report(s) were read and are waiting to be checked.")
        return render(request, "import.html", db, 422, section="add", problems=problems)
    if len(made) == 1:
        return go(f"/entries/{made[0].id}/check")
    flash(request, f"{len(made)} reports read. Check each one to add it to the books.")
    return go("/waiting")
