import os
import tempfile
import unittest
from unittest import mock

from backup import calculate_crc32
from backup_verification import run_backup_verification
from database import connect_db


class BackupVerificationRaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = self.temp.name
        self.db_path = os.path.join(self.root, "test.db")
        self.backup_dir = os.path.join(self.root, "backup")
        os.mkdir(self.backup_dir)
        self.backup_path = os.path.join(self.backup_dir, "photo.bin")
        with open(self.backup_path, "wb") as handle:
            handle.write(b"original backup bytes")
        self.expected_crc = calculate_crc32(self.backup_path)
        with connect_db(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE backup_manifest (
                    filepath TEXT PRIMARY KEY,
                    backup_path TEXT NOT NULL,
                    crc32 TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    verified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.execute(
                "INSERT INTO backup_manifest (filepath, backup_path, crc32, size) VALUES (?, ?, ?, ?)",
                ("/media/photo.bin", self.backup_path, self.expected_crc,
                 os.path.getsize(self.backup_path)),
            )

    def tearDown(self):
        self.temp.cleanup()

    def test_file_changed_during_crc_is_not_marked_verified_or_cached(self):
        real_crc = calculate_crc32
        def calculate_then_mutate(path):
            crc = real_crc(path)
            with open(path, "wb") as handle:
                handle.write(b"replacement bytes with a different size")
            return crc

        with mock.patch("backup_verification.calculate_crc32", side_effect=calculate_then_mutate):
            result = run_backup_verification(
                self.db_path,
                lambda key: self.backup_dir if key == "backup_destination_dir" else None,
            )

        self.assertEqual(result["verified"], 0)
        self.assertEqual(result["errors"], 1)
        with connect_db(self.db_path) as conn:
            issue = conn.execute(
                "SELECT status, detail FROM backup_verification_issues ORDER BY id DESC LIMIT 1"
            ).fetchone()
            state = conn.execute(
                """SELECT state, verified_at FROM operation_file_state
                   WHERE operation='backup_verification'\"\"\"
            ).fetchone()
        self.assertEqual(issue[0], "ERROR")
        self.assertIn("cambió durante la verificación", issue[1])
        self.assertEqual(state[0], "error")
        self.assertIsNone(state[1])


if __name__ == "__main__":
    unittest.main()
