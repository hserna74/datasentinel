"""Shared SQLite connection policy and DEBUG diagnostics."""
import logging
import os
import sqlite3
import threading

# SQLite's busy handler waits for a writer to finish before raising "database is locked".
SQLITE_TIMEOUT_SECONDS = 30
SQLITE_BUSY_TIMEOUT_MS = SQLITE_TIMEOUT_SECONDS * 1000

_sql_logger = logging.getLogger("database")
# Let SQL diagnostics reach the existing handlers without enabling DEBUG globally.
_sql_logger.setLevel(logging.DEBUG)
_configuration_lock = threading.Lock()
_configured_paths = set()


class _DebugCursor(sqlite3.Cursor):
    """Log failed SQL statements (without bound parameter values) at DEBUG only."""

    def execute(self, sql, parameters=()):
        try:
            return super().execute(sql, parameters)
        except sqlite3.Error as exc:
            _sql_logger.debug("SQLite SQL failed: %s | error: %s", sql, exc, exc_info=True)
            raise

    def executemany(self, sql, seq_of_parameters):
        try:
            return super().executemany(sql, seq_of_parameters)
        except sqlite3.Error as exc:
            _sql_logger.debug("SQLite SQL failed: %s | error: %s", sql, exc, exc_info=True)
            raise

    def executescript(self, sql_script):
        try:
            return super().executescript(sql_script)
        except sqlite3.Error as exc:
            _sql_logger.debug("SQLite SQL failed: %s | error: %s", sql_script, exc, exc_info=True)
            raise


class _DebugConnection(sqlite3.Connection):
    """Ensure Connection.execute() uses the diagnostic cursor too."""

    def cursor(self, factory=sqlite3.Cursor):
        if factory is sqlite3.Cursor:
            factory = _DebugCursor
        return super().cursor(factory)

    def execute(self, sql, parameters=()):
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql, seq_of_parameters):
        return self.cursor().executemany(sql, seq_of_parameters)

    def executescript(self, sql_script):
        return self.cursor().executescript(sql_script)

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def connect_db(db_path):
    """Open a SQLite connection with a consistent timeout and SQL diagnostics."""
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(
        db_path,
        timeout=SQLITE_TIMEOUT_SECONDS,
        factory=_DebugConnection,
    )
    conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
    # synchronous is connection-local in SQLite, so apply NORMAL to every connection.
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def configure_database(db_path):
    """Enable WAL once per process so readers can coexist with short writes."""
    normalized_path = os.path.abspath(db_path)
    if normalized_path in _configured_paths:
        return
    with _configuration_lock:
        if normalized_path in _configured_paths:
            return
        with connect_db(normalized_path) as conn:
            # WAL allows readers while a writer commits. Keep write transactions short.
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA wal_autocheckpoint = 1000")
        _configured_paths.add(normalized_path)
