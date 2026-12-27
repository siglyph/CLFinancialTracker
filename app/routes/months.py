"""The month and year pages, and the spreadsheet export."""

from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from app import dates
from app.services import reports
from app.services.reports import DayTotals, MonthReport
from app.web import Db, Me, go, render

router = APIRouter()


def _month(text: str) -> date:
    first = dates.parse_month(text)
    if first is None or first > dates.today():
        raise HTTPException(404)
    return first


def _nice_step(top: int) -> int:
    """A round gridline step, in centavos, giving two to four lines up to `top`."""
    step = 100_00
    while True:
        for factor in (1, 2, 5):
            if step * factor * 4 >= top:
                return step * factor
        step *= 10


def _short(centavos: int) -> str:
    pesos = centavos // 100
    if pesos >= 1_000_000:
        return f"₱{pesos / 1_000_000:g}M"
    return f"₱{pesos // 1000}k" if pesos >= 10_000 else f"₱{pesos:,}"


def chart(days: list[DayTotals]) -> dict[str, object]:
    """Sizes for the daily chart: money in goes up, money out goes down, one scale."""
    top_in = max((max(day.money_in, 0) for day in days), default=0)
    top_out = max((max(day.money_out, 0) for day in days), default=0)
    if not top_in and not top_out:
        return {"empty": True}
    step = _nice_step(max(top_in, top_out))
    above = -(-top_in // step) * step
    below = -(-top_out // step) * step
    span = above + below
    return {
        "empty": False,
        "zero": above / span * 100,
        "lines": [
            {"at": (above - value) / span * 100, "label": _short(abs(value))}
            for value in range(-below, above + step, step)
        ],
        "bars": [
            {
                "day": day.day,
                "money_in": day.money_in,
                "money_out": day.money_out,
                "up": max(day.money_in, 0) / span * 100,
                "down": max(day.money_out, 0) / span * 100,
            }
            for day in days
        ],
    }


@router.get("/month")
def this_month(_: Me, month: str = "") -> Response:
    first = dates.parse_month(month) or dates.today().replace(day=1)
    return go(f"/month/{min(first, dates.today()):%Y-%m}")


@router.get("/month/{text}")
def month_page(request: Request, text: str, db: Db, _: Me) -> Response:
    first = _month(text)
    report: MonthReport = reports.month_report(db, first)
    after = dates.add_months(first, 1)
    return render(
        request,
        "month.html",
        db,
        report=report,
        chart=chart(report.days),
        before=dates.add_months(first, -1),
        after=after if after <= dates.today() else None,
        section="month",
    )


@router.get("/month/{text}/export.csv")
def export(text: str, db: Db, _: Me) -> Response:
    first = _month(text)
    content = reports.export_csv(db, first, dates.month_end(first))
    return Response(
        content,
        media_type="text/csv; charset=utf-8",
        headers={"content-disposition": f'attachment; filename="chateau-leonor-{first:%Y-%m}.csv"'},
    )


@router.get("/year/{year}")
def year_page(request: Request, year: int, db: Db, _: Me) -> Response:
    this_year = dates.today().year
    if not dates.EARLIEST.year <= year <= this_year:
        raise HTTPException(404)
    months = reports.year_report(db, year)
    total = reports.Totals(
        sum(row.money_in for _, row in months), sum(row.money_out for _, row in months)
    )
    return render(
        request,
        "year.html",
        db,
        year=year,
        months=[(first, row) for first, row in months if first <= dates.today()],
        total=total,
        section="month",
    )


@router.get("/year/{year}/export.csv")
def export_year(year: int, db: Db, _: Me) -> Response:
    if not dates.EARLIEST.year <= year <= dates.today().year:
        raise HTTPException(404)
    content = reports.export_csv(db, date(year, 1, 1), date(year, 12, 31))
    return Response(
        content,
        media_type="text/csv; charset=utf-8",
        headers={"content-disposition": f'attachment; filename="chateau-leonor-{year}.csv"'},
    )
