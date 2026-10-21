import os
import sqlite3
import tempfile
import threading
import unittest
import zlib
from unittest.mock import patch

from backup import calculate_crc32, run_photo_backup


class BackupIntegrityTests(unittest.TestCase):
    def test_crc32_matches_standard_library(self):
        with tempfile.NamedTemporaryFile() as source:
            payload = (b"synology-photo-checker-" * 12000) + b"end"
            source.write(payload)
            source.flush()
            expected = "%08X" % (zlib.crc32(payload) & 0xFFFFFFFF)
            self.assertEqual(calculate_crc32(source.name), expected)

    def test_backup_copies_then_skips_identical_file(self):
        with tempfile.TemporaryDirectory() as temp:
            media = os.path.join(temp, "photos")
            destination = os.path.join(temp, "backup")
            os.makedirs(media)
            os.makedirs(destination)
            source_path = os.path.join(media, "photo.bin")
            with open(source_path, "wb") as handle:
                handle.write(b"photo contents" * 4096)

            db_path = os.path.join(temp, "photos.db")
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE photos (filepath TEXT, status TEXT)")
            conn.execute("""CREATE TABLE backup_manifest (
                filepath TEXT PRIMARY KEY, backup_path TEXT NOT NULL, crc32 TEXT NOT NULL,
                size INTEGER NOT NULL, verified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
            conn.execute("INSERT INTO photos VALUES (?, 'OK')", (source_path,))
            conn.commit()
            conn.close()

            config = {"backup_enabled": "true", "backup_destination_dir": destination}
            first_progress = []
            run_photo_backup(db_path, media, config.get, lambda: None, first_progress.append, task_id="test-backup-1")
            copied_path = os.path.join(destination, "photo.bin")
            self.assertTrue(os.path.isfile(copied_path))
            self.assertEqual(calculate_crc32(source_path), calculate_crc32(copied_path))
            self.assertEqual(first_progress[-1]["copied"], 1)
            self.assertEqual(first_progress[-1]["errors"], 0)
            manifest = sqlite3.connect(db_path).execute(
                "SELECT backup_path, crc32 FROM backup_manifest WHERE filepath = ?", (source_path,)
            ).fetchone()
            self.assertEqual(manifest[0], copied_path)
            self.assertEqual(manifest[1], calculate_crc32(source_path))
            self.assertFalse(any(name.startswith(".photo-checker-") for name in os.listdir(destination)))

            second_progress = []
            # The second run should hit the metadata cache and avoid rereading file
            # contents for CRC calculation.
            with patch("backup.calculate_crc32", side_effect=AssertionError("CRC should be cached")):
                run_photo_backup(db_path, media, config.get, lambda: None, second_progress.append, task_id="test-backup-2")
            self.assertEqual(second_progress[-1]["copied"], 0)
            self.assertEqual(second_progress[-1]["skipped"], 1)
            self.assertEqual(second_progress[-1]["errors"], 0)

    def test_backup_can_be_cancelled_before_processing_files(self):
        with tempfile.TemporaryDirectory() as temp:
            media = os.path.join(temp, "photos")
            destination = os.path.join(temp, "backup")
            os.makedirs(media)
            os.makedirs(destination)
            source_path = os.path.join(media, "photo.bin")
            with open(source_path, "wb") as handle:
                handle.write(b"photo contents")
            db_path = os.path.join(temp, "photos.db")
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE photos (filepath TEXT, status TEXT)")
            conn.execute("CREATE TABLE backup_manifest (filepath TEXT PRIMARY KEY, backup_path TEXT NOT NULL, crc32 TEXT NOT NULL, size INTEGER NOT NULL, verified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)")
            conn.execute("INSERT INTO photos VALUES (?, 'OK')", (source_path,))
            conn.commit()
            conn.close()
            cancel = threading.Event()
            cancel.set()
            progress = []
            config = {"backup_enabled": "true", "backup_destination_dir": destination}
            run_photo_backup(db_path, media, config.get, lambda: None, progress.append, cancel, task_id="test-backup-cancel")
            self.assertEqual(progress[-1]["step"], "Backup cancelado por el usuario")
            self.assertFalse(progress[-1]["is_running"])
            self.assertFalse(os.path.exists(os.path.join(destination, "photo.bin")))

    def test_backup_requires_explicit_queue_task(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(ValueError, "tarea explícita"):
                run_photo_backup(os.path.join(temp, "missing.db"), temp,
                                 lambda key: "true", lambda: None)

    def test_backup_progress_log_includes_queue_task_id(self):
        with tempfile.TemporaryDirectory() as temp:
            media = os.path.join(temp, "photos")
            destination = os.path.join(temp, "backup")
            os.makedirs(media)
            os.makedirs(destination)
            db_path = os.path.join(temp, "photos.db")
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE photos (filepath TEXT, status TEXT)")
            conn.execute("""CREATE TABLE backup_manifest (
                filepath TEXT PRIMARY KEY, backup_path TEXT NOT NULL, crc32 TEXT NOT NULL,
                size INTEGER NOT NULL, verified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
            conn.commit()
            conn.close()
            config = {"backup_enabled": "true", "backup_destination_dir": destination}
            with self.assertLogs("backup", level="INFO") as captured:
                run_photo_backup(db_path, media, config.get, lambda: None,
                                 task_id="queue-task-123")
            self.assertTrue(any("task_id=queue-task-123" in line for line in captured.output))

    def test_disabled_backup_reports_disabled(self):
        with tempfile.TemporaryDirectory() as temp:
            progress = []
            run_photo_backup(os.path.join(temp, "missing.db"), temp,
                             lambda key: "false" if key == "backup_enabled" else "",
                             lambda: None, progress.append, task_id="test-backup-disabled")
            self.assertEqual(progress[-1]["step"], "Backup deshabilitado")
            self.assertFalse(progress[-1]["is_running"])


if __name__ == "__main__":
    unittest.main()
