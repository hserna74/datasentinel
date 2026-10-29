import logging
import os
import sqlite3
import tempfile
import unittest

from database import configure_database, connect_db


class DatabasePolicyTests(unittest.TestCase):
    def test_connection_sets_busy_timeout_and_context_closes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "photos.db")
            with connect_db(path) as conn:
                self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 30000)
                conn.execute("CREATE TABLE sample (value INTEGER)")
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")

    def test_foreign_keys_are_enabled_on_every_connection(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "photos.db")
            with connect_db(path) as conn:
                self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                conn.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
                conn.execute("CREATE TABLE child (parent_id INTEGER REFERENCES parent(id))")
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("INSERT INTO child(parent_id) VALUES (404)")

    def test_configure_database_enables_wal(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "photos.db")
            configure_database(path)
            with connect_db(path) as conn:
                self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
                self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 1)

    def test_failed_sql_is_logged_at_debug_and_reraised(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "photos.db")
            with self.assertLogs("database", level="DEBUG") as captured:
                with connect_db(path) as conn:
                    with self.assertRaises(sqlite3.OperationalError):
                        conn.execute("SELECT * FROM table_that_does_not_exist")
            self.assertTrue(any("SQLite SQL failed: SELECT * FROM table_that_does_not_exist" in line
                                for line in captured.output))


if __name__ == "__main__":
    unittest.main()
