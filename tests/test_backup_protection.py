import os
import tempfile
import unittest
from unittest.mock import patch

from database import connect_db
from filesystem_backup import (
    VERSIONS_DIR, add_filesystem_backup_relation, audit_backup_integrity,
    run_configured_filesystem_backups,
)


def write(path, data):
    with open(path, "wb") as stream:
        stream.write(data)


def read(path):
    with open(path, "rb") as stream:
        return stream.read()


class BackupProtectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = os.path.join(temp.name, "test.db")
        with connect_db(self.db) as conn:
            conn.execute("""CREATE TABLE backup_manifest (filepath TEXT PRIMARY KEY,
                backup_path TEXT, crc32 TEXT, size INTEGER, verified_at TIMESTAMP)""")
        self.source = os.path.join(temp.name, "source")
        self.destination = os.path.join(temp.name, "destination")
        os.mkdir(self.source)
        os.mkdir(self.destination)
        add_filesystem_backup_relation(self.db, "Test", self.source, self.destination)
        self.src = os.path.join(self.source, "a.txt")
        self.dst = os.path.join(self.destination, "a.txt")
        write(self.src, b"first")

    def run_backup(self, **kwargs):
        return run_configured_filesystem_backups(self.db, **kwargs)

    def test_change_keeps_previous_version(self):
        self.run_backup()
        write(self.src, b"second version")
        self.assertEqual(self.run_backup()["copied"], 1)
        self.assertEqual(read(self.dst), b"second version")
        folder = os.path.join(self.destination, VERSIONS_DIR, "a.txt")
        self.assertEqual(read(os.path.join(folder, os.listdir(folder)[0])), b"first")

    def test_corrupt_office_file_does_not_replace_good_copy(self):
        import zipfile
        path = os.path.join(self.source, "doc.docx")
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("x.xml", "good")
        self.run_backup()
        good = read(path)
        write(path, b"encrypted garbage")
        self.assertEqual(self.run_backup()["errors"], 1)
        self.assertEqual(read(os.path.join(self.destination, "doc.docx")), good)

    def test_mass_change_blocks_until_confirmed(self):
        for number in range(30):
            write(os.path.join(self.source, f"{number}.txt"), b"ok")
        self.run_backup()
        for number in range(30):
            write(os.path.join(self.source, f"{number}.txt"), b"encrypted")
        self.assertEqual(self.run_backup()["copied"], 0)
        self.assertEqual(read(os.path.join(self.destination, "0.txt")), b"ok")
        self.assertEqual(self.run_backup(allow_mass_change=True)["copied"], 30)

    def test_audit_detects_damaged_copy_and_backup_repairs_it(self):
        self.run_backup()
        write(self.dst, b"FIRST")
        self.assertEqual(audit_backup_integrity(self.db)["checksum_mismatch"], 1)
        self.assertEqual(self.run_backup()["copied"], 1)
        self.assertEqual(read(self.dst), b"first")

    def test_older_source_does_not_overwrite(self):
        self.run_backup()
        write(self.src, b"older content")
        os.utime(self.src, ns=(0, 1_000_000_000))
        self.assertEqual(self.run_backup()["crc_conflicts"], 1)
        self.assertEqual(read(self.dst), b"first")

    def test_unchanged_files_are_not_opened_or_validated(self):
        self.run_backup()
        with patch("filesystem_backup._hash_file", side_effect=AssertionError), \
                patch("filesystem_backup._semantic_validation", side_effect=AssertionError):
            result = self.run_backup()
        self.assertEqual((result["skipped"], result["errors"]), (1, 0))


if __name__ == "__main__":
    unittest.main()
