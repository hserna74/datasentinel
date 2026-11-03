import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace

from flask import Flask, jsonify, render_template, request

from database import connect_db
from routes.task_queue import register_task_queue_routes
from task_manager import TaskNotFound


class TaskDetailRowSerializationTests(unittest.TestCase):
    def test_scan_detail_serializes_sqlite_rows_as_objects(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "detail.sqlite")
            with connect_db(db_path) as conn:
                conn.execute("""
                    CREATE TABLE scans (
                        id INTEGER PRIMARY KEY, start_time TEXT, end_time TEXT,
                        status TEXT, total_scanned INTEGER, corrupt_count INTEGER,
                        missing_count INTEGER, duration_seconds REAL
                    )
                """)
                conn.execute("""
                    CREATE TABLE scan_issues (
                        scan_id INTEGER, filepath TEXT, status TEXT,
                        error TEXT, last_checked TEXT
                    )
                """)
                conn.execute("""
                    INSERT INTO scans VALUES
                    (7, 'start', 'end', 'COMPLETED', 3, 1, 0, 12.5)
                """)
                conn.execute("""
                    INSERT INTO scan_issues VALUES
                    (7, '/media/bad.jpg', 'CORRUPT', 'Invalid image', 'checked')
                """)

            class Manager:
                def get(self, task_id):
                    return {"id": task_id, "result": {}}

                def list_file_results(self, task_id):
                    return []

                def list_execution_refs(self, task_id):
                    return [{"ref_type": "scan", "ref_id": "7"}]

                def list_tasks(self, active_only=False, limit=200):
                    return []

            core = SimpleNamespace(
                task_manager=Manager(), request=request, jsonify=jsonify,
                render_template=render_template, TaskNotFound=TaskNotFound,
                connect_db=connect_db, DB_PATH=db_path, sqlite3=sqlite3,
            )
            app = Flask(__name__)
            register_task_queue_routes(app, core)

            response = app.test_client().get("/api/tasks/task-1/detail")

            self.assertEqual(response.status_code, 200)
            payload = response.get_json()
            self.assertEqual(payload["executions"][0]["summary"]["total_scanned"], 3)
            self.assertEqual(payload["executions"][0]["files"][0]["filepath"], "/media/bad.jpg")


if __name__ == "__main__":
    unittest.main()
