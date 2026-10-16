import os
import tempfile
import unittest
from unittest.mock import patch

from backup import calculate_crc32
from database import connect_db
from filesystem_backup import (
    add_filesystem_backup_relation,
    delete_filesystem_backup_relation,
    list_filesystem_backup_relations,
    run_configured_filesystem_backups,
)


class FilesystemBackupTests(unittest.TestCase):
    def _database(self, root):
        path = os.path.join(root, "test.db")
        with connect_db(path) as conn:
            conn.execute("""CREATE TABLE backup_manifest (
                filepath TEXT PRIMARY KEY, backup_path TEXT NOT NULL, crc32 TEXT NOT NULL,
                size INTEGER NOT NULL, verified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
        return path

    def test_relation_crud_persists_source_destination_and_flags(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "source")
            destination = os.path.join(temp, "destination")
            os.mkdir(source)
            os.mkdir(destination)
            relation_id = add_filesystem_backup_relation(
                db, "Audio", source, destination, source_read_only=True, enabled=False
            )
            relation = list_filesystem_backup_relations(db)[0]
            self.assertEqual(relation["id"], relation_id)
            self.assertEqual(relation["name"], "Audio")
            self.assertEqual(relation["source_path"], source)
            self.assertEqual(relation["destination_path"], destination)
            self.assertTrue(relation["source_read_only"])
            self.assertFalse(relation["enabled"])
            self.assertTrue(delete_filesystem_backup_relation(db, relation_id))
            self.assertEqual(list_filesystem_backup_relations(db), [])

    def test_generic_audio_is_copied_and_crc_recorded_without_semantic_validator(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "music")
            destination = os.path.join(temp, "backup")
            os.mkdir(source)
            os.mkdir(destination)
            source_file = os.path.join(source, "recording.flac")
            with open(source_file, "wb") as stream:
                stream.write(b"audio bytes without a dedicated validator")
            add_filesystem_backup_relation(db, "Music", source, destination)
            progress = []
            result = run_configured_filesystem_backups(db, progress.append)
            target = os.path.join(destination, "recording.flac")
            self.assertTrue(os.path.isfile(target))
            self.assertEqual(calculate_crc32(source_file), calculate_crc32(target))
            self.assertEqual(result["copied"], 1)
            self.assertEqual(result["errors"], 0)
            self.assertEqual(result["unvalidated"], 1)
            with connect_db(db) as conn:
                manifest = conn.execute(
                    "SELECT backup_path, crc32 FROM backup_manifest WHERE filepath = ?", (source_file,)
                ).fetchone()
            self.assertEqual(manifest, (target, calculate_crc32(source_file)))
            self.assertFalse(progress[-1]["is_running"])

    def test_nested_destination_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "source")
            os.mkdir(source)
            with self.assertRaises(ValueError):
                add_filesystem_backup_relation(
                    db, "Unsafe", source, os.path.join(source, "backup")
                )

    def test_identical_file_is_skipped_and_video_validator_is_selected(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "recordings")
            destination = os.path.join(temp, "backup")
            os.mkdir(source)
            os.mkdir(destination)
            source_file = os.path.join(source, "clip.mp4")
            target = os.path.join(destination, "clip.mp4")
            for path in (source_file, target):
                with open(path, "wb") as stream:
                    stream.write(b"mock valid video")
            add_filesystem_backup_relation(db, "Recordings", source, destination)
            with patch("filesystem_backup._semantic_validation", return_value=("VALIDATED", "")) as validator:
                result = run_configured_filesystem_backups(db)
            validator.assert_called_once_with(source_file)
            self.assertEqual(result["skipped"], 1)
            self.assertEqual(result["copied"], 0)
            self.assertEqual(result["errors"], 0)


if __name__ == "__main__":
    unittest.main()
