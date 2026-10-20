import os
import tempfile
import unittest
from unittest.mock import patch

import visual_similarity as similarity


class VisualSimilarityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = os.path.join(self.temp.name, "test.db")
        self.photo = os.path.join(self.temp.name, "one.jpg")
        self.other = os.path.join(self.temp.name, "two.jpg")
        self.video = os.path.join(self.temp.name, "clip.mp4")
        for path in (self.photo, self.other, self.video):
            with open(path, "wb") as handle:
                handle.write(b"fixture")

    def test_only_configured_photo_extensions_are_eligible(self):
        self.assertTrue(similarity.is_configured_photo(self.photo, [".jpg", "png"]))
        self.assertFalse(similarity.is_configured_photo(self.video, [".jpg", ".mp4"]))
        self.assertFalse(similarity.is_configured_photo(self.photo, [".jpg"], [".jpg"]))

    def test_band_index_returns_close_hashes_and_filters_distance(self):
        with patch.object(similarity, "calculate_phash", side_effect=[
            "0000000000000000", "0000000000000007", "00000000000000ff"
        ]):
            similarity.get_or_create_phash(self.db, self.photo, [".jpg"])
            similarity.get_or_create_phash(self.db, self.other, [".jpg"])
            third = os.path.join(self.temp.name, "three.jpg")
            with open(third, "wb") as handle:
                handle.write(b"fixture-three")
            similarity.get_or_create_phash(self.db, third, [".jpg"])
        # Distance 3 is returned; distance 8 is beyond the requested threshold.
        result = similarity.find_similar_photos(self.db, self.photo, [".jpg"], max_distance=3)
        self.assertEqual([row["filepath"] for row in result], [os.path.abspath(self.other)])
        self.assertEqual(result[0]["distance"], 3)

    def test_unchanged_fingerprint_is_reused(self):
        with patch.object(similarity, "calculate_phash", return_value="0123456789abcdef") as calc:
            first = similarity.get_or_create_phash(self.db, self.photo, [".jpg"])
            second = similarity.get_or_create_phash(self.db, self.photo, [".jpg"])
        self.assertEqual(first, second)
        calc.assert_called_once()

    def test_non_photo_never_calculates_hash(self):
        with patch.object(similarity, "calculate_phash") as calc:
            result = similarity.get_or_create_phash(self.db, self.video, [".jpg", ".mp4"])
        self.assertIsNone(result)
        calc.assert_not_called()

    def test_hamming_distance(self):
        self.assertEqual(similarity.hamming_distance("0000000000000000", "0000000000000007"), 3)

    def test_index_distance_is_limited_to_band_index_guarantee(self):
        with self.assertRaises(ValueError):
            similarity.find_similar_photos(
                self.db, self.photo, [".jpg"], max_distance=8
            )

    def test_cached_phash_requires_matching_file_signature_and_algorithm(self):
        with patch.object(similarity, "calculate_phash", return_value="0123456789abcdef"):
            expected = similarity.get_or_create_phash(self.db, self.photo, [".jpg"])
        self.assertEqual(
            similarity.get_cached_phash(self.db, self.photo, [".jpg"]), expected
        )
        self.assertIsNone(
            similarity.get_cached_phash(self.db, self.photo, [".jpg"], [".jpg"])
        )


if __name__ == "__main__":
    unittest.main()
