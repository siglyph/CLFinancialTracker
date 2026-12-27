"""Settings, read from environment variables (and a .env file if there is one)."""

import os
import secrets
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    """Read KEY=value lines. Real environment variables win."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    production: bool
    secret_key: str
    setup_code: str
    anthropic_api_key: str
    claude_model: str
    backups_to_keep: int

    @property
    def database_path(self) -> Path:
        return self.data_dir / "books.db"

    @property
    def files_dir(self) -> Path:
        return self.data_dir / "files"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def can_read_receipts(self) -> bool:
        return bool(self.anthropic_api_key)


def _secret_key(data_dir: Path) -> str:
    """Use SECRET_KEY if set; otherwise make one once and keep it with the data."""
    from_env = os.environ.get("SECRET_KEY", "").strip()
    if from_env:
        return from_env
    path = data_dir / "secret_key"
    if path.is_file():
        return path.read_text(encoding="utf-8").strip()
    key = secrets.token_urlsafe(48)
    # Created with 0600 from the start, so it is never readable by others.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(key)
    return key


def load_settings(data_dir: Path | None = None) -> Settings:
    _load_dotenv(Path(".env"))
    root = data_dir or Path(os.environ.get("DATA_DIR", "data"))
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        data_dir=root,
        production=os.environ.get("APP_ENV", "development").lower() == "production",
        secret_key=_secret_key(root),
        setup_code=os.environ.get("SETUP_CODE", "").strip(),
        anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY", "").strip(),
        claude_model=os.environ.get("CLAUDE_MODEL", "").strip() or "claude-opus-5-6",
        backups_to_keep=int(os.environ.get("BACKUPS_TO_KEEP", "30")),
    )
    settings.files_dir.mkdir(exist_ok=True)
    settings.backups_dir.mkdir(exist_ok=True)
    return settings
