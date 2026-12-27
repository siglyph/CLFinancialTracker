"""One day: what came in, what went out, and the cash drawer."""

from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app import dates
from app.money import MoneyError, format_plain, parse_pesos
from app.services import cash, reports
from app.services.cash import CashError, DrawerDay
from app.web import Db, Me, flash, go, render

router = APIRouter()
Text = Annotated[str, Form()]


def _page(request: Request, db: Session, day: Any, status: int = 200, **cash_form: Any) -> Response:
    drawer = cash.drawer(db, day)
    form = {
        "opening": format_plain(drawer.opening) if drawer.count or drawer.opening else "",
        "taken_out": format_plain(drawer.taken_out) if drawer.taken_out else "",
        "counted": format_plain(drawer.count.counted) if drawer.count else "",
        "note": drawer.count.note if drawer.count else "",
        "problem": "",
        **cash_form,
    }
    return render(
        request,
        "day.html",
        db,
        status,
        report=reports.day_report(db, day),
        drawer=drawer,
        cash_form=form,
        before=day - timedelta(days=1),
        after=day + timedelta(days=1) if day < dates.today() else None,
        section="today" if day == dates.today() else "",
    )


@router.get("/")
def today(request: Request, db: Db, _: Me) -> Response:
    return _page(request, db, dates.today())


@router.get("/day")
def choose_day(date: str, _: Me) -> Response:
    day = dates.parse_date(date)
    return go(f"/day/{day}" if day else "/")


@router.get("/day/{text}")
def day_page(request: Request, text: str, db: Db, _: Me) -> Response:
    day = dates.parse_date(text)
    if day is None or day > dates.today():
        raise HTTPException(404)
    return _page(request, db, day)


def _result(drawer: DrawerDay) -> str:
    if not drawer.difference:
        return "The drawer is right."
    return "Count saved. The drawer does not match; see below."


@router.post("/day/{text}/cash")
def save_cash(
    request: Request,
    text: str,
    db: Db,
    me: Me,
    opening: Text = "",
    taken_out: Text = "",
    counted: Text = "",
    note: Text = "",
) -> Response:
    day = dates.parse_date(text)
    if day is None:
        raise HTTPException(404)
    typed = {"opening": opening, "taken_out": taken_out, "counted": counted, "note": note}
    try:
        drawer = cash.save_count(
            db,
            me,
            day,
            parse_pesos(opening) if opening.strip() else 0,
            parse_pesos(taken_out) if taken_out.strip() else 0,
            parse_pesos(counted),
            note,
        )
    except (MoneyError, CashError) as exc:
        return _page(request, db, day, 422, **{**typed, "problem": str(exc)})
    flash(request, _result(drawer))
    return go(f"/day/{day}#drawer")
