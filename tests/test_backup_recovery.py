import os
import tempfile
import unittest

from backup import calculate_crc32
from database import connect_db
from backup_recovery import run_recovery_drill


class BackupRecoveryDrillTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = self.temp.name
        self.db_path = os.path.join(self.root, "test.db")
        self.backup_dir = os.path.join(self.root, "backup")
        os.mkdir(self.backup_dir)
        with connect_db(self.db_path) as conn:
            conn.execute("""CREATE TABLE backup_manifest (
                filepath TEXT PRIMARY KEY, backup_path TEXT NOT NULL,
                crc32 TEXT NOT NULL, size INTEGER NOT NULL,
                verified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")

    def tearDown(self):
        self.temp.cleanup()

    def _add_manifest(self, name, data, expected_crc=None, expected_size=None):
        backup_path = os.path.join(self.backup_dir, name)
        with open(backup_path, "wb") as handle:
            handle.write(data)
        with connect_db(self.db_path) as conn:
            conn.execute(
                "INSERT INTO backup_manifest (filepath, backup_path, crc32, size) VALUES (?, ?, ?, ?)",
                ("/original/" + name, backup_path,
                 expected_crc or calculate_crc32(backup_path),
                 len(data) if expected_size is None else expected_size),
            )
        return backup_path

    def test_recovery_drill_copies_to_sandbox_and_verifies_without_mutating_backup(self):
        original_bytes = b"recovery drill fixture"
        backup_path = self._add_manifest("good.bin", original_bytes)
        before_manifest = None
        with connect_db(self.db_path) as conn:
            before_manifest = conn.execute(
                "SELECT filepath, backup_path, crc32, size FROM backup_manifest"
            ).fetchall()

        result = run_recovery_drill(self.db_path, max_files=10)

        self.assertEqual(result["result"], "completed")
        self.assertEqual(result["restored_and_verified"], 1)
        self.assertEqual(result["issues"], [])
        self.assertFalse(result["safety"]["backup_modified"])
        self.assertFalse(result["safety"]["manifest_modified"])
        with open(backup_path, "rb") as handle:
            self.assertEqual(handle.read(), original_bytes)
        with connect_db(self.db_path) as conn:
            after_manifest = conn.execute(
                "SELECT filepath, backup_path, crc32, size FROM backup_manifest"
            ).fetchall()
        self.assertEqual(after_manifest, before_manifest)
        self.assertFalse(any(name.startswith("datasentinel-recovery-drill-")
                             for name in os.listdir(tempfile.gettempdir())))

    def test_missing_backup_is_reported(self):
        backup_path = self._add_manifest("gone.bin", b"data")
        os.remove(backup_path)
        result = run_recovery_drill(self.db_path)
        self.assertEqual(result["missing"], 1)
        self.assertEqual(result["issues"][0]["status"], "MISSING")
        self.assertEqual(result["result"], "completed_with_issues")

    def test_crc_mismatch_is_reported_without_overwriting_backup(self):
        backup_path = self._add_manifest("changed.bin", b"changed", expected_crc="00000000")
        result = run_recovery_drill(self.db_path)
        self.assertEqual(result["mismatched"], 1)
        self.assertEqual(result["issues"][0]["status"], "CRC_MISMATCH")
        with open(backup_path, "rb") as handle:
            self.assertEqual(handle.read(), b"changed")

    def test_source_growth_during_copy_is_bounded_and_discarded(self):
        backup_path = self._add_manifest("growing.bin", b"initial")
        real_crc = calculate_crc32

        def calculate_then_grow(path):
            crc = real_crc(path)
            if path == backup_path:
                with open(path, "ab") as handle:
                    handle.write(b"x" * (MAX_DRILL_BYTES + 1024))
            return crc

        from backup_recovery import MAX_DRILL_BYTES
        from unittest import mock
        with mock.patch("backup_recovery.calculate_crc32", side_effect=calculate_then_grow):
            result = run_recovery_drill(self.db_path, max_files=1)

        self.assertEqual(result["errors"], 1)
        self.assertEqual(result["restored_and_verified"], 0)
        self.assertEqual(result["issues"][0]["status"], "RESTORE_READ_ERROR")
        self.assertEqual(result["result"], "completed_with_issues")
        self.assertFalse(any(name.startswith("datasentinel-recovery-drill-")
                             for name in os.listdir(tempfile.gettempdir())))

    def test_invalid_file_limit_is_rejected(self):
        for value in (0, 101, "invalid", None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    run_recovery_drill(self.db_path, max_files=value)

    def test_empty_manifest_is_not_reported_as_successful_recovery(self):
        result = run_recovery_drill(self.db_path)
        self.assertEqual(result["result"], "no_manifest_entries")
        self.assertEqual(result["selected"], 0)


if __name__ == "__main__":
    unittest.main()
