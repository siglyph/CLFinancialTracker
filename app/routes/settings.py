"""Categories, people, password and backups."""

import tempfile
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app import dates
from app.models import IN, OUT, Category, User
from app.services import backup, categories, users
from app.services.categories import CategoryError
from app.services.users import UserError
from app.web import Config, Db, Me, flash, go, render, sign_in

router = APIRouter(prefix="/settings")
Text = Annotated[str, Form()]


@router.get("")
def settings_page(request: Request, db: Db, settings: Config, _: Me) -> Response:
    return render(
        request,
        "settings.html",
        db,
        section="settings",
        settings=settings,
        last_backup=backup.latest(settings),
        people=users.active_users(db),
    )


# --- categories -----------------------------------------------------------------------


def _categories_page(
    request: Request, db: Session, status: int = 200, problem: str = ""
) -> Response:
    return render(
        request,
        "categories.html",
        db,
        status,
        section="settings",
        problem=problem,
        groups=[
            (IN, "Money in", categories.tree(db, IN)),
            (OUT, "Money out", categories.tree(db, OUT)),
        ],
    )


@router.get("/categories")
def categories_page(request: Request, db: Db, _: Me) -> Response:
    return _categories_page(request, db)


@router.post("/categories")
def add_category(
    request: Request, db: Db, _: Me, kind: Text = "", name: Text = "", parent: Text = ""
) -> Response:
    try:
        added = categories.add(db, kind, name, int(parent) if parent.isdecimal() else None)
    except CategoryError as exc:
        return _categories_page(request, db, 422, str(exc))
    flash(request, f"Added “{added.full_name}”.")
    return go(f"/settings/categories#c{added.id}")


def _category(db: Session, category_id: int) -> Category:
    category = db.get(Category, category_id)
    if category is None:
        raise HTTPException(404)
    return category


@router.post("/categories/{category_id}")
def update_category(
    request: Request,
    category_id: int,
    db: Db,
    _: Me,
    name: Text = "",
    keywords: Annotated[str | None, Form()] = None,
) -> Response:
    category = _category(db, category_id)
    try:
        categories.update(db, category, name, keywords)
    except CategoryError as exc:
        return _categories_page(request, db, 422, str(exc))
    flash(request, f"Saved “{category.full_name}”.")
    return go(f"/settings/categories#c{category.id}")


@router.post("/categories/{category_id}/hide")
def hide_category(request: Request, category_id: int, db: Db, _: Me) -> Response:
    category = _category(db, category_id)
    categories.set_archived(db, category, True)
    flash(request, f"“{category.full_name}” is hidden. Old entries keep it.")
    return go(f"/settings/categories#c{category.id}")


@router.post("/categories/{category_id}/show")
def show_category(request: Request, category_id: int, db: Db, _: Me) -> Response:
    category = _category(db, category_id)
    categories.set_archived(db, category, False)
    flash(request, f"“{category.full_name}” is back.")
    return go(f"/settings/categories#c{category.id}")


# --- people -----------------------------------------------------------------------------


def _people_page(request: Request, db: Session, status: int = 200, **values: Any) -> Response:
    context = {"problem": "", "problem_at": "", "display_name": "", "username": "", **values}
    return render(
        request,
        "people.html",
        db,
        status,
        section="settings",
        people=users.active_users(db),
        **context,
    )


@router.get("/people")
def people_page(request: Request, db: Db, _: Me) -> Response:
    return _people_page(request, db)


@router.post("/people")
def add_person(
    request: Request,
    db: Db,
    _: Me,
    display_name: Text = "",
    username: Text = "",
    password: Text = "",
) -> Response:
    try:
        person = users.create(db, display_name, username, password)
    except UserError as exc:
        return _people_page(
            request,
            db,
            422,
            problem=str(exc),
            problem_at="add",
            display_name=display_name[:60],
            username=username[:40],
        )
    flash(request, f"{person.display_name} can sign in now as “{person.username}”.")
    return go("/settings/people")


@router.post("/people/me/password")
def change_password(
    request: Request, db: Db, me: Me, current: Text = "", password: Text = ""
) -> Response:
    try:
        users.change_password(db, me, current, password)
    except UserError as exc:
        return _people_page(request, db, 422, problem=str(exc), problem_at="me")
    sign_in(request, me)
    flash(request, "Password changed. Your other devices are signed out.")
    return go("/settings/people")


def _person(db: Session, user_id: int) -> User:
    person = db.get(User, user_id)
    if person is None or not person.active:
        raise HTTPException(404)
    return person


@router.post("/people/{user_id}/password")
def reset_password(request: Request, user_id: int, db: Db, me: Me, password: Text = "") -> Response:
    person = _person(db, user_id)
    if person.id == me.id:
        raise HTTPException(409)  # changing your own needs the current password
    try:
        users.reset_password(db, person, password)
    except UserError as exc:
        return _people_page(request, db, 422, problem=str(exc), problem_at=f"p{person.id}")
    flash(request, f"{person.display_name} has a new password.")
    return go("/settings/people")


@router.post("/people/{user_id}/remove")
def remove_person(request: Request, user_id: int, db: Db, me: Me) -> Response:
    person = _person(db, user_id)
    try:
        users.remove(db, person, me)
    except UserError as exc:
        return _people_page(request, db, 422, problem=str(exc), problem_at=f"p{person.id}")
    flash(request, f"{person.display_name} can no longer sign in. Their entries stay.")
    return go("/settings/people")


# --- backup -------------------------------------------------------------------------------


@router.post("/backup")
def download_backup(settings: Config, _: Me) -> Response:
    folder = Path(tempfile.mkdtemp(prefix="cl-books-"))
    target = folder / "backup.zip"

    def tidy() -> None:
        target.unlink(missing_ok=True)
        folder.rmdir()

    try:
        backup.write_archive(settings, target)
    except BaseException:
        tidy()
        raise
    return FileResponse(
        target,
        media_type="application/zip",
        filename=f"chateau-leonor-books-{dates.today()}.zip",
        background=BackgroundTask(tidy),
    )
