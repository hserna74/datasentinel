"""Structured, persistent application events for the Events viewer.

Technical diagnostics continue to use Python logging. This module stores only
meaningful state changes and grouped findings for the user-facing event history.
"""
import json
import logging
import sqlite3
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

VALID_PRIORITIES = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


def ensure_events_table(db_path):
    """Create the event history table and indexes without changing existing data."""
    with sqlite3.connect(db_path, timeout=10) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                priority TEXT NOT NULL,
                category TEXT NOT NULL,
                message TEXT NOT NULL,
                task_id TEXT,
                details TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_events_timestamp ON events(timestamp DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_events_priority ON events(priority)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_events_category ON events(category)"
        )


def emit_event(db_path, priority, category, message, task_id=None, details=None):
    """Persist a meaningful event. Logging failures must not stop the main task."""
    level = str(priority or "INFO").upper()
    if level not in VALID_PRIORITIES:
        raise ValueError("Unsupported event priority: " + level)

    if isinstance(details, (dict, list, tuple)):
        details_text = json.dumps(details, ensure_ascii=False, default=str)
    elif details is None:
        details_text = None
    else:
        details_text = str(details)

    try:
        ensure_events_table(db_path)
        with sqlite3.connect(db_path, timeout=10) as conn:
            conn.execute(
                """
                INSERT INTO events
                    (timestamp, priority, category, message, task_id, details)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    level,
                    str(category or "system")[:64],
                    str(message)[:2000],
                    str(task_id)[:128] if task_id is not None else None,
                    details_text[:8000] if details_text is not None else None,
                ),
            )
    except (sqlite3.Error, OSError):
        logger.exception("Could not persist application event: %s", message)


def query_events(db_path, limit=100, priority="ALL", category="ALL", search=""):
    """Return a bounded, newest-first event list and its matching count."""
    filters = []
    params = []
    priority = str(priority or "ALL").upper()
    category = str(category or "ALL").lower()
    search = str(search or "").strip()[:200]

    if priority != "ALL":
        if priority not in VALID_PRIORITIES:
            raise ValueError("Unsupported event priority")
        filters.append("priority = ?")
        params.append(priority)
    if category != "all":
        filters.append("lower(category) = ?")
        params.append(category)
    if search:
        filters.append("(message LIKE ? OR category LIKE ? OR details LIKE ? OR task_id LIKE ?)")
        needle = "%" + search + "%"
        params.extend([needle, needle, needle, needle])

    where = " WHERE " + " AND ".join(filters) if filters else ""
    limit = min(300, max(1, int(limit)))

    with sqlite3.connect(db_path, timeout=10) as conn:
        conn.row_factory = sqlite3.Row
        count = conn.execute(
            "SELECT COUNT(*) FROM events" + where, params
        ).fetchone()[0]
        rows = conn.execute(
            """
            SELECT id, timestamp, priority, category, message, task_id, details
            FROM events
            """
            + where
            + " ORDER BY id DESC LIMIT ?",
            params + [limit],
        ).fetchall()

    return {"events": [dict(row) for row in rows], "count": count}
