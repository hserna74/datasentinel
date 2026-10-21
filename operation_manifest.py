"""Persistent per-file operation state for resumable incremental processing."""
import os
import threading
import time

from database import connect_db

DEFAULT_CACHE_TTL_SECONDS = 24 * 60 * 60
# Backup cache entries are reused for a week by default. When the TTL expires,
# the next run performs a full CRC check and refreshes the verified timestamp.
DEFAULT_BACKUP_CACHE_TTL_SECONDS = 7 * 24 * 60 * 60
_initialized_paths = set()
_initialization_lock = threading.Lock()


def backup_cache_ttl_seconds():
    """Return the configurable cache window for incremental backups.

    Cached results compare source and destination size/mtime metadata rather than
    rereading file contents. A weekly expiry bounds that optimization; set the
    environment variable to 0 to force full CRC checks on every backup run.
    """
    raw = os.getenv("DATASENTINEL_BACKUP_CACHE_TTL_SECONDS")
    if raw is None:
        return DEFAULT_BACKUP_CACHE_TTL_SECONDS
    try:
        return max(0, min(365 * 24 * 60 * 60, int(raw)))
    except (TypeError, ValueError):
        return DEFAULT_BACKUP_CACHE_TTL_SECONDS


def ensure_operation_file_state_table(db_path):
    """Create the persistent operation manifest once per database/process."""
    normalized = os.path.abspath(db_path)
    if normalized in _initialized_paths:
        return
    with _initialization_lock:
        if normalized in _initialized_paths:
            return
        with connect_db(normalized) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS operation_file_state (
                    operation TEXT NOT NULL,
                    relation_id INTEGER NOT NULL DEFAULT 0,
                    filepath TEXT NOT NULL,
                    destination_path TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL,
                    source_size INTEGER,
                    source_mtime_ns INTEGER,
                    source_ctime_ns INTEGER,
                    source_inode INTEGER,
                    destination_size INTEGER,
                    destination_mtime_ns INTEGER,
                    destination_ctime_ns INTEGER,
                    destination_inode INTEGER,
                    source_crc TEXT,
                    destination_crc TEXT,
                    detail TEXT,
                    verified_at REAL,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (operation, relation_id, filepath, destination_path)
                )
            """)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(operation_file_state)")}
            # Existing installations need these additional identity/change markers.
            # Legacy integrity rows with a stored CRC have a compatibility path
            # in cache_is_valid; other operations require these markers to match.
            for column, declaration in (
                ("source_ctime_ns", "INTEGER"),
                ("source_inode", "INTEGER"),
                ("destination_ctime_ns", "INTEGER"),
                ("destination_inode", "INTEGER"),
            ):
                if column not in columns:
                    conn.execute(f"ALTER TABLE operation_file_state ADD COLUMN {column} {declaration}")
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_operation_file_state_state
                ON operation_file_state(operation, relation_id, state)
            """)
            # Exact-duplicate scans group completed manifest entries by checksum
            # and size. Keep those columns adjacent so SQLite can satisfy the
            # grouping order from the index instead of sorting all cached rows.
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_operation_file_state_crc_groups
                ON operation_file_state(
                    operation, state, source_crc, source_size,
                    relation_id, filepath, destination_path, source_mtime_ns, verified_at
                )
            """)
        _initialized_paths.add(normalized)


def _stat_signature(path):
    if not path or not os.path.isfile(path):
        return None, None, None, None
    stat = os.stat(path)
    return (
        stat.st_size,
        getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1_000_000_000)),
        getattr(stat, "st_ctime_ns", int(stat.st_ctime * 1_000_000_000)),
        getattr(stat, "st_ino", None),
    )


def cache_is_valid(db_path, operation, relation_id, filepath, destination_path="",
                   *, max_age_seconds=None):
    """Reuse a recent completed result only while source/destination metadata match."""
    ensure_operation_file_state_table(db_path)
    try:
        source_signature = _stat_signature(filepath)
        if source_signature[0] is None:
            return False
        destination_signature = _stat_signature(destination_path)
        if destination_path and destination_signature[0] is None:
            return False
        with connect_db(db_path) as conn:
            row = conn.execute("""
                SELECT state, source_size, source_mtime_ns, destination_size,
                       destination_mtime_ns, source_ctime_ns, source_inode,
                       destination_ctime_ns, destination_inode, verified_at, source_crc
                FROM operation_file_state
                WHERE operation=? AND relation_id=? AND filepath=? AND destination_path=?
            """, (operation, int(relation_id or 0), filepath, destination_path or "")).fetchone()
        if not row or row[0] != "completed" or row[9] is None:
            return False
        # Reject a cache decision if either file changed while the DB row was read.
        if (_stat_signature(filepath) != source_signature
                or _stat_signature(destination_path) != destination_signature):
            return False
        ttl = max_age_seconds
        if ttl is None:
            try:
                ttl = max(0, int(os.getenv("DATASENTINEL_CACHE_TTL_SECONDS",
                                           DEFAULT_CACHE_TTL_SECONDS)))
            except (TypeError, ValueError):
                ttl = DEFAULT_CACHE_TTL_SECONDS
        if time.time() - float(row[9]) > ttl:
            return False
        # Older integrity manifests predate ctime/inode tracking. Preserve their
        # verified CRC result when the file's size and mtime still match, the
        # result is within the configured TTL, and there is no destination.
        # This compatibility path is deliberately limited to integrity: backup
        # and backup-verification decisions still require the full signature.
        if (operation == "integrity" and not destination_path
                and row[5] is None and row[6] is None
                and row[10] is not None):
            return (
                row[1] == source_signature[0]
                and row[2] == source_signature[1]
                and row[3] is None
                and row[4] is None
            )
        return (
            row[1] == source_signature[0]
            and row[2] == source_signature[1]
            and row[5] == source_signature[2]
            and row[6] == source_signature[3]
            and row[3] == destination_signature[0]
            and row[4] == destination_signature[1]
            and row[7] == destination_signature[2]
            and row[8] == destination_signature[3]
        )
    except (OSError, ValueError, TypeError):
        return False


def mark_file_state(db_path, operation, relation_id, filepath, destination_path="",
                    *, state, source_crc=None, destination_crc=None, detail=None,
                    verified=False):
    """Persist one file's result after I/O has completed."""
    ensure_operation_file_state_table(db_path)
    try:
        source_size, source_mtime_ns, source_ctime_ns, source_inode = _stat_signature(filepath)
    except OSError:
        source_size, source_mtime_ns, source_ctime_ns, source_inode = None, None, None, None
    try:
        destination_size, destination_mtime_ns, destination_ctime_ns, destination_inode = _stat_signature(destination_path)
    except OSError:
        destination_size, destination_mtime_ns, destination_ctime_ns, destination_inode = None, None, None, None
    verified_at = time.time() if verified and state == "completed" else None
    with connect_db(db_path) as conn:
        conn.execute("""
            INSERT INTO operation_file_state (
                operation, relation_id, filepath, destination_path, state,
                source_size, source_mtime_ns, source_ctime_ns, source_inode,
                destination_size, destination_mtime_ns, destination_ctime_ns, destination_inode,
                source_crc, destination_crc, detail, verified_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(operation, relation_id, filepath, destination_path) DO UPDATE SET
                state=excluded.state,
                source_size=excluded.source_size,
                source_mtime_ns=excluded.source_mtime_ns,
                source_ctime_ns=excluded.source_ctime_ns,
                source_inode=excluded.source_inode,
                destination_size=excluded.destination_size,
                destination_mtime_ns=excluded.destination_mtime_ns,
                destination_ctime_ns=excluded.destination_ctime_ns,
                destination_inode=excluded.destination_inode,
                source_crc=COALESCE(excluded.source_crc, operation_file_state.source_crc),
                destination_crc=COALESCE(excluded.destination_crc, operation_file_state.destination_crc),
                detail=excluded.detail,
                verified_at=excluded.verified_at,
                updated_at=CURRENT_TIMESTAMP
        """, (operation, int(relation_id or 0), filepath, destination_path or "", state,
              source_size, source_mtime_ns, source_ctime_ns, source_inode,
              destination_size, destination_mtime_ns, destination_ctime_ns, destination_inode,
              source_crc, destination_crc, detail, verified_at))
