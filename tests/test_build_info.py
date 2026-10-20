import os
import unittest
from unittest.mock import patch

from build_info import get_build_info


class BuildInfoTests(unittest.TestCase):
    def test_returns_build_number_short_commit_and_date(self):
        with patch.dict(os.environ, {
            "DATASENTINEL_BUILD_NUMBER": "1042",
            "DATASENTINEL_BUILD_COMMIT": "abcdef0123456789",
            "DATASENTINEL_BUILD_DATE": "2026-10-20T20:00:00Z",
        }, clear=False):
            info = get_build_info()

        self.assertEqual(info["number"], "1042")
        self.assertEqual(info["commit"], "abcdef0")
        self.assertEqual(info["date"], "2026-10-20T20:00:00Z")

    def test_missing_metadata_has_safe_fallbacks(self):
        keys = (
            "DATASENTINEL_BUILD_NUMBER",
            "DATASENTINEL_BUILD_COMMIT",
            "DATASENTINEL_BUILD_DATE",
        )
        with patch.dict(os.environ, {key: "" for key in keys}, clear=False):
            info = get_build_info()

        self.assertEqual(info, {
            "number": "Desconocida",
            "commit": "unknown",
            "date": "unknown",
        })


if __name__ == "__main__":
    unittest.main()
