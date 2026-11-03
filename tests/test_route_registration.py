import unittest
from types import SimpleNamespace

from flask import Flask

from routes import register_routes
from task_manager import TaskNotFound


class RouteRegistrationTests(unittest.TestCase):
    def test_all_route_modules_register_without_changing_public_paths(self):
        # Registration only: handlers are not invoked and no database or NAS files are touched.
        class RegistrationOnlyTaskManager:
            def register_handler(self, task_type, handler):
                pass
            def list_tasks(self, active_only=False, limit=200):
                return []
            def submit(self, task_type, title, **kwargs):
                return {"id": "test", "task_type": task_type, "status": "pending"}
            def cancel(self, task_id):
                return {"id": task_id, "status": "cancelled"}

        class RegistrationOnlyScheduler:
            def add_job(self, *args, **kwargs):
                pass
            def reschedule_job(self, *args, **kwargs):
                pass

        core = SimpleNamespace(**{
            "connect_db": object(), "DB_PATH": "/tmp/test.db", "MEDIA_DIR": "/tmp/photos",
            "shutil": object(), "jsonify": object(), "is_read_only_mode": object(),
            "request": object(), "sqlite3": object(), "datetime": object(), "timedelta": object(),
            "io": object(), "csv": object(), "Response": object(), "calculate_crc32": object(),
            "is_path_in_media": object(), "os": object(), "get_verified_backup": object(),
            "QUARANTINE_DIR": "/tmp/quarantine", "send_file": object(), "logger": object(),
            "ensure_events_table": object(), "query_events": object(), "LOG_PATH": "/tmp/app.log",
            "get_config": lambda key: "168", "get_ui_language": object(), "send_email_notification": object(),
            "scheduler": RegistrationOnlyScheduler(), "render_template": object(),
            "task_manager": RegistrationOnlyTaskManager(), "TaskNotFound": TaskNotFound,
        })
        app = Flask(__name__)
        register_routes(app, core)
        expected = {
            "/api/health", "/api/health-center", "/health-center", "/api/backup/recovery-test",
            "/api/statistics", "/api/statistics/export.csv",
            "/api/duplicates", "/api/duplicates/delete", "/api/photo/restore",
            "/api/scans/<int:scan_id>/details", "/api/photo/preview", "/api/events",
            "/api/logs", "/api/config", "/",
            "/api/tasks/history", "/scheduler", "/api/schedules", "/api/schedules/<int:schedule_id>",
            "/api/schedules/<int:schedule_id>/<action>",
        }
        self.assertTrue(expected.issubset({rule.rule for rule in app.url_map.iter_rules()}))


if __name__ == "__main__":
    unittest.main()
