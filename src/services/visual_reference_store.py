"""Private, content-addressed storage for validated local reference images."""

import hashlib
import io
import re
import tempfile
from pathlib import Path

from PIL import Image, UnidentifiedImageError


MAX_REFERENCE_BYTES = 5 * 1024 * 1024
MAX_REFERENCE_PIXELS = 16_000_000
_FORMATS = ("JPEG", "PNG", "WEBP")
_REFERENCE_ID = re.compile(r"[0-9a-f]{64}\.(?:jpeg|png|webp)")


def get_visual_reference_store():
    return VisualReferenceStore(Path("data") / "visual-references")


class InvalidReferenceImage(ValueError):
    pass


class VisualReferenceStore:
    def __init__(self, directory: Path):
        self.directory = directory.resolve()

    def path(self, reference_id: str) -> Path:
        if not _REFERENCE_ID.fullmatch(reference_id):
            raise InvalidReferenceImage("invalid_reference_id")
        path = self.directory / reference_id
        if path.resolve() != path or not path.is_file():
            raise FileNotFoundError(reference_id)
        return path

    def save(self, data: bytes) -> str:
        if len(data) > MAX_REFERENCE_BYTES:
            raise InvalidReferenceImage("reference_image_too_large")
        try:
            with Image.open(io.BytesIO(data), formats=_FORMATS) as image:
                if image.width * image.height > MAX_REFERENCE_PIXELS:
                    raise InvalidReferenceImage("reference_image_too_many_pixels")
                if getattr(image, "is_animated", False):
                    raise InvalidReferenceImage("reference_image_animated")
                image_format = image.format.lower()
                image.verify()
            with Image.open(io.BytesIO(data), formats=_FORMATS) as image:
                image.load()
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as exc:
            raise InvalidReferenceImage("invalid_reference_image") from exc

        reference_id = f"{hashlib.sha256(data).hexdigest()}.{image_format}"
        self.directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.directory, delete=False) as staged:
            stage_path = Path(staged.name)
            try:
                staged.write(data)
                staged.close()
                stage_path.replace(self.directory / reference_id)
            finally:
                staged.close()
                stage_path.unlink(missing_ok=True)
        return reference_id
