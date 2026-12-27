"""Categories, and choosing one for an item name."""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import IN, OUT, Category, ItemRule


class CategoryError(ValueError):
    """Message is safe to show to the user."""


@dataclass(frozen=True)
class Choice:
    """One row of a category menu."""

    id: int
    name: str
    group: str  # the parent's name, or "" for a top-level category
    archived: bool = False

    @property
    def full_name(self) -> str:
        return f"{self.group} › {self.name}" if self.group else self.name


def tree(session: Session, kind: str) -> list[Category]:
    """Top-level categories of one kind, in order, archived ones included."""
    return list(
        session.scalars(
            select(Category)
            .where(Category.kind == kind, Category.parent_id.is_(None))
            .order_by(Category.position, Category.id)
        )
    )


def choices(session: Session, kind: str, keep: Iterable[int | None] = ()) -> list[Choice]:
    """What can be picked now, plus `keep`: ids already used by the entry being edited."""
    keep_ids = set(keep)
    result: list[Choice] = []
    for parent in tree(session, kind):
        if not parent.archived or parent.id in keep_ids:
            result.append(Choice(parent.id, parent.name, "", parent.archived))
        for child in parent.children:
            hidden = child.archived or parent.archived
            if not hidden or child.id in keep_ids:
                result.append(Choice(child.id, child.name, parent.name, hidden))
    return result


def _clean_name(name: str) -> str:
    cleaned = " ".join(name.split())
    if not cleaned:
        raise CategoryError("Give the category a name.")
    if len(cleaned) > 60:
        raise CategoryError("That name is too long. Use 60 letters or fewer.")
    return cleaned


def _check_unique(
    session: Session, kind: str, parent_id: int | None, name: str, own_id: int | None = None
) -> None:
    siblings = session.scalars(
        select(Category).where(Category.kind == kind, Category.parent_id == parent_id)
    )
    for other in siblings:
        if other.id != own_id and other.name.casefold() == name.casefold():
            hint = " It is hidden; bring it back instead." if other.archived else ""
            raise CategoryError(f"There is already a category called “{other.name}”.{hint}")


def add(session: Session, kind: str, name: str, parent_id: int | None) -> Category:
    if kind not in (IN, OUT):
        raise CategoryError("Choose money in or money out.")
    name = _clean_name(name)
    if parent_id is not None:
        parent = session.get(Category, parent_id)
        if parent is None or parent.kind != kind or parent.parent_id is not None:
            raise CategoryError("Choose a main category from the list.")
        if parent.archived:
            raise CategoryError(f"“{parent.name}” is hidden. Bring it back first.")
    _check_unique(session, kind, parent_id, name)
    last = session.scalar(
        select(func.max(Category.position)).where(
            Category.kind == kind, Category.parent_id == parent_id
        )
    )
    category = Category(
        kind=kind,
        name=name,
        parent_id=parent_id,
        position=0 if last is None else last + 1,
        keywords=name.lower() if kind == IN else "",
    )
    session.add(category)
    session.commit()
    return category


def update(session: Session, category: Category, name: str, keywords: str | None) -> None:
    name = _clean_name(name)
    _check_unique(session, category.kind, category.parent_id, name, category.id)
    category.name = name
    if keywords is not None:
        words = [" ".join(word.lower().split()) for word in keywords.split(",")]
        category.keywords = ", ".join(word for word in words if word)[:300]
    session.commit()


def set_archived(session: Session, category: Category, archived: bool) -> None:
    category.archived = archived
    session.commit()


# --- choosing a category for an item name ---------------------------------


def item_key(name: str) -> str:
    return " ".join(name.casefold().split())[:200]


def _numberless(key: str) -> str:
    """'evening: adult 180' to 'evening: adult #', so a price change still matches."""
    return re.sub(r"\d+(?:[.,]\d+)*", "#", key)


class Suggester:
    """Loads the rules once, then answers for many items."""

    def __init__(self, session: Session, kind: str) -> None:
        self.choices = choices(session, kind)
        self.allowed = {choice.id for choice in self.choices}
        self.rules = {
            rule.item_key: rule.category_id
            for rule in session.scalars(select(ItemRule).where(ItemRule.kind == kind))
        }
        self.keywords: list[tuple[str, int]] = []
        rows = session.scalars(select(Category).where(Category.kind == kind))
        for category in rows:
            if category.id in self.allowed:
                for word in category.keywords.split(","):
                    if word.strip():
                        self.keywords.append((word.strip(), category.id))
        # Longest first, so "soft drink" beats "drink".
        self.keywords.sort(key=lambda pair: len(pair[0]), reverse=True)

    def remembered(self, name: str) -> int | None:
        key = item_key(name)
        for candidate in (key, _numberless(key)):
            found = self.rules.get(candidate)
            if found in self.allowed:
                return found
        return None

    def suggest(self, name: str) -> int | None:
        found = self.remembered(name)
        if found is not None:
            return found
        key = item_key(name)
        for word, category_id in self.keywords:
            if re.search(rf"\b{re.escape(word)}", key):
                return category_id
        return None


def remember(session: Session, kind: str, pairs: Iterable[tuple[str, int]]) -> None:
    """Save the user's choices for next time. The caller commits."""
    wanted: dict[str, int] = {}
    for name, category_id in pairs:
        key = item_key(name)
        if key:
            wanted[_numberless(key)] = category_id
            wanted[key] = category_id
    if not wanted:
        return
    existing = {
        rule.item_key: rule
        for rule in session.scalars(
            select(ItemRule).where(ItemRule.kind == kind, ItemRule.item_key.in_(wanted))
        )
    }
    for key, category_id in wanted.items():
        if key in existing:
            existing[key].category_id = category_id
        else:
            session.add(ItemRule(kind=kind, item_key=key, category_id=category_id))
