import sys
import unittest
from unittest.mock import MagicMock, patch

from pdf_validation import validate_pdf


class PdfValidatorTests(unittest.TestCase):
    @patch("pypdf.PdfReader")
    def test_valid_pdf(self, reader_class):
        reader = MagicMock()
        reader.is_encrypted = False
        reader.pages = [object(), object()]
        reader_class.return_value = reader
        self.assertEqual(validate_pdf("/tmp/valid.pdf"), ("VALIDATED", ""))
        reader_class.assert_called_once_with("/tmp/valid.pdf", strict=False)

    @patch("pypdf.PdfReader")
    def test_encrypted_pdf_is_unvalidated(self, reader_class):
        reader_class.return_value.is_encrypted = True
        self.assertEqual(
            validate_pdf("/tmp/encrypted.pdf"),
            ("UNVALIDATED", "PDF cifrado: solo se ha comprobado el CRC."),
        )

    @patch("pypdf.PdfReader", side_effect=ValueError("EOF marker missing"))
    def test_structural_error_is_invalid(self, _reader_class):
        self.assertEqual(validate_pdf("/tmp/broken.pdf"), ("INVALID", "EOF marker missing"))

    def test_missing_dependency_is_unvalidated(self):
        with patch.dict(sys.modules, {"pypdf": None}):
            status, detail = validate_pdf("/tmp/file.pdf")
        self.assertEqual(status, "UNVALIDATED")
        self.assertIn("No hay validador PDF instalado", detail)


if __name__ == "__main__":
    unittest.main()
