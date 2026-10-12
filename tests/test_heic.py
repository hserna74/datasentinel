import os
import unittest
from unittest.mock import MagicMock, patch

from heif_support import is_heif_corrupt


class HeifSupportTests(unittest.TestCase):
    @patch("heif_support.Image.open")
    def test_valid_heif_is_verified_and_loaded(self, image_open):
        image_open.return_value.__enter__.return_value = MagicMock()
        corrupt, error = is_heif_corrupt("/photos/example.heic")
        self.assertFalse(corrupt)
        self.assertIsNone(error)
        self.assertEqual(image_open.call_count, 2)

    @patch("heif_support.Image.open", side_effect=OSError("invalid HEIF container"))
    def test_decode_error_is_reported_in_english_by_default(self, _image_open):
        with patch.dict(os.environ, {"APP_LANGUAGE": "en"}):
            corrupt, error = is_heif_corrupt("/photos/broken.heic")
        self.assertTrue(corrupt)
        self.assertIn("HEIC/HEIF decoding failed with pillow-heif", error)
        self.assertIn("invalid HEIF container", error)

    @patch("heif_support.Image.open", side_effect=OSError("contenedor HEIF no válido"))
    def test_decode_error_is_reported_in_spanish(self, _image_open):
        with patch.dict(os.environ, {"APP_LANGUAGE": "es"}):
            corrupt, error = is_heif_corrupt("/photos/roto.heic")
        self.assertTrue(corrupt)
        self.assertIn("Error al decodificar HEIC/HEIF con pillow-heif", error)
        self.assertIn("contenedor HEIF no válido", error)


if __name__ == "__main__":
    unittest.main()
