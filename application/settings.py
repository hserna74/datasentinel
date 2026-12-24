"""Environment-backed application settings."""
import os


def get_ui_language():
    """Return the UI language configured through APP_LANGUAGE (es or en)."""
    language = os.getenv("APP_LANGUAGE", "en").strip().lower().split("-", 1)[0]
    return language if language in ("es", "en") else "en"


def is_read_only_mode():
    """When enabled, prevent operations that modify photos or settings."""
    return os.getenv("READ_ONLY_MODE", "false").strip().lower() in ("1", "true", "yes", "on")
