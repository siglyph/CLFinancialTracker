"""Database tables. See DESIGN.md for how they fit together."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.dates import now_utc

IN, OUT = "in", "out"
DRAFT, CONFIRMED, VOID = "draft", "confirmed", "void"
MANUAL, RECEIPT, SALES_REPORT = "manual", "receipt", "sales_report"
SCAN_NONE, SCAN_READING, SCAN_DONE, SCAN_FAILED = "none", "reading", "done", "failed"


class UtcDateTime(TypeDecorator[datetime]):
    """SQLite has no time zones; store UTC and hand back aware values."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        return value.astimezone(UTC).replace(tzinfo=None) if value else None

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        return value.replace(tzinfo=UTC) if value else None


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UtcDateTime, dict[str, Any]: JSON, list[str]: JSON}


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(40), unique=True)
    display_name: Mapped[str] = mapped_column(String(60))
    password_hash: Mapped[str] = mapped_column(String(200))
    active: Mapped[bool] = mapped_column(default=True)
    # Goes up when the password changes or the person is removed, which signs
    # out every device that still holds an older cookie.
    session_epoch: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[datetime] = mapped_column(default=now_utc)


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (CheckConstraint("kind IN ('in','out')", name="category_kind"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(3))
    name: Mapped[str] = mapped_column(String(60))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    position: Mapped[int] = mapped_column(default=0)
    # Comma-separated words that suggest this category, e.g. "kubo, cottage".
    keywords: Mapped[str] = mapped_column(String(300), default="")
    archived: Mapped[bool] = mapped_column(default=False)

    parent: Mapped[Category | None] = relationship(remote_side=[id], back_populates="children")
    children: Mapped[list[Category]] = relationship(
        back_populates="parent", order_by="Category.position, Category.id"
    )

    @property
    def full_name(self) -> str:
        return f"{self.parent.name} › {self.name}" if self.parent else self.name


class Entry(Base):
    __tablename__ = "entries"
    __table_args__ = (
        CheckConstraint("kind IN ('in','out')", name="entry_kind"),
        CheckConstraint("status IN ('draft','confirmed','void')", name="entry_status"),
        CheckConstraint(
            "status != 'confirmed' OR (total > 0 AND paid_cash + paid_gcash + paid_other = total)",
            name="entry_confirmed_balances",
        ),
        CheckConstraint(
            "paid_cash >= 0 AND paid_gcash >= 0 AND paid_other >= 0", name="entry_paid_positive"
        ),
        Index("ix_entries_status_date", "status", "business_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(10))
    source: Mapped[str] = mapped_column(String(15))
    business_date: Mapped[date] = mapped_column(Date)
    party: Mapped[str] = mapped_column(String(120), default="")
    note: Mapped[str] = mapped_column(Text, default="")

    # Centavos.
    total: Mapped[int] = mapped_column(Integer, default=0)
    paid_cash: Mapped[int] = mapped_column(Integer, default=0)
    paid_gcash: Mapped[int] = mapped_column(Integer, default=0)
    paid_other: Mapped[int] = mapped_column(Integer, default=0)
    printed_total: Mapped[int | None] = mapped_column(Integer)

    scan_state: Mapped[str] = mapped_column(String(10), default=SCAN_NONE)
    scan_message: Mapped[str] = mapped_column(Text, default="")
    warnings: Mapped[list[str]] = mapped_column(default=list)
    raw: Mapped[dict[str, Any] | None] = mapped_column()

    # Made when a form is shown, so a double tap cannot save the entry twice.
    client_token: Mapped[str | None] = mapped_column(String(40), unique=True)
    # Every change raises this; saving over a newer version fails.
    version: Mapped[int] = mapped_column(default=1)
    __mapper_args__ = {"version_id_col": version, "version_id_generator": False}

    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(default=now_utc)
    confirmed_at: Mapped[datetime | None] = mapped_column()

    created_by: Mapped[User | None] = relationship()
    lines: Mapped[list[EntryLine]] = relationship(
        back_populates="entry", cascade="all, delete-orphan", order_by="EntryLine.position"
    )
    attachments: Mapped[list[Attachment]] = relationship(
        back_populates="entry", order_by="Attachment.id"
    )
    events: Mapped[list[EntryEvent]] = relationship(
        back_populates="entry", order_by="EntryEvent.id"
    )


class EntryLine(Base):
    __tablename__ = "entry_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("entries.id"), index=True)
    position: Mapped[int]
    description: Mapped[str] = mapped_column(String(200))
    quantity: Mapped[str] = mapped_column(String(20), default="")
    amount: Mapped[int] = mapped_column(Integer)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"), index=True)
    uncertain: Mapped[bool] = mapped_column(default=False)

    entry: Mapped[Entry] = relationship(back_populates="lines")
    category: Mapped[Category | None] = relationship()


class Attachment(Base):
    __tablename__ = "attachments"

    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("entries.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # "photo" or "report"
    original_name: Mapped[str] = mapped_column(String(200))
    stored_name: Mapped[str] = mapped_column(String(80), unique=True)
    content_type: Mapped[str] = mapped_column(String(60))
    sha256: Mapped[str] = mapped_column(String(64), index=True)

    entry: Mapped[Entry] = relationship(back_populates="attachments")


class EntryEvent(Base):
    __tablename__ = "entry_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("entries.id"), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    at: Mapped[datetime] = mapped_column(default=now_utc)
    text: Mapped[str] = mapped_column(Text)

    entry: Mapped[Entry] = relationship(back_populates="events")
    user: Mapped[User | None] = relationship()


class ItemRule(Base):
    """A category the user chose for an item name, used the next time it appears."""

    __tablename__ = "item_rules"
    __table_args__ = (UniqueConstraint("kind", "item_key", name="uq_item_rules"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(3))
    item_key: Mapped[str] = mapped_column(String(200))
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"))


class CashCount(Base):
    __tablename__ = "cash_counts"

    business_date: Mapped[date] = mapped_column(Date, primary_key=True)
    opening: Mapped[int] = mapped_column(Integer)
    taken_out: Mapped[int] = mapped_column(Integer, default=0)
    counted: Mapped[int] = mapped_column(Integer)
    note: Mapped[str] = mapped_column(Text, default="")
    counted_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(default=now_utc, onupdate=now_utc)

    counted_by: Mapped[User | None] = relationship()
