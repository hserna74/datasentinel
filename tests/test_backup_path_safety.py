import os
import sqlite3
import tempfile
import unittest

from backup import _destination_for_source, run_photo_backup


class BackupPathSafetyTests(unittest.TestCase):
    def test_source_outside_media_root_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            media = os.path.join(temp, "media")
            backup = os.path.join(temp, "backup")
            outside = os.path.join(temp, "outside.bin")
            os.makedirs(media)
            os.makedirs(backup)
            with open(outside, "wb") as stream:
                stream.write(b"must not be copied")

            with self.assertRaisesRegex(ValueError, "fuera de la fototeca"):
                _destination_for_source(outside, media, backup)

    def test_destination_mapping_stays_inside_backup_root(self):
        with tempfile.TemporaryDirectory() as temp:
            media = os.path.join(temp, "media")
            backup = os.path.join(temp, "backup")
            os.makedirs(os.path.join(media, "nested"))
            os.makedirs(backup)
            source = os.path.join(media, "nested", "photo.jpg")
            with open(source, "wb") as stream:
                stream.write(b"photo")

            relative, destination = _destination_for_source(source, media, backup)

            self.assertEqual(relative, os.path.join("nested", "photo.jpg"))
            self.assertEqual(os.path.commonpath([os.path.realpath(backup), destination]),
                             os.path.realpath(backup))

    def test_outside_database_entry_is_reported_without_aborting_backup(self):
        with tempfile.TemporaryDirectory() as temp:
            media = os.path.join(temp, "media")
            backup = os.path.join(temp, "backup")
            outside = os.path.join(temp, "outside.bin")
            os.makedirs(media)
            os.makedirs(backup)
            with open(outside, "wb") as stream:
                stream.write(b"do not copy")

            db_path = os.path.join(temp, "state.sqlite")
            with sqlite3.connect(db_path) as conn:
                conn.execute("CREATE TABLE files (filepath TEXT, status TEXT)")
                conn.execute(
                    "CREATE TABLE backup_manifest (filepath TEXT PRIMARY KEY, "
                    "backup_path TEXT NOT NULL, crc32 TEXT NOT NULL, size INTEGER NOT NULL, "
                    "verified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
                )
                conn.execute("INSERT INTO files VALUES (?, 'OK')", (outside,))

            progress = []
            config = {
                "backup_enabled": "true",
                "backup_destination_dir": backup,
            }
            run_photo_backup(
                db_path, media, config.get, lambda: None,
                progress_callback=progress.append, task_id="path-safety-test",
            )

            self.assertFalse(os.path.exists(os.path.join(backup, "outside.bin")))
            self.assertEqual(progress[-1]["errors"], 1)
            self.assertFalse(progress[-1]["is_running"])


if __name__ == "__main__":
    unittest.main()
