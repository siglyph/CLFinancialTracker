from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import select

from app import dates
from app.db import make_engine, make_session_factory, migrate
from app.models import Category
from app.services import users
from app.services.files import FileStore
from app.services.seed import seed_categories

SAMPLE = Path(__file__).parent.parent / "docs/samples/Report_2026_06_19.csv"
TODAY = date(2026, 6, 20)


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    """Tests run on June 20, 2026, the day after the sample report."""
    monkeypatch.setattr(dates, "today", lambda: TODAY)


@pytest.fixture
def factory(tmp_path):
    engine = make_engine(tmp_path / "books.db")
    migrate(engine)
    session_factory = make_session_factory(engine)
    with session_factory() as session:
        seed_categories(session)
    yield session_factory
    engine.dispose()


@pytest.fixture
def session(factory):
    with factory() as active:
        yield active


@pytest.fixture
def files(tmp_path):
    root = tmp_path / "files"
    root.mkdir()
    return FileStore(root)


@pytest.fixture
def user(session):
    return users.create(session, "Jude", "jude", "correct horse")


@pytest.fixture
def category(session):
    """category('out', 'Food', 'Employees') -> its id"""

    def find(kind: str, name: str, child: str | None = None) -> int:
        parent = session.scalar(
            select(Category).where(
                Category.kind == kind, Category.name == name, Category.parent_id.is_(None)
            )
        )
        if child is None:
            return parent.id
        return next(item.id for item in parent.children if item.name == child)

    return find
