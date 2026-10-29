"""Versioned, additive SQLite schema migrations.

Migrations modify database structure only; they never clear application data.
"""
import sqlite3


def apply_schema_migrations(conn: sqlite3.Connection) -> int:
    """Apply pending migrations once, atomically, and return the schema version."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
    version = int(row[0] or 0)

    # v1 narrows the CRC grouping index to the columns used by the duplicate
    # grouping predicate. The old index is rebuilt in place; application rows
    # are untouched. This migration is intentionally safe to rerun.
    if version < 1:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DROP INDEX IF EXISTS idx_operation_file_state_crc_groups")
            conn.execute("""
                CREATE INDEX idx_operation_file_state_crc_groups
                ON operation_file_state(operation, state, source_crc, source_size)
            """)
            conn.execute(
                "INSERT INTO schema_migrations(version, name) VALUES (?, ?)",
                (1, "narrow_operation_crc_grouping_index"),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        version = 1

    return version
