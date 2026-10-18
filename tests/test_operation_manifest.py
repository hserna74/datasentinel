import os
import tempfile
import unittest

from database import connect_db
from operation_manifest import cache_is_valid, ensure_operation_file_state_table, mark_file_state


class OperationManifestTests(unittest.TestCase):
    def test_recent_verified_backup_is_reused_when_both_files_are_unchanged(self):
        with tempfile.TemporaryDirectory() as temp:
            db = os.path.join(temp, "state.db")
            source = os.path.join(temp, "source.bin")
            destination = os.path.join(temp, "destination.bin")
            with open(source, "wb") as stream:
                stream.write(b"verified bytes")
            with open(destination, "wb") as stream:
                stream.write(b"verified bytes")

            mark_file_state(db, "backup", 7, source, destination,
                            state="completed", source_crc="A1B2C3D4",
                            destination_crc="A1B2C3D4", verified=True)

            self.assertTrue(cache_is_valid(db, "backup", 7, source, destination))

    def test_metadata_change_invalidates_cached_result(self):
        with tempfile.TemporaryDirectory() as temp:
            db = os.path.join(temp, "state.db")
            source = os.path.join(temp, "source.bin")
            destination = os.path.join(temp, "destination.bin")
            with open(source, "wb") as stream:
                stream.write(b"old")
            with open(destination, "wb") as stream:
                stream.write(b"old")
            mark_file_state(db, "backup", 2, source, destination,
                            state="completed", verified=True)

            with open(source, "wb") as stream:
                stream.write(b"new content with a different size")

            self.assertFalse(cache_is_valid(db, "backup", 2, source, destination))

    def test_integrity_state_is_independent_from_backup_state(self):
        with tempfile.TemporaryDirectory() as temp:
            db = os.path.join(temp, "state.db")
            source = os.path.join(temp, "source.bin")
            with open(source, "wb") as stream:
                stream.write(b"valid")
            mark_file_state(db, "integrity", 0, source, "",
                            state="completed", source_crc="12345678", verified=True)

            self.assertTrue(cache_is_valid(db, "integrity", 0, source, ""))
            self.assertFalse(cache_is_valid(db, "backup", 0, source, ""))

    def test_cache_expiry_forces_a_fresh_verification(self):
        with tempfile.TemporaryDirectory() as temp:
            db = os.path.join(temp, "state.db")
            source = os.path.join(temp, "source.bin")
            with open(source, "wb") as stream:
                stream.write(b"valid")
            mark_file_state(db, "integrity", 0, source, "",
                            state="completed", verified=True)

            self.assertFalse(cache_is_valid(db, "integrity", 0, source, "",
                                             max_age_seconds=0))

    def test_schema_creation_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            db = os.path.join(temp, "state.db")
            ensure_operation_file_state_table(db)
            ensure_operation_file_state_table(db)
            with connect_db(db) as conn:
                tables = {row[0] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )}
            self.assertIn("operation_file_state", tables)


if __name__ == "__main__":
    unittest.main()
