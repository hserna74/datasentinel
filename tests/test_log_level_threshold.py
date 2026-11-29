import logging
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from flask import Flask, jsonify, request

from routes.observability import register_observability_routes


class LogLevelThresholdTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.log_path = Path(self.tempdir.name) / "app.log"
        self.log_path.write_text(
            "2026-10-23 08:00:00 DEBUG debug detail\n"
            "2026-10-23 08:00:01 INFO started\n"
            "2026-10-23 08:00:02 WARNING degraded\n"
            "2026-10-23 08:00:03 ERROR failed\n"
            "2026-10-23 08:00:04 CRITICAL unavailable\n",
            encoding="utf-8",
        )
        app = Flask(__name__)
        core = SimpleNamespace(
            sqlite3=sqlite3,
            logger=logging.getLogger(__name__),
            DB_PATH=str(Path(self.tempdir.name) / "events.db"),
            ensure_events_table=lambda _path: None,
            query_events=lambda *_args, **_kwargs: [],
            request=request,
            jsonify=jsonify,
            LOG_PATH=str(self.log_path),
        )
        register_observability_routes(app, core)
        self.client = app.test_client()

    def tearDown(self):
        self.tempdir.cleanup()

    def test_default_threshold_is_info_and_includes_more_severe_levels(self):
        response = self.client.get("/api/logs")
        self.assertEqual(response.status_code, 200)
        lines = response.get_json()["lines"]
        self.assertEqual(len(lines), 4)
        self.assertTrue(all(" DEBUG " not in line for line in lines))

    def test_warning_threshold_includes_warning_error_and_critical(self):
        response = self.client.get("/api/logs?level=WARNING")
        self.assertEqual(response.status_code, 200)
        lines = response.get_json()["lines"]
        self.assertEqual(len(lines), 3)
        self.assertTrue(all(any(f" {level} " in line for level in ("WARNING", "ERROR", "CRITICAL")) for line in lines))

    def test_error_threshold_includes_error_and_critical(self):
        response = self.client.get("/api/logs?level=ERROR")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.get_json()["lines"]), 2)

    def test_critical_threshold_includes_only_critical(self):
        response = self.client.get("/api/logs?level=CRITICAL")
        self.assertEqual(response.status_code, 200)
        lines = response.get_json()["lines"]
        self.assertEqual(len(lines), 1)
        self.assertIn(" CRITICAL ", lines[0])

    def test_debug_keeps_all_levels_for_diagnostics(self):
        response = self.client.get("/api/logs?level=DEBUG")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.get_json()["lines"]), 5)

    def test_severity_filter_finds_matching_entries_behind_debug_noise(self):
        entries = ["2026-10-23 09:00:00 ERROR important failure\n"]
        entries.extend(
            f"2026-10-23 09:00:{index % 60:02d} DEBUG noisy detail {index}\n"
            for index in range(250)
        )
        self.log_path.write_text("".join(entries), encoding="utf-8")
        response = self.client.get("/api/logs?level=ERROR&limit=10")
        self.assertEqual(response.status_code, 200)
        lines = response.get_json()["lines"]
        self.assertEqual(len(lines), 1)
        self.assertIn(" ERROR ", lines[0])


if __name__ == "__main__":
    unittest.main()
