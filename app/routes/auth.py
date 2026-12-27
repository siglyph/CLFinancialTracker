"""Signing in and out, and creating the first account."""

import hmac
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import Response

from app.services import users
from app.services.users import UserError
from app.web import Config, Db, go, render, safe_next, sign_in

router = APIRouter()
Text = Annotated[str, Form()]


@router.get("/login")
def login_page(request: Request, db: Db, next: str = "/") -> Response:
    if not users.any_users(db):
        return go("/setup")
    return render(request, "login.html", next=safe_next(next), username="", problem="")


@router.post("/login")
def login(
    request: Request, db: Db, username: Text = "", password: Text = "", next: Text = "/"
) -> Response:
    throttle: users.LoginThrottle = request.app.state.throttle
    address = request.client.host if request.client else "unknown"
    keys = (f"name:{username.strip().lower()[:60]}", f"address:{address}")

    def again(problem: str, status: int) -> Response:
        return render(
            request,
            "login.html",
            status=status,
            next=safe_next(next),
            username=username[:60],
            problem=problem,
        )

    if throttle.blocked(*keys):
        return again("Too many wrong tries. Wait 10 minutes, then try again.", 429)
    user = users.authenticate(db, username, password)
    if user is None:
        throttle.failed(*keys)
        return again("That username and password do not match.", 401)
    throttle.succeeded(*keys)
    sign_in(request, user)
    return go(safe_next(next))


@router.post("/logout")
def logout(request: Request) -> Response:
    request.session.clear()
    return go("/login")


@router.get("/setup")
def setup_page(request: Request, db: Db, settings: Config) -> Response:
    if users.any_users(db):
        return go("/login")
    return render(
        request, "setup.html", settings=settings, problem="", display_name="", username=""
    )


@router.post("/setup")
def setup(
    request: Request,
    db: Db,
    settings: Config,
    display_name: Text = "",
    username: Text = "",
    password: Text = "",
    code: Text = "",
) -> Response:
    if users.any_users(db):
        return go("/login")

    def again(problem: str, status: int) -> Response:
        return render(
            request,
            "setup.html",
            status=status,
            settings=settings,
            problem=problem,
            display_name=display_name[:60],
            username=username[:40],
        )

    # On the internet, only the person who set up the server may claim the books.
    if settings.production:
        throttle: users.LoginThrottle = request.app.state.throttle
        if throttle.blocked("setup"):
            return again("Too many wrong tries. Wait 10 minutes, then try again.", 429)
        right = settings.setup_code and hmac.compare_digest(
            code.strip().encode(), settings.setup_code.encode()
        )
        if not right:
            throttle.failed("setup")
            return again("That setup code is not right. It is the SETUP_CODE on the server.", 403)
    try:
        user = users.create(db, display_name, username, password)
    except UserError as exc:
        return again(str(exc), 422)
    sign_in(request, user)
    return go("/")
