import os
import sqlite3
import tempfile
import unittest
import zlib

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
            conn.execute("INSERT INTO photos VALUES (?, 'OK')", (source_path,))
            conn.commit()
            conn.close()

            config = {"backup_enabled": "true", "backup_destination_dir": destination}
            first_progress = []
            run_photo_backup(db_path, media, config.get, lambda: None, first_progress.append)
            copied_path = os.path.join(destination, "photo.bin")
            self.assertTrue(os.path.isfile(copied_path))
            self.assertEqual(calculate_crc32(source_path), calculate_crc32(copied_path))
            self.assertEqual(first_progress[-1]["copied"], 1)
            self.assertEqual(first_progress[-1]["errors"], 0)
            self.assertFalse(any(name.startswith(".photo-checker-") for name in os.listdir(destination)))

            second_progress = []
            run_photo_backup(db_path, media, config.get, lambda: None, second_progress.append)
            self.assertEqual(second_progress[-1]["copied"], 0)
            self.assertEqual(second_progress[-1]["skipped"], 1)
            self.assertEqual(second_progress[-1]["errors"], 0)

    def test_disabled_backup_reports_disabled(self):
        with tempfile.TemporaryDirectory() as temp:
            progress = []
            run_photo_backup(os.path.join(temp, "missing.db"), temp,
                             lambda key: "false" if key == "backup_enabled" else "",
                             lambda: None, progress.append)
            self.assertEqual(progress[-1]["step"], "Backup deshabilitado")
            self.assertFalse(progress[-1]["is_running"])


if __name__ == "__main__":
    unittest.main()
