"""Puts the app together. Start it with `uv run cl-books`."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.middleware.sessions import SessionMiddleware

from app.config import Settings, load_settings
from app.db import make_engine, make_session_factory, migrate, revisions
from app.routes import auth, capture, days, entries, months, settings
from app.services import backup, receipts, users
from app.services.files import FileStore
from app.services.receipts import ClaudeReceiptReader, ReceiptReader
from app.services.seed import seed_categories
from app.web import STATIC, LoginRequired, SafetyMiddleware, login_redirect, render

log = logging.getLogger("app")

ERRORS = {
    403: ("Not allowed", "You cannot do that from here."),
    404: ("Not found", "There is nothing at this address. It may have been mistyped."),
    409: ("That is out of date", "This changed since you opened it. Go back and look again."),
    422: ("Something was missing", "Go back and check what you filled in."),
}


async def _keep_backing_up(config: Settings) -> None:
    while True:
        await asyncio.sleep(3600)
        try:
            await asyncio.to_thread(backup.daily_backup, config)
        except Exception:
            log.exception("The daily backup failed")


def create_app(config: Settings | None = None, reader: ReceiptReader | None = None) -> FastAPI:
    config = config or load_settings()
    if config.production and not config.setup_code:
        log.warning("SETUP_CODE is not set, so the first account cannot be created.")
    if reader is None and config.can_read_receipts:
        reader = ClaudeReceiptReader(config.anthropic_api_key, config.claude_model)

    engine = make_engine(config.database_path)
    session_factory = make_session_factory(engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        current, newest = revisions(engine)
        if current != newest:
            if current is not None:
                backup.before_upgrade(config)
            migrate(engine)
        with session_factory() as session:
            seed_categories(session)
            receipts.recover_interrupted(session)
        backup.daily_backup(config)
        task = asyncio.create_task(_keep_backing_up(config))
        yield
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        engine.dispose()

    app = FastAPI(
        title="Chateau Leonor", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    app.state.settings = config
    app.state.session_factory = session_factory
    app.state.files = FileStore(config.files_dir)
    app.state.reader = reader
    app.state.throttle = users.LoginThrottle()

    app.add_middleware(
        SessionMiddleware,
        secret_key=config.secret_key,
        session_cookie="cl_books",
        max_age=60 * 60 * 24 * 90,
        same_site="lax",
        https_only=config.production,
    )
    app.add_middleware(SafetyMiddleware, production=config.production)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    for module in (auth, days, capture, entries, months, settings):
        app.include_router(module.router)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        with engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1")
        return {"status": "ok"}

    @app.exception_handler(LoginRequired)
    async def need_login(request: Request, _: LoginRequired) -> Response:
        return login_redirect(request)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> Response:
        title, text = ERRORS.get(exc.status_code, ("That did not work", "Go back and try again."))
        return render(request, "error.html", status=exc.status_code, title=title, text=text)

    @app.exception_handler(RequestValidationError)
    async def bad_request(request: Request, exc: RequestValidationError) -> Response:
        # A mistyped address such as /entries/abc is "not found", not a form problem.
        in_path = any(error["loc"][0] == "path" for error in exc.errors())
        return await http_error(request, HTTPException(404 if in_path else 422))

    return app


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    config = load_settings()
    port = int(os.environ.get("PORT", "8000"))
    if not config.production:
        print(f"\n  Chateau Leonor is running. Open http://localhost:{port}\n")
    uvicorn.run(
        create_app(config),
        # Listen on all addresses so a phone on the same Wi-Fi can open it.
        host=os.environ.get("HOST", "0.0.0.0"),
        port=port,
        proxy_headers=config.production,
        forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"),
        log_level="info",
    )


if __name__ == "__main__":
    run()
