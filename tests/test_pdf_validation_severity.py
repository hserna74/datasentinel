import logging
import unittest
from unittest.mock import patch

from pdf_validation import validate_pdf


class FakeReader:
    is_encrypted = False

    def __init__(self, path, strict=False, *, warning=None):
        self.path = path
        self.strict = strict
        self.pages = [object()]
        if warning:
            logging.getLogger("pypdf").warning(warning)


class PdfValidationSeverityTests(unittest.TestCase):
    def _validate_with_reader(self, warning=None):
        with patch("pypdf.PdfReader", side_effect=lambda path, strict=False: FakeReader(
            path, strict, warning=warning
        )):
            return validate_pdf("test.pdf")

    def test_recoverable_pdf_warning_is_not_invalid(self):
        status, detail = self._validate_with_reader(
            "Multiple definitions in dictionary at byte 0xf09ac for key /Info"
        )
        self.assertEqual(status, "VALIDATED")
        self.assertIn("Multiple definitions", detail)
        self.assertIn("/Info", detail)

    def test_missing_eof_marker_is_invalid_even_if_reader_recovers(self):
        status, detail = self._validate_with_reader("EOF marker not found")
        self.assertEqual(status, "INVALID")
        self.assertIn("EOF marker not found", detail)

    def test_clean_pdf_is_validated_without_detail(self):
        self.assertEqual(self._validate_with_reader(), ("VALIDATED", ""))


if __name__ == "__main__":
    unittest.main()
