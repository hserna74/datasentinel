"""Persistent, evenly distributed scheduling for periodic source CRC refreshes."""
from __future__ import annotations

import logging
import math
import os
import time

from database import connect_db
from operation_manifest import ensure_operation_file_state_table

logger = logging.getLogger(__name__)

SCHEDULE_TABLE = "crc_refresh_schedule"
DEFAULT_MAX_PER_HOUR = 100
MAX_ALLOWED_PER_HOUR = 10000
RETRY_INTERVAL_SECONDS = 60 * 60


def calculate_hourly_target(file_count: int, validity_hours: int,
                            max_per_hour: int = DEFAULT_MAX_PER_HOUR) -> int:
    """Return the rounded-up hourly workload, bounded by the safety ceiling."""
    count = max(0, int(file_count))
    validity = max(1, int(validity_hours))
    ceiling = max(1, int(max_per_hour))
    if not count:
        return 0
    return min(ceiling, int(math.ceil(count / validity)))


def _validity_seconds(db_path: str) -> int:
    try:
        with connect_db(db_path) as conn:
            row = conn.execute(
                "SELECT value FROM config WHERE key='integrity_validity_hours'"
            ).fetchone()
        hours = int(row[0]) if row and row[0] else 1440
        hours = max(1, min(8760, hours))
    except (TypeError, ValueError, OSError):
        hours = 1440
    return hours * 3600


def _configured_max_per_hour(db_path: str) -> int:
    """Read the global CRC refresh rate limit from persistent application settings."""
    try:
        with connect_db(db_path) as conn:
            row = conn.execute(
                "SELECT value FROM config WHERE key='crc_refresh_max_per_hour'"
            ).fetchone()
        value = int(row[0]) if row and row[0] else DEFAULT_MAX_PER_HOUR
        return max(1, min(MAX_ALLOWED_PER_HOUR, value))
    except (TypeError, ValueError, OSError):
        return DEFAULT_MAX_PER_HOUR


