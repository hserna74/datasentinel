import csv
import io
import os
import sqlite3
import tempfile
import unittest
import threading
import zlib
from datetime import datetime, timedelta
from types import SimpleNamespace

from flask import Flask, Response, jsonify, request

from database import connect_db
from routes.library import register_library_routes

class InlineTaskManager:
    """Test double that runs a registered handler synchronously for route assertions."""
    def __init__(self):
        self.handlers = {}
        self.tasks = []

    def register_handler(self, task_type, handler):
        self.handlers[task_type] = handler

    def submit(self, task_type, title, **kwargs):
        result = self.handlers[task_type](kwargs.get("payload", {}), threading.Event())
        task = {"id": "test-task", "task_type": task_type, "title": title,
                "status": "completed", "result": result}
        self.tasks.insert(0, task)
        return task

    def list_tasks(self, active_only=False, limit=200):
        return [] if active_only else self.tasks[:limit]

    def cancel(self, task_id):
        return {"id": task_id, "status": "cancelled"}


class DuplicateScanSqliteLockTests(unittest.TestCase):
    def test_crc_hashing_finishes_before_opening_cache_writer_connection(self):
        with tempfile.TemporaryDirectory() as temp:
            media_dir = os.path.join(temp, "photos")
            os.makedirs(media_dir)
            paths = [
                os.path.join(media_dir, "one.jpg"),
                os.path.join(media_dir, "two.jpg"),
            ]
            payload = b"same photo bytes for duplicate detection"
            for path in paths:
                with open(path, "wb") as photo:
                    photo.write(payload)

            db_path = os.path.join(temp, "photos.db")
            with connect_db(db_path) as conn:
                conn.execute(
                    "CREATE TABLE photos (filepath TEXT PRIMARY KEY, status TEXT, "
                    "mtime REAL, size INTEGER, crc32 TEXT)"
                )
                for path in paths:
                    stat = os.stat(path)
                    conn.execute(
                        "INSERT INTO photos (filepath, status, mtime, size, crc32) "
                        "VALUES (?, 'OK', ?, ?, NULL)",
                        (path, stat.st_mtime, stat.st_size),
                    )

            connection_count = 0
            hash_calls = 0

            def tracked_connect_db(path):
                nonlocal connection_count
                connection_count += 1
                return connect_db(path)

            def tracked_crc32(path):
                nonlocal hash_calls
                hash_calls += 1
                # The first connection only reads the candidate rows. A second
                # connection must not be opened for cache writes during hashing.
                self.assertEqual(connection_count, 1)
                with open(path, "rb") as photo:
                    return "%08X" % (zlib.crc32(photo.read()) & 0xFFFFFFFF)

            def is_path_in_media(path):
                try:
                    return os.path.commonpath([os.path.realpath(media_dir), os.path.realpath(path)]) == os.path.realpath(media_dir)
                except (OSError, ValueError):
                    return False

            core = SimpleNamespace(
                connect_db=tracked_connect_db,
                DB_PATH=db_path,
                MEDIA_DIR=media_dir,
                shutil=__import__("shutil"),
                jsonify=jsonify,
                is_read_only_mode=lambda: False,
                request=request,
                sqlite3=sqlite3,
                datetime=datetime,
                timedelta=timedelta,
                io=io,
                csv=csv,
                Response=Response,
                calculate_crc32=tracked_crc32,
                is_path_in_media=is_path_in_media,
                os=os,
                task_manager=InlineTaskManager(),
            )
            app = Flask(__name__)
            register_library_routes(app, core)

            response = app.test_client().get("/api/duplicates")

            self.assertEqual(response.status_code, 202)
            data = response.get_json()["task"]["result"]
            self.assertEqual(data["group_count"], 1)
            self.assertEqual(data["duplicate_files"], 1)
            self.assertEqual(hash_calls, 2)
            self.assertEqual(connection_count, 2)

            with connect_db(db_path) as conn:
                cached = conn.execute("SELECT COUNT(*) FROM photos WHERE crc32 IS NOT NULL").fetchone()[0]
            self.assertEqual(cached, 2)


if __name__ == "__main__":
    unittest.main()
