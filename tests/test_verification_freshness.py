import unittest
from datetime import datetime, timedelta

from routes.health_center import verification_freshness


class VerificationFreshnessTests(unittest.TestCase):
    def test_recent_completed_verification_is_fresh(self):
        now = datetime(2026, 10, 21, 12, 0, 0)
        result = verification_freshness(
            {"start_time": (now - timedelta(hours=2)).isoformat(),
             "end_time": (now - timedelta(hours=1)).isoformat()},
            24,
            now=now,
        )
        self.assertFalse(result["is_stale"])
        self.assertEqual(result["age_hours"], 1.0)
        self.assertEqual(result["max_age_hours"], 24)

    def test_old_verification_is_stale(self):
        now = datetime(2026, 10, 21, 12, 0, 0)
        result = verification_freshness(
            {"start_time": (now - timedelta(hours=30)).isoformat(),
             "end_time": (now - timedelta(hours=30)).isoformat()},
            24,
            now=now,
        )
        self.assertTrue(result["is_stale"])
        self.assertEqual(result["age_hours"], 30.0)

    def test_missing_or_invalid_timestamp_is_not_silently_fresh(self):
        self.assertTrue(verification_freshness({"status": "COMPLETED"}, 24)["is_stale"])
        self.assertTrue(verification_freshness({"end_time": "not-a-date"}, 24)["is_stale"])

    def test_no_verification_reports_no_age(self):
        result = verification_freshness(None, 168)
        self.assertFalse(result["is_stale"])
        self.assertIsNone(result["age_hours"])


if __name__ == "__main__":
    unittest.main()
