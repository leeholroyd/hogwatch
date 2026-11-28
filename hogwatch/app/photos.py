import os
from PIL import Image, ImageOps

from .settings import settings

MAX_UPLOAD_BYTES = 10 * 1024 * 1024


def _validate_and_open(file_storage):
    file_storage.seek(0, os.SEEK_END)
    size = file_storage.tell()
    file_storage.seek(0)
    if size > MAX_UPLOAD_BYTES:
        raise ValueError("image too large (max 10 MB)")
    try:
        img = Image.open(file_storage)
        try:
            img.draft("RGB", (settings.photo_max_px, settings.photo_max_px))
        except Exception:
            pass
        img.load()
    except Exception:
        raise ValueError("invalid image file")
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        img = img.convert("RGBA")
        background = Image.new("RGB", img.size, (255, 255, 255))
        background.paste(img, mask=img.split()[3])
        img = background
    else:
        img = img.convert("RGB")
    return img


def save_photo(file_storage, base: str) -> str:
    """Save uploaded photo resized to max px plus a thumbnail. Returns filename."""
    os.makedirs(settings.photos_dir, exist_ok=True)
    safe = "".join(c for c in base if c.isalnum() or c in "-_")
    if not safe:
        safe = "photo"
    filename = f"{safe}.jpg"
    dest = os.path.join(settings.photos_dir, filename)
    img = _validate_and_open(file_storage)
    max_px = max(1, settings.photo_max_px)
    img.thumbnail((max_px, max_px), reducing_gap=2.0)
    img.save(dest, "JPEG", quality=85, optimize=True)
    # thumbnail
    thumb = img.copy()
    thumb.thumbnail((240, 240), reducing_gap=2.0)
    thumb.save(os.path.join(settings.photos_dir, f"thumb_{filename}"), "JPEG", quality=80, optimize=True)
    return filename


def delete_photo_file(path: str) -> None:
    if not path:
        return
    for name in (path, f"thumb_{path}"):
        full = os.path.join(settings.photos_dir, name)
        try:
            if os.path.exists(full):
                os.remove(full)
        except OSError:
            pass