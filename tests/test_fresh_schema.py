import os
import tempfile
import unittest

from database import connect_db
from operation_manifest import ensure_operation_file_state_table


class FreshSchemaTests(unittest.TestCase):
    def test_crc_index_is_narrow_and_initialization_is_idempotent(self):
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
                tables = {row[0] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )}
                self.assertNotIn("schema_migrations", tables)

    def test_foreign_keys_are_enabled_for_new_database(self):
        with tempfile.TemporaryDirectory() as temp:
            with connect_db(os.path.join(temp, "fresh.db")) as conn:
                self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
