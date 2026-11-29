import tempfile
import unittest
from unittest.mock import patch

import events


class EventTableInitializationTests(unittest.TestCase):
    def test_schema_is_initialized_once_per_database_path(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = temp_dir + "/events.db"
            with patch("events.connect_db", wraps=events.connect_db) as connect:
                events.ensure_events_table(db_path)
                first_call_count = connect.call_count
                events.ensure_events_table(db_path)
                self.assertEqual(first_call_count, 1)
                self.assertEqual(connect.call_count, first_call_count)

            events.emit_event(db_path, "INFO", "test", "event persisted")
            result = events.query_events(db_path, limit=10)
            self.assertEqual(result["count"], 1)
            self.assertEqual(result["events"][0]["message"], "event persisted")


if __name__ == "__main__":
    unittest.main()
