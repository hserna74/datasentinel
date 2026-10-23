import unittest
from unittest.mock import MagicMock, patch

import backup


class RecentIntegrityCrcTests(unittest.TestCase):
    @patch("backup.connect_db")
    @patch("backup.cache_is_valid")
    @patch("backup.os.path.isfile", return_value=True)
    def test_reuses_crc_when_integrity_result_is_fresh(self, _isfile, cache_valid, connect_db):
        cache_valid.return_value = True
        conn = MagicMock()
        conn.__enter__.return_value = conn
        conn.execute.return_value.fetchone.return_value = ("a1b2c3d4",)
        connect_db.return_value = conn

        result = backup.recent_integrity_crc("/tmp/db.sqlite", "/backup/file.bin", 3600)

        self.assertEqual(result, "A1B2C3D4")
        cache_valid.assert_called_once_with(
            "/tmp/db.sqlite", "integrity", 0, "/backup/file.bin", "",
            max_age_seconds=3600,
        )

    @patch("backup.cache_is_valid", return_value=False)
    @patch("backup.os.path.isfile", return_value=True)
    def test_expired_or_changed_integrity_result_is_not_reused(self, _isfile, cache_valid):
        self.assertIsNone(backup.recent_integrity_crc("/tmp/db.sqlite", "/backup/file.bin", 3600))

    @patch("backup.connect_db")
    @patch("backup.cache_is_valid", return_value=True)
    @patch("backup.os.path.isfile", return_value=True)
    def test_missing_stored_crc_is_not_reused(self, _isfile, _cache_valid, connect_db):
        conn = MagicMock()
        conn.__enter__.return_value = conn
        conn.execute.return_value.fetchone.return_value = (None,)
        connect_db.return_value = conn

        self.assertIsNone(backup.recent_integrity_crc("/tmp/db.sqlite", "/backup/file.bin", 3600))

    def test_integrity_window_is_bounded_and_converted_to_seconds(self):
        self.assertEqual(backup.integrity_validity_seconds(lambda _key: "24"), 86400)
        self.assertEqual(backup.integrity_validity_seconds(lambda _key: "99999"), 8760 * 3600)
        self.assertEqual(backup.integrity_validity_seconds(lambda _key: "invalid"), 8 * 3600)


if __name__ == "__main__":
    unittest.main()
