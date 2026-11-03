import logging
import sys
import types

import pytest

from pdf_validation import validate_pdf


class FakeReader:
    is_encrypted = False

    def __init__(self, path, strict=False):
        self.path = path
        self.pages = [object()]


@pytest.fixture
def fake_pypdf(monkeypatch):
    module = types.ModuleType("pypdf")
    module.PdfReader = FakeReader
    monkeypatch.setitem(sys.modules, "pypdf", module)


def test_recoverable_pdf_warning_is_not_invalid(fake_pypdf, caplog):
    with caplog.at_level(logging.WARNING, logger="pypdf"):
        logging.getLogger("pypdf").warning(
            "Multiple definitions in dictionary at byte 0xf09ac for key /Info"
        )
        # Clear this setup record; the validator must capture its own diagnostics.
        caplog.clear()
        status, detail = validate_pdf("warning.pdf")

    assert status == "VALIDATED"
    assert "Multiple definitions" in detail
    assert "/Info" in detail


def test_missing_eof_marker_is_invalid_even_if_reader_recovers(fake_pypdf):
    logger = logging.getLogger("pypdf")
    class WarningReader(logging.Handler):
        def emit(self, record):
            pass

    # Have the fake reader emit the same diagnostic pypdf emits during parsing.
    class EofReader(FakeReader):
        def __init__(self, path, strict=False):
            logger.warning("EOF marker not found")
            super().__init__(path, strict=strict)

    sys.modules["pypdf"].PdfReader = EofReader
    status, detail = validate_pdf("truncated.pdf")

    assert status == "INVALID"
    assert "EOF marker not found" in detail


def test_clean_pdf_is_validated_without_detail(fake_pypdf):
    status, detail = validate_pdf("valid.pdf")

    assert status == "VALIDATED"
    assert detail == ""
