"""Rotating file logging shared by the application and the web log viewer."""
import logging
import os
from logging.handlers import RotatingFileHandler

LOG_DIR = os.environ.get("LOG_DIR", "/data/logs")
LOG_PATH = os.path.join(LOG_DIR, "photo_checker.log")


def configure_logging():
    """Configure bounded persistent logs and keep container stdout logging."""
    root = logging.getLogger()
    if getattr(root, "_photo_checker_configured", False):
        return LOG_PATH
    debug_enabled = os.environ.get("DATASENTINEL_DEBUG", "").strip().lower() in ("1", "true", "yes", "on")
    root.setLevel(logging.DEBUG if debug_enabled else logging.INFO)
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        file_handler = RotatingFileHandler(
            LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except OSError:
        pass
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    root.addHandler(stream_handler)
    # Reclassify high-volume Werkzeug request access messages as DEBUG.
    class _WerkzeugAccessLogFilter(logging.Filter):
        def filter(self, record):
            if record.name == "werkzeug" and record.levelno < logging.WARNING:
                record.levelno = logging.DEBUG
                record.levelname = "DEBUG"
            return True

    werkzeug_logger = logging.getLogger("werkzeug")
    werkzeug_logger.setLevel(logging.DEBUG)
    for handler in root.handlers:
        handler.addFilter(_WerkzeugAccessLogFilter())

    root._photo_checker_configured = True
    return LOG_PATH


def set_debug_mode(enabled):
    """Set the root logging threshold for optional diagnostics."""
    level = logging.DEBUG if enabled else logging.INFO
    logging.getLogger().setLevel(level)
    return level
