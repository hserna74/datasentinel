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
    root.setLevel(logging.INFO)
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
    root._photo_checker_configured = True
    return LOG_PATH
