import os
import tempfile
import unittest
from unittest.mock import patch

from database import connect_db
from operation_manifest import ensure_operation_file_state_table
from crc_refresh_scheduler import (
    calculate_hourly_target,
    _configured_max_per_hour,
    ensure_crc_refresh_schedule_table,
    mark_crc_refresh_completed,
    schedule_due_crc_refreshes,
)


class FakeTaskManager:
    def __init__(self):
        self.submitted = []

    def submit(self, *args, **kwargs):
        self.submitted.append((args, kwargs))
        return {"id": str(len(self.submitted)), "status": "pending"}


class CrcRefreshSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "test.db")
        with connect_db(self.db_path) as conn:
            conn.execute("CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute(
                "INSERT INTO config(key, value) VALUES ('integrity_validity_hours', '24')"
            )
        ensure_operation_file_state_table(self.db_path)
        ensure_crc_refresh_schedule_table(self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _insert_crc_rows(self, count):
        with connect_db(self.db_path) as conn:
            for index in range(count):
                conn.execute(
                    """INSERT INTO operation_file_state
                       (operation, relation_id, filepath, destination_path, state,
                        source_size, source_mtime_ns, source_crc, verified_at)
                       VALUES ('integrity', 1, ?, '', 'completed', 10, 1, ?, 1000)""",
                    (f"/catalog/file-{index:04}.jpg", f"{index:08X}"),
                )

    def test_hourly_target_uses_validity_period_and_safety_cap(self):
        self.assertEqual(calculate_hourly_target(60000, 1440), 42)
        self.assertEqual(calculate_hourly_target(240, 24), 10)
        self.assertEqual(calculate_hourly_target(10000, 24), 100)
        self.assertEqual(calculate_hourly_target(0, 24), 0)

    def test_hourly_limit_comes_from_global_config(self):
        self.assertEqual(_configured_max_per_hour(self.db_path), 100)
        with connect_db(self.db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO config(key, value) VALUES ('crc_refresh_max_per_hour', '37')"
            )
        self.assertEqual(_configured_max_per_hour(self.db_path), 37)

    @patch("filesystem_backup.list_filesystem_backup_relations")
    def test_existing_crcs_are_spread_and_hourly_enqueues_are_bounded(self, relations):
        relations.return_value = [{"id": 1, "name": "Fotos"}]
        self._insert_crc_rows(240)
        queue = FakeTaskManager()

        first = schedule_due_crc_refreshes(
            self.db_path, queue, max_per_hour=5, now=1000
        )
        self.assertEqual(first["newly_scheduled"], 240)
        self.assertEqual(first["enqueued"], 0)

        second = schedule_due_crc_refreshes(
            self.db_path, queue, max_per_hour=5, now=1000 + 3600
        )
        self.assertLessEqual(second["enqueued"], 5)
        self.assertEqual(len(queue.submitted), second["enqueued"])
        self.assertTrue(all(
            item[0][0] == "catalog_file_refresh" for item in queue.submitted
        ))

    @patch("filesystem_backup.list_filesystem_backup_relations")
    def test_scheduler_uses_configured_global_hourly_limit(self, relations):
        relations.return_value = [{"id": 1, "name": "Fotos"}]
        self._insert_crc_rows(20)
        with connect_db(self.db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO config(key, value) VALUES ('crc_refresh_max_per_hour', '7')"
            )
        queue = FakeTaskManager()

        schedule_due_crc_refreshes(self.db_path, queue, now=1000)
        result = schedule_due_crc_refreshes(
            self.db_path, queue, now=1000 + 24 * 3600
        )

        self.assertEqual(result["max_per_hour"], 7)
        self.assertEqual(result["enqueued"], 7)
        self.assertEqual(len(queue.submitted), 7)

    def test_successful_refresh_starts_a_new_validity_window(self):
        mark_crc_refresh_completed(
            self.db_path, 7, "/catalog/photo.jpg", completed_at=2000
        )
        with connect_db(self.db_path) as conn:
            row = conn.execute(
                """SELECT next_due_at, last_enqueued_at
                   FROM crc_refresh_schedule
                   WHERE relation_id=7 AND filepath='/catalog/photo.jpg'"""
            ).fetchone()
        self.assertEqual(row[0], 2000 + 24 * 3600)
        self.assertIsNone(row[1])


if __name__ == "__main__":
    unittest.main()
