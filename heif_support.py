"""HEIC/HEIF validation through Pillow's pillow-heif plugin."""
import os

from PIL import Image
from pillow_heif import register_heif_opener


# Register HEIF support once so Image.open() can decode .heic and .heif files.
register_heif_opener()


def is_heif_corrupt(filepath):
    """Verify and fully load a HEIC/HEIF image; return (corrupt, diagnostic)."""
    try:
        with Image.open(filepath) as image:
            image.verify()
        with Image.open(filepath) as image:
            image.load()
        return False, None
    except Exception as exc:
        language = os.getenv("APP_LANGUAGE", "en").strip().lower().split("-", 1)[0]
        if language == "es":
            message = "Error al decodificar HEIC/HEIF con pillow-heif"
        else:
            message = "HEIC/HEIF decoding failed with pillow-heif"
        return True, f"{message}: {exc}"
