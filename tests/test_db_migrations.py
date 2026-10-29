import os
import tempfile
import unittest

from database import connect_db
from operation_manifest import ensure_operation_file_state_table


class SchemaMigrationTests(unittest.TestCase):
    def test_crc_index_migration_is_versioned_narrow_and_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            db = os.path.join(temp, "state.db")
            ensure_operation_file_state_table(db)
            ensure_operation_file_state_table(db)
            with connect_db(db) as conn:
                columns = [row[2] for row in conn.execute(
                    "PRAGMA index_info(idx_operation_file_state_crc_groups)"
                )]
                self.assertEqual(
                    columns, ["operation", "state", "source_crc", "source_size"]
                )
                self.assertEqual(
                    conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0],
                    1,
                )
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE version=1").fetchone()[0],
                    1,
                )

    def test_migration_preserves_existing_operation_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            db = os.path.join(temp, "state.db")
            ensure_operation_file_state_table(db)
            with connect_db(db) as conn:
                conn.execute("""
                    INSERT INTO operation_file_state
                    (operation, relation_id, filepath, destination_path, state, source_crc, source_size)
                    VALUES ('integrity', 0, '/sample.jpg', '', 'completed', 'AABBCCDD', 12)
                """)
            ensure_operation_file_state_table(db)
            with connect_db(db) as conn:
                row = conn.execute("""
                    SELECT state, source_crc, source_size FROM operation_file_state
                    WHERE operation='integrity' AND filepath='/sample.jpg'
                """).fetchone()
                self.assertEqual(row, ("completed", "AABBCCDD", 12))


if __name__ == "__main__":
    unittest.main()