def ensure_crc_refresh_schedule_table(db_path: str) -> None:
    with connect_db(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS crc_refresh_schedule (
                relation_id INTEGER NOT NULL,
                filepath TEXT NOT NULL,
                next_due_at REAL NOT NULL,
                last_enqueued_at REAL,
                updated_at REAL NOT NULL,
                PRIMARY KEY (relation_id, filepath)
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_crc_refresh_schedule_due
            ON crc_refresh_schedule(next_due_at, last_enqueued_at)
        """)


def mark_crc_refresh_completed(db_path: str, relation_id: int, filepath: str,
                               *, completed_at: float | None = None) -> None:
    """Start the next validity window only after a successful CRC calculation."""
    ensure_crc_refresh_schedule_table(db_path)
    now = time.time() if completed_at is None else float(completed_at)
    next_due = now + _validity_seconds(db_path)
    with connect_db(db_path) as conn:
        conn.execute("""
            INSERT INTO crc_refresh_schedule
                (relation_id, filepath, next_due_at, last_enqueued_at, updated_at)
            VALUES (?, ?, ?, NULL, ?)
            ON CONFLICT(relation_id, filepath) DO UPDATE SET
                next_due_at=excluded.next_due_at,
                last_enqueued_at=NULL,
                updated_at=excluded.updated_at
        """, (int(relation_id), filepath, next_due, now))


def schedule_due_crc_refreshes(db_path: str, task_manager, *,
                               max_per_hour: int | None = None,
                               now: float | None = None) -> dict:
    """Seed a stable schedule and enqueue at most max_per_hour due file refreshes.

    Existing valid CRCs are spread across the configured validity window once.
    Subsequent successful refreshes receive their next due time one full validity
    period later. The task queue remains the sole execution engine.
    """
    from filesystem_backup import list_filesystem_backup_relations

    current_time = time.time() if now is None else float(now)
    limit = _configured_max_per_hour(db_path) if max_per_hour is None else max(1, min(MAX_ALLOWED_PER_HOUR, int(max_per_hour)))
    ttl_seconds = _validity_seconds(db_path)
    ensure_operation_file_state_table(db_path)
    ensure_crc_refresh_schedule_table(db_path)

    relations = list_filesystem_backup_relations(db_path, enabled_only=True)
    relation_names = {int(item["id"]): str(item["name"]) for item in relations}
    relation_ids = sorted(relation_names)
    if not relation_ids:
        return {"enqueued": 0, "due_remaining": 0, "max_per_hour": limit,
                "validity_seconds": ttl_seconds, "catalogs": 0}

    placeholders = ",".join("?" for _ in relation_ids)
    with connect_db(db_path) as conn:
        unscheduled = conn.execute(f"""
            SELECT s.relation_id, s.filepath
            FROM operation_file_state AS s
            LEFT JOIN crc_refresh_schedule AS p
              ON p.relation_id=s.relation_id AND p.filepath=s.filepath
            WHERE s.operation='integrity' AND s.destination_path=''
              AND s.relation_id IN ({placeholders})
              AND s.state IN ('completed', 'unvalidated')
              AND s.source_crc IS NOT NULL AND TRIM(s.source_crc)!=''
              AND s.verified_at IS NOT NULL
              AND p.filepath IS NULL
            ORDER BY s.verified_at, s.relation_id, s.filepath
        """, relation_ids).fetchall()

        # New or migrated records are distributed over the whole validity window,
        # not all made immediately due on the first scheduler pass.
        total_new = len(unscheduled)
        for index, row in enumerate(unscheduled):
            due_at = current_time + ((index + 1) * ttl_seconds / (total_new + 1))
            conn.execute("""
                INSERT OR IGNORE INTO crc_refresh_schedule
                    (relation_id, filepath, next_due_at, last_enqueued_at, updated_at)
                VALUES (?, ?, ?, NULL, ?)
            """, (int(row[0]), row[1], due_at, current_time))

        due_rows = conn.execute(f"""
            SELECT p.relation_id, p.filepath, p.next_due_at
            FROM crc_refresh_schedule AS p
            JOIN operation_file_state AS s
              ON s.operation='integrity' AND s.relation_id=p.relation_id
             AND s.filepath=p.filepath AND s.destination_path=''
            WHERE p.relation_id IN ({placeholders})
              AND p.next_due_at <= ?
              AND (p.last_enqueued_at IS NULL OR p.last_enqueued_at <= ?)
              AND s.state IN ('completed', 'unvalidated')
              AND s.source_crc IS NOT NULL AND TRIM(s.source_crc)!=''
              AND s.verified_at IS NOT NULL
            ORDER BY p.next_due_at, p.relation_id, p.filepath
            LIMIT ?
        """, relation_ids + [current_time, current_time - RETRY_INTERVAL_SECONDS, limit]).fetchall()

    enqueued = 0
    for row in due_rows:
        relation_id, filepath = int(row[0]), str(row[1])
        catalog_name = relation_names.get(relation_id, "")
        try:
            task_manager.submit(
                "catalog_file_refresh",
                f"Regeneración periódica de CRC — {os.path.basename(filepath)}",
                catalog_name=catalog_name,
                payload={
                    "relation_id": relation_id,
                    "filepath": filepath,
                    "scheduled_crc_refresh": True,
                },
                idempotency_key=f"periodic-crc:{relation_id}:{filepath}",
            )
        except Exception:
            logger.exception("No se pudo encolar el CRC periódico de %s", filepath)
            continue
        with connect_db(db_path) as conn:
            conn.execute("""
                UPDATE crc_refresh_schedule
                SET last_enqueued_at=?, updated_at=?
                WHERE relation_id=? AND filepath=? AND next_due_at=?
            """, (current_time, current_time, relation_id, filepath, row[2]))
        enqueued += 1

    with connect_db(db_path) as conn:
        due_remaining = conn.execute(f"""
            SELECT COUNT(*)
            FROM crc_refresh_schedule AS p
            JOIN operation_file_state AS s
              ON s.operation='integrity' AND s.relation_id=p.relation_id
             AND s.filepath=p.filepath AND s.destination_path=''
            WHERE p.relation_id IN ({placeholders}) AND p.next_due_at <= ?
              AND s.state IN ('completed', 'unvalidated')
              AND s.source_crc IS NOT NULL AND TRIM(s.source_crc)!=''
              AND s.verified_at IS NOT NULL
        """, relation_ids + [current_time]).fetchone()[0]

    return {
        "enqueued": enqueued,
        "due_remaining": int(due_remaining),
        "max_per_hour": limit,
        "validity_seconds": ttl_seconds,
        "catalogs": len(relation_ids),
        "newly_scheduled": total_new,
        "hourly_target_per_catalog_file_set": calculate_hourly_target(
            total_new, max(1, ttl_seconds // 3600), limit
        ) if total_new else 0,
    }
