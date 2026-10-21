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


    def test_cached_hash_is_pending_when_similarity_bands_are_missing_and_index_is_repaired(self):
        with patch.object(similarity, "calculate_phash", return_value="0123456789abcdef") as calc:
            expected = similarity.get_or_create_phash(self.db, self.photo, [".jpg"])
        calc.assert_called_once()

        with similarity.connect_db(self.db) as conn:
            conn.execute(
                "DELETE FROM visual_hash_bands WHERE filepath = ? AND band_index = 3",
                (os.path.abspath(self.photo),),
            )

        # A stored pHash without its search-map bands is not a valid cache hit.
        self.assertIsNone(similarity.get_cached_phash(self.db, self.photo, [".jpg"]))

        # The existing pHash is enough to rebuild the index; decoding the image
        # and recalculating the fingerprint should not be necessary.
        with patch.object(
            similarity, "calculate_phash",
            side_effect=AssertionError("No debe recalcularse una huella ya válida"),
        ):
            repaired = similarity.get_or_create_phash(self.db, self.photo, [".jpg"])

        self.assertEqual(repaired, expected)
        self.assertEqual(
            similarity.get_cached_phash(self.db, self.photo, [".jpg"]), expected
        )
        with similarity.connect_db(self.db) as conn:
            rows = conn.execute(
                """SELECT band_index, band_value FROM visual_hash_bands
                   WHERE filepath = ? AND algorithm = ? ORDER BY band_index""",
                (os.path.abspath(self.photo), similarity.ALGORITHM),
            ).fetchall()
        self.assertEqual(
            [(row[0], row[1]) for row in rows],
            list(enumerate(similarity._bands(expected))),
        )


if __name__ == "__main__":
    unittest.main()
