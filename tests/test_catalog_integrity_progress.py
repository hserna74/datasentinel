import json
import os
import tempfile
import threading
import unittest

from database import connect_db
from filesystem_backup import (
    ensure_filesystem_backup_table,
    reconcile_catalog_file_registry,
    run_catalog_operation,
    ensure_file_type_table,
)


class CatalogIntegrityProgressTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = self.temp.name
        self.db_path = os.path.join(self.root, "state.db")
        self.source = os.path.join(self.root, "photos")
        os.makedirs(self.source)
        ensure_filesystem_backup_table(self.db_path)
        with connect_db(self.db_path) as conn:
            conn.execute(
                """INSERT INTO filesystem_backup_relations
                   (name, source_path, destination_path, source_read_only, enabled)
                   VALUES (?, ?, NULL, 1, 1)""",
                ("Photos", self.source),
            )
        # Keep this suite focused on CRC-cache progress for an empty photo category.
        ensure_file_type_table(self.db_path)
        with connect_db(self.db_path) as conn:
            conn.execute("UPDATE filesystem_file_types SET extensions = ? WHERE category = ?", ("", "Fotos"))

    def tearDown(self):
        self.temp.cleanup()

    def _write(self, relative_path, content=b"test file"):
        path = os.path.join(self.source, relative_path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as stream:
            stream.write(content)
        return path

    def test_reconciliation_registers_new_files_without_resetting_existing_state(self):
        existing = self._write("existing.jpg")
        added = self._write("added.jpg")
        with connect_db(self.db_path) as conn:
            relation_id = conn.execute(
                "SELECT id FROM filesystem_backup_relations"
            ).fetchone()[0]
        from operation_manifest import mark_file_state
        mark_file_state(
            self.db_path, "integrity", relation_id, existing, "",
            state="completed", source_crc="AABBCCDD", verified=True,
        )

        result = reconcile_catalog_file_registry(self.db_path)
        self.assertEqual(result["discovered"], 2)
        self.assertEqual(result["inserted"], 1)
        with connect_db(self.db_path) as conn:
            states = {
                row[0]: row[1]
                for row in conn.execute(
                    """SELECT filepath, state FROM operation_file_state
                       WHERE operation='integrity' AND relation_id=?""",
                    (relation_id,),
                )
            }
        self.assertEqual(states[existing], "completed")
        self.assertEqual(states[added], "pending")

        with connect_db(self.db_path) as conn:
            event = conn.execute(
                """SELECT priority, category, message, details
                   FROM events ORDER BY id DESC LIMIT 1"""
            ).fetchone()
        self.assertEqual(event[0], "INFO")
        self.assertEqual(event[1], "catalog")
        self.assertIn("2 presentes en origen", event[2])
        self.assertIn("1 ya registrados", event[2])
        self.assertIn("1 nuevos añadidos", event[2])
        details = json.loads(event[3])
        self.assertEqual(details["discovered"], 2)
        self.assertEqual(details["already_registered"], 1)
        self.assertEqual(details["inserted"], 1)

    def test_integrity_progress_counts_only_files_due_for_recheck(self):
        self._write("one.jpg", b"one")
        self._write("two.jpg", b"two")
        updates = []
        first = run_catalog_operation(
            self.db_path, "integrity", [1], threading.Event(), updates.append
        )
        self.assertEqual(first["catalog_total"], 2)
        self.assertEqual(first["pending_total"], 2)
        self.assertEqual(first["processed"], 2)

        updates.clear()
        second = run_catalog_operation(
            self.db_path, "integrity", [1], threading.Event(), updates.append
        )
        self.assertEqual(second["catalog_total"], 2)
        self.assertEqual(second["pending_total"], 0)
        self.assertEqual(second["processed"], 0)
        # The queue now receives an initial catalog-preparation heartbeat;
        # when there is no work left, the final preparation update is 100%.
        self.assertEqual(updates[-1]["progress"], 100)
        self.assertIn("Catálogo: 2 archivos; requieren comprobación: 0",
                      updates[-1]["message"])

    def test_reconciliation_returns_new_files_with_catalog_and_metadata(self):
        added = self._write("nested/new.jpg", b"new data")
        result = reconcile_catalog_file_registry(self.db_path)
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(len(result["new_files"]), 1)
        discovered = result["new_files"][0]
        self.assertEqual(discovered["catalog_name"], "Photos")
        self.assertEqual(discovered["filepath"], added)
        self.assertEqual(discovered["size"], os.path.getsize(added))
        self.assertEqual(discovered["mtime"], os.stat(added).st_mtime)

    def test_reconciliation_invalidates_crc_when_file_metadata_changes(self):
        path = self._write("changed.jpg", b"before")
        with connect_db(self.db_path) as conn:
            relation_id = conn.execute("SELECT id FROM filesystem_backup_relations").fetchone()[0]
        from operation_manifest import mark_file_state
        mark_file_state(self.db_path, "integrity", relation_id, path, "",
                        state="completed", source_crc="AABBCCDD", verified=True)
        with open(path, "wb") as stream:
            stream.write(b"after content changed")
        result = reconcile_catalog_file_registry(self.db_path)
        self.assertEqual(result["inserted"], 0)
        with connect_db(self.db_path) as conn:
            row = conn.execute(
                """SELECT state, source_size, source_mtime_ns, source_crc, verified_at
                   FROM operation_file_state WHERE operation='integrity'
                   AND relation_id=? AND filepath=? AND destination_path=''""",
                (relation_id, path),
            ).fetchone()
        self.assertEqual(row[0], "pending")
        self.assertEqual(row[1], os.path.getsize(path))
        self.assertIsNone(row[3])
        self.assertIsNone(row[4])


if __name__ == "__main__":
    unittest.main()
