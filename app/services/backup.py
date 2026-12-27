"""Daily copies of the database, and a download of everything."""

import logging
import sqlite3
import zipfile
from pathlib import Path

from app import dates
from app.config import Settings

log = logging.getLogger(__name__)


def _snapshot(source: Path, target: Path) -> None:
    """A consistent copy even while the app is writing."""
    partial = target.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    origin = sqlite3.connect(source)
    copy = sqlite3.connect(partial)
    try:
        origin.backup(copy)
        # The copy is one self-contained file, with no side files to lose.
        copy.execute("PRAGMA journal_mode = DELETE")
        if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError(f"the copy of {source} failed its check")
    finally:
        copy.close()
        origin.close()
    partial.replace(target)


def daily_backup(settings: Settings) -> Path | None:
    """Make today's copy if there is none yet, and drop the oldest ones."""
    if not settings.database_path.is_file():
        return None
    target = settings.backups_dir / f"books-{dates.today().isoformat()}.db"
    if target.exists():
        return None
    _snapshot(settings.database_path, target)
    log.info("Backed up to %s", target)
    for old in sorted(settings.backups_dir.glob("books-????-??-??.db"))[
        : -settings.backups_to_keep
    ]:
        old.unlink()
    return target


def before_upgrade(settings: Settings) -> None:
    """Keep a copy of the books before the tables change."""
    if settings.database_path.is_file():
        stamp = dates.now_utc().strftime("%Y%m%d-%H%M%S")
        _snapshot(settings.database_path, settings.backups_dir / f"before-upgrade-{stamp}.db")


def latest(settings: Settings) -> Path | None:
    copies = sorted(settings.backups_dir.glob("books-????-??-??.db"))
    return copies[-1] if copies else None


def write_archive(settings: Settings, target: Path) -> None:
    """A zip with the database and every photo and report. No passwords in the clear,
    and not the key that signs people in."""
    copy = target.with_suffix(".db")
    try:
        _snapshot(settings.database_path, copy)
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.write(copy, "books.db")
            for path in sorted(settings.files_dir.rglob("*")):
                if path.is_file():
                    # Photos are already compressed.
                    kind = zipfile.ZIP_STORED if path.suffix == ".jpg" else zipfile.ZIP_DEFLATED
                    name = Path("files") / path.relative_to(settings.files_dir)
                    archive.write(path, str(name), compress_type=kind)
    finally:
        copy.unlink(missing_ok=True)
