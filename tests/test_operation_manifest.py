import os
import tempfile
import unittest
from unittest.mock import patch

from database import connect_db
from operation_manifest import (
    backup_cache_ttl_seconds, cache_is_valid,
    ensure_operation_file_state_table, mark_file_state,
)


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

    def test_backup_verification_state_is_independent_and_invalidates_changed_backup(self):
        with tempfile.TemporaryDirectory() as temp:
            db = os.path.join(temp, "state.db")
            backup = os.path.join(temp, "backup.bin")
            with open(backup, "wb") as stream:
                stream.write(b"verified backup")
            mark_file_state(
                db, "backup_verification", 0, backup, "",
                state="completed", source_crc="12345678",
                destination_crc="12345678", verified=True,
            )
            self.assertTrue(cache_is_valid(db, "backup_verification", 0, backup, ""))
            self.assertFalse(cache_is_valid(db, "backup", 0, backup, ""))

            with open(backup, "wb") as stream:
                stream.write(b"backup changed")
            self.assertFalse(cache_is_valid(db, "backup_verification", 0, backup, ""))

    def test_failed_or_cancelled_file_state_is_never_reused(self):
        with tempfile.TemporaryDirectory() as temp:
            db = os.path.join(temp, "state.db")
            source = os.path.join(temp, "source.bin")
            with open(source, "wb") as stream:
                stream.write(b"valid")
            for state in ("error", "conflict", "cancelled", "pending"):
                mark_file_state(db, "backup", 3, source, "",
                                state=state, source_crc="12345678", verified=True)
                self.assertFalse(cache_is_valid(db, "backup", 3, source, ""))


    def test_backup_cache_ttl_defaults_to_30_days_and_can_be_configured(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DATASENTINEL_BACKUP_CACHE_TTL_SECONDS", None)
            self.assertEqual(backup_cache_ttl_seconds(), 30 * 24 * 60 * 60)

        with patch.dict(os.environ, {"DATASENTINEL_BACKUP_CACHE_TTL_SECONDS": "0"}):
            self.assertEqual(backup_cache_ttl_seconds(), 0)

        with patch.dict(os.environ, {"DATASENTINEL_BACKUP_CACHE_TTL_SECONDS": "172800"}):
            self.assertEqual(backup_cache_ttl_seconds(), 2 * 24 * 60 * 60)

        with patch.dict(os.environ, {"DATASENTINEL_BACKUP_CACHE_TTL_SECONDS": "invalid"}):
            self.assertEqual(backup_cache_ttl_seconds(), 30 * 24 * 60 * 60)


    def test_legacy_integrity_cache_without_ctime_or_inode_is_reused(self):
        with tempfile.TemporaryDirectory() as temp:
            db = os.path.join(temp, "state.db")
            source = os.path.join(temp, "source.bin")
            with open(source, "wb") as stream:
                stream.write(b"previously verified content")

            mark_file_state(
                db, "integrity", 0, source, "",
                state="completed", source_crc="AABBCCDD", verified=True,
            )
            with connect_db(db) as conn:
                conn.execute("""
                    UPDATE operation_file_state
                    SET source_ctime_ns = NULL, source_inode = NULL
                    WHERE operation = 'integrity'
                """)

            self.assertTrue(cache_is_valid(
                db, "integrity", 0, source, "", max_age_seconds=3600
            ))
            # The compatibility behavior must not weaken other operation types.
            self.assertFalse(cache_is_valid(
                db, "backup", 0, source, "", max_age_seconds=3600
            ))

if __name__ == "__main__":
    unittest.main()


    def test_integrity_cache_uses_configured_validity_window(self):
        with tempfile.TemporaryDirectory() as temp:
            db = os.path.join(temp, "state.db")
            source = os.path.join(temp, "source.bin")
            with open(source, "wb") as stream:
                stream.write(b"stable content")
            mark_file_state(db, "integrity", 0, source, "",
                            state="completed", source_crc="AABBCCDD", verified=True)
            self.assertTrue(cache_is_valid(db, "integrity", 0, source, "",
                                            max_age_seconds=3600))
            self.assertFalse(cache_is_valid(db, "integrity", 0, source, "",
                                             max_age_seconds=0))

    def test_invalid_integrity_state_is_never_reused(self):
        with tempfile.TemporaryDirectory() as temp:
            db = os.path.join(temp, "state.db")
            source = os.path.join(temp, "source.bin")
            with open(source, "wb") as stream:
                stream.write(b"bad content")
            mark_file_state(db, "integrity", 0, source, "",
                            state="invalid", source_crc="AABBCCDD", verified=True)
            self.assertFalse(cache_is_valid(db, "integrity", 0, source, "",
                                             max_age_seconds=86400))
