import os
import sqlite3
import tempfile
import unittest

from filesystem_backup import _configured_excluded_extensions


class GlobalExcludedExtensionsTests(unittest.TestCase):
    def test_extensions_are_normalized_case_insensitively(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = os.path.join(temp, "config.db")
            with sqlite3.connect(db_path) as conn:
                conn.execute("CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT)")
                conn.execute(
                    "INSERT INTO config (key, value) VALUES (?, ?)",
                    ("exclude_file_extensions", "XMP, .MODD; .tmp ,,"),
                )

            self.assertEqual(
                _configured_excluded_extensions(db_path),
                {".xmp", ".modd", ".tmp"},
            )

    def test_empty_setting_disables_extension_exclusions(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = os.path.join(temp, "config.db")
            with sqlite3.connect(db_path) as conn:
                conn.execute("CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT)")
                conn.execute(
                    "INSERT INTO config (key, value) VALUES (?, ?)",
                    ("exclude_file_extensions", ""),
                )

            self.assertEqual(_configured_excluded_extensions(db_path), set())


if __name__ == "__main__":
    unittest.main()
