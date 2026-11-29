"""Tests for the persistent task queue (standard-library unittest)."""
import os
import tempfile
import threading
import time
import unittest

from task_manager import TaskManager


class TaskManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "tasks.sqlite")
        self.manager = TaskManager(self.db)
        # unittest cleanups run in reverse registration order: stop the worker
        # before removing its SQLite directory.
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.manager.close)

    def test_fifo_tasks_are_serialized_and_persisted(self):
        active = 0
        max_active = 0
        guard = threading.Lock()

        def handler(payload, cancel_event):
            nonlocal active, max_active
            with guard:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.04)
            with guard:
                active -= 1
            return {"processed": payload["n"]}

        self.manager.register_handler("test", handler)
        first = self.manager.submit("test", "first", payload={"n": 1})
        second = self.manager.submit("test", "second", payload={"n": 2})

        # Handler completion happens just before the worker persists the final
        # status. Poll the persisted state instead of asserting in that race.
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            first_status = self.manager.get(first["id"])["status"]
            second_status = self.manager.get(second["id"])["status"]
            if first_status == second_status == "completed":
                break
            time.sleep(0.01)

        self.assertEqual(max_active, 1)
        self.assertEqual(self.manager.get(first["id"])["status"], "completed")
        self.assertEqual(self.manager.get(second["id"])["status"], "completed")
        self.assertEqual(self.manager.get(second["id"])["result"], {"processed": 2})

    def test_task_file_results_and_execution_refs_are_persisted(self):
        self.manager.register_handler("test", lambda payload, cancel_event: {"ok": True})
        task = self.manager.submit("test", "with details")
        task_id = task["id"]
        self.manager.link_execution(task_id, "scan", 42)
        self.manager.record_file_result(
            task_id, "/media/a.jpg", "OK",
            catalog_name="Photos", detail="Integrity check passed",
        )
        self.manager.record_file_result(
            task_id, "/media/a.jpg", "CORRUPT",
            catalog_name="Photos", detail="Updated outcome",
        )
        refs = self.manager.list_execution_refs(task_id)
        self.assertEqual(len(refs), 1)
        self.assertEqual(refs[0]["ref_type"], "scan")
        self.assertEqual(refs[0]["ref_id"], "42")
        self.manager.record_file_result(
            task_id, "/media/a.jpg", "OK",
            catalog_name="Videos", detail="Separate catalog result",
        )
        files = self.manager.list_file_results(task_id)
        self.assertEqual(len(files), 2)
        photos = next(row for row in files if row["catalog_name"] == "Photos")
        videos = next(row for row in files if row["catalog_name"] == "Videos")
        self.assertEqual(photos["filepath"], "/media/a.jpg")
        self.assertEqual(photos["status"], "CORRUPT")
        self.assertEqual(photos["detail"], "Updated outcome")
        self.assertEqual(videos["status"], "OK")

    def test_idempotency_key_reuses_active_task(self):
        started = threading.Event()
        release = threading.Event()

        def handler(payload, cancel_event):
            started.set()
            release.wait(2)
            return {"ok": True}

        self.manager.register_handler("test", handler)
        running = self.manager.submit(
            "test", "same file", payload={"filepath": "/media/a.jpg"},
            idempotency_key="/media/a.jpg",
        )
        self.assertTrue(started.wait(2))
        duplicate_running = self.manager.submit(
            "test", "same file again", payload={"filepath": "/media/a.jpg"},
            idempotency_key="/media/a.jpg",
        )
        self.assertEqual(duplicate_running["id"], running["id"])

        pending = self.manager.submit(
            "test", "another file", payload={"filepath": "/media/b.jpg"},
            idempotency_key="/media/b.jpg",
        )
        duplicate_pending = self.manager.submit(
            "test", "another file again", payload={"filepath": "/media/b.jpg"},
            idempotency_key="/media/b.jpg",
        )
        self.assertEqual(duplicate_pending["id"], pending["id"])
        release.set()

    def test_concurrent_submissions_with_same_key_create_one_active_task(self):
        started = threading.Event()
        release = threading.Event()
        barrier = threading.Barrier(8)
        results = []
        errors = []

        def handler(payload, cancel_event):
            started.set()
            release.wait(3)
            return {"ok": True}

        self.manager.register_handler("test", handler)

        def submit_same_task():
            try:
                barrier.wait(timeout=3)
                result = self.manager.submit(
                    "test", "concurrent duplicate", idempotency_key="same-file-version"
                )
                results.append(result["id"])
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=submit_same_task) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)

        try:
            self.assertFalse(errors, f"Unexpected submission errors: {errors}")
            self.assertTrue(all(not thread.is_alive() for thread in threads))
            self.assertEqual(len(results), 8)
            self.assertEqual(len(set(results)), 1)
            self.assertTrue(started.wait(2))
            active = [
                task for task in self.manager.list_tasks(active_only=True)
                if task["task_type"] == "test"
                and task["idempotency_key"] == "same-file-version"
            ]
            self.assertEqual(len(active), 1)
        finally:
            release.set()

    def test_idempotency_key_can_be_reused_after_task_finishes(self):
        def handler(payload, cancel_event):
            return {"ok": True}

        self.manager.register_handler("test", handler)
        first = self.manager.submit("test", "first", idempotency_key="/media/a.jpg")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if self.manager.get(first["id"])["status"] == "completed":
                break
            time.sleep(0.01)
        self.assertEqual(self.manager.get(first["id"])["status"], "completed")

        second = self.manager.submit("test", "second", idempotency_key="/media/a.jpg")
        self.assertNotEqual(first["id"], second["id"])

    def test_migrates_legacy_permanent_idempotency_constraint(self):
        # Simulate a database created by an older release with a table-level UNIQUE.
        import sqlite3
        legacy_db = os.path.join(self.tmp.name, "legacy.sqlite")
        with sqlite3.connect(legacy_db) as conn:
            conn.execute("""CREATE TABLE tasks (
                id TEXT PRIMARY KEY, task_type TEXT NOT NULL, title TEXT NOT NULL,
                catalog_name TEXT, payload_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL, created_at TEXT NOT NULL, started_at TEXT,
                finished_at TEXT, progress REAL NOT NULL DEFAULT 0, message TEXT,
                result_json TEXT, error TEXT, cancel_requested INTEGER NOT NULL DEFAULT 0,
                idempotency_key TEXT, UNIQUE(task_type, idempotency_key)
            )""")
            conn.execute("""INSERT INTO tasks
                (id, task_type, title, status, created_at, idempotency_key)
                VALUES ('old-task', 'test', 'historical', 'completed',
                        '2026-01-01T00:00:00+00:00', 'same-key')""")
        migrated = TaskManager(legacy_db, auto_start=False)
        self.addCleanup(migrated.close)
        migrated.register_handler("test", lambda payload, cancel_event: {"ok": True})
        new_task = migrated.submit("test", "new execution", idempotency_key="same-key")
        self.assertNotEqual(new_task["id"], "old-task")
        self.assertEqual(migrated.get("old-task")["status"], "completed")

    def test_pending_task_can_be_cancelled(self):
        gate = threading.Event()
        started = threading.Event()

        def handler(payload, cancel_event):
            started.set()
            gate.wait(2)
            return {"ok": True}

        self.manager.register_handler("test", handler)
        running = self.manager.submit("test", "running")
        self.assertTrue(started.wait(2))
        pending = self.manager.submit("test", "pending")
        result = self.manager.cancel(pending["id"])
        self.assertEqual(result["status"], "cancelled")
        gate.set()
        deadline = time.time() + 3
        while time.time() < deadline and self.manager.get(running["id"])["status"] == "running":
            time.sleep(0.02)
        self.assertEqual(self.manager.get(pending["id"])["status"], "cancelled")

    def test_running_task_receives_cancellation_event(self):
        started = threading.Event()
        observed = threading.Event()

        def handler(payload, cancel_event):
            started.set()
            if cancel_event.wait(2):
                observed.set()
            return {"ok": True}

        self.manager.register_handler("test", handler)
        task = self.manager.submit("test", "cancel running")
        self.assertTrue(started.wait(2))
        self.manager.cancel(task["id"])
        self.assertTrue(observed.wait(2))
        deadline = time.time() + 2
        while time.time() < deadline and self.manager.get(task["id"])["status"] == "running":
            time.sleep(0.02)
        self.assertEqual(self.manager.get(task["id"])["status"], "cancelled")

    def test_cancel_all_cancels_pending_and_requests_running_stop(self):
        started = threading.Event()
        observed_cancel = threading.Event()
        release = threading.Event()

        def handler(payload, cancel_event):
            started.set()
            if cancel_event.wait(2):
                observed_cancel.set()
            release.wait(1)
            return {"ok": True}

        self.manager.register_handler("test", handler)
        running = self.manager.submit("test", "running")
        self.assertTrue(started.wait(2))
        pending = self.manager.submit("test", "pending")

        result = self.manager.cancel_all()

        self.assertEqual(result["pending_cancelled"], 1)
        self.assertEqual(result["running_cancellation_requested"], 1)
        self.assertEqual(self.manager.get(pending["id"])["status"], "cancelled")
        self.assertTrue(self.manager.get(running["id"])["cancel_requested"])
        self.assertTrue(observed_cancel.wait(2))
        release.set()

        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and self.manager.get(running["id"])["status"] == "running":
            time.sleep(0.01)
        self.assertEqual(self.manager.get(running["id"])["status"], "cancelled")

    def test_clear_history_deletes_only_finished_tasks_and_details(self):
        with self.manager._connect() as conn:
            conn.execute("""
                INSERT INTO tasks (id, task_type, title, status, created_at)
                VALUES ('finished', 'test', 'finished', 'completed', '2026-01-01T00:00:00+00:00')
            """)
            conn.execute("""
                INSERT INTO tasks (id, task_type, title, status, created_at)
                VALUES ('active', 'test', 'active', 'running', '2026-01-02T00:00:00+00:00')
            """)
            conn.execute("""
                INSERT INTO task_execution_refs (task_id, ref_type, ref_id)
                VALUES ('finished', 'scan', '17')
            """)
            conn.execute("""
                INSERT INTO task_file_results (task_id, filepath, status)
                VALUES ('finished', '/media/old.jpg', 'OK')
            """)

        self.assertEqual(self.manager.clear_history(), 1)
        self.assertEqual(self.manager.get('active')['status'], 'running')
        with self.manager._connect() as conn:
            self.assertIsNone(conn.execute("SELECT id FROM tasks WHERE id='finished'").fetchone())
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM task_execution_refs").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM task_file_results").fetchone()[0], 0)

    def test_restart_marks_orphaned_running_tasks_interrupted(self):
        self.manager.close()
        with self.manager._connect() as conn:
            conn.execute("""
                INSERT INTO tasks (id, task_type, title, status, created_at)
                VALUES ('orphan', 'test', 'orphan', 'running', '2026-01-01T00:00:00+00:00')
            """)
        recovered = TaskManager(self.db, auto_start=False)
        self.addCleanup(recovered.close)
        self.assertEqual(recovered.get("orphan")["status"], "interrupted")


if __name__ == "__main__":
    unittest.main()
