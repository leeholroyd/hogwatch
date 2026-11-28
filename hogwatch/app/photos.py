import os
from PIL import Image

from .settings import settings


def save_photo(file_storage, tag: str) -> str:
    """Save uploaded photo resized to max px. Returns relative path (filename)."""
    os.makedirs(settings.photos_dir, exist_ok=True)
    # sanitize tag for filename
    safe = "".join(c for c in tag if c.isalnum() or c in "-_")
    filename = f"{safe}.jpg"
    dest = os.path.join(settings.photos_dir, filename)
    img = Image.open(file_storage)
    img = img.convert("RGB")
    max_px = settings.photo_max_px
    img.thumbnail((max_px, max_px))
    img.save(dest, "JPEG", quality=85, optimize=True)
    return filename


def photo_url(photo_path: str) -> str:
    if not photo_path:
        return None
    return f"/photos/{photo_path}"
