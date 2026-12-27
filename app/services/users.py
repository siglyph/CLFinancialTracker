"""People who can sign in."""

import re
import threading
import time

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import User

_hasher = PasswordHasher()
_DUMMY = _hasher.hash("nobody has this password")
MIN_PASSWORD = 8


class UserError(ValueError):
    """Message is safe to show to the user."""


def any_users(session: Session) -> bool:
    return bool(session.scalar(select(func.count()).select_from(User)))


def active_users(session: Session) -> list[User]:
    return list(session.scalars(select(User).where(User.active).order_by(User.display_name)))


def _check_password(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise UserError(f"Use a password of at least {MIN_PASSWORD} characters.")
    if len(password) > 200:
        raise UserError("That password is too long.")


def create(session: Session, display_name: str, username: str, password: str) -> User:
    display_name = " ".join(display_name.split())
    username = username.strip().lower()
    if not display_name or len(display_name) > 60:
        raise UserError("Enter the person's name.")
    if not re.fullmatch(r"[a-z0-9._-]{2,40}", username):
        raise UserError(
            "The username can use letters, numbers, dots and dashes, and needs at least 2."
        )
    _check_password(password)
    existing = session.scalar(select(User).where(User.username == username))
    if existing and existing.active:
        raise UserError(f"The username “{username}” is taken.")
    if existing:  # someone who was removed is coming back
        existing.display_name = display_name
        existing.password_hash = _hasher.hash(password)
        existing.active = True
        existing.session_epoch += 1
        session.commit()
        return existing
    user = User(username=username, display_name=display_name, password_hash=_hasher.hash(password))
    session.add(user)
    session.commit()
    return user


def _verify(stored: str, password: str) -> bool:
    try:
        return _hasher.verify(stored, password)
    except (VerificationError, InvalidHashError):
        return False


def authenticate(session: Session, username: str, password: str) -> User | None:
    user = session.scalar(
        select(User).where(User.username == username.strip().lower(), User.active)
    )
    # Take the same time whether or not the username exists.
    correct = _verify(user.password_hash if user else _DUMMY, password)
    if user is None or not correct:
        return None
    if _hasher.check_needs_rehash(user.password_hash):
        user.password_hash = _hasher.hash(password)
        session.commit()
    return user


def change_password(session: Session, user: User, current: str, new: str) -> None:
    if not _verify(user.password_hash, current):
        raise UserError("The current password is not right.")
    _check_password(new)
    user.password_hash = _hasher.hash(new)
    user.session_epoch += 1
    session.commit()


def reset_password(session: Session, user: User, new: str) -> None:
    _check_password(new)
    user.password_hash = _hasher.hash(new)
    user.session_epoch += 1
    session.commit()


def remove(session: Session, user: User, by: User) -> None:
    if user.id == by.id:
        raise UserError("You cannot remove yourself. Ask someone else to do it.")
    user.active = False
    user.session_epoch += 1
    session.commit()


class LoginThrottle:
    """Slows down password guessing: after 8 wrong tries, wait 10 minutes.

    Kept in memory, which is enough for one process.
    """

    LIMIT = 8
    WINDOW = 600.0

    def __init__(self) -> None:
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def blocked(self, *keys: str) -> bool:
        cutoff = time.monotonic() - self.WINDOW
        with self._lock:
            for key in keys:
                recent = [at for at in self._failures.get(key, []) if at > cutoff]
                if recent:
                    self._failures[key] = recent
                else:
                    self._failures.pop(key, None)
                if len(recent) >= self.LIMIT:
                    return True
        return False

    def failed(self, *keys: str) -> None:
        with self._lock:
            if len(self._failures) > 10_000:
                self._failures.clear()
            for key in keys:
                self._failures.setdefault(key, []).append(time.monotonic())

    def succeeded(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._failures.pop(key, None)
