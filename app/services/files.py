"""Receipt photos and report files on disk, and getting photos ready to keep."""

import hashlib
import io
import secrets
from dataclasses import dataclass
from pathlib import Path

import pillow_heif
from PIL import Image, ImageOps, UnidentifiedImageError

from app import dates

pillow_heif.register_heif_opener()

MAX_PHOTO_BYTES = 25_000_000
LONG_EDGE = 2200  # enough to read small print; larger only costs more
Image.MAX_IMAGE_PIXELS = 120_000_000


class PhotoError(ValueError):
    """Message is safe to show to the user."""


@dataclass(frozen=True)
class Stored:
    name: str
    sha256: str


class FileStore:
    """Files get random names under a month folder. The original name is never used."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def save(self, content: bytes, suffix: str) -> Stored:
        folder = dates.today().strftime("%Y-%m")
        name = f"{folder}/{secrets.token_hex(16)}{suffix}"
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return Stored(name, hashlib.sha256(content).hexdigest())

    def path(self, name: str) -> Path:
        path = (self.root / name).resolve()
        if not path.is_relative_to(self.root.resolve()):
            raise FileNotFoundError(name)
        return path

    def read(self, name: str) -> bytes:
        return self.path(name).read_bytes()


def prepare_photo(content: bytes) -> bytes:
    """Any phone photo to an upright, reasonably sized JPEG without location data."""
    if not content:
        raise PhotoError("That photo is empty. Take it again.")
    if len(content) > MAX_PHOTO_BYTES:
        raise PhotoError("That photo is too big. Take it again at a smaller size.")
    try:
        with Image.open(io.BytesIO(content)) as image:
            upright = ImageOps.exif_transpose(image).convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise PhotoError("That file is not a photo the app can open.") from exc
    upright.thumbnail((LONG_EDGE, LONG_EDGE), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    upright.save(buffer, "JPEG", quality=85, optimize=True)
    return buffer.getvalue()
