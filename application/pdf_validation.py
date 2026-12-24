"""Independent structural validation for PDF files."""
import logging


class _PypdfLogCapture(logging.Handler):
    """Capture pypdf diagnostics so recoverable warnings can be reported."""

    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def validate_pdf(path):
    """Return (status, detail) for a PDF structural check.

    Recoverable pypdf warnings are returned as detail when parsing succeeds.
    A missing EOF marker is invalid even if pypdf can partially recover.
    Encrypted PDFs and missing optional dependencies are not classified as
    corrupt.
    """
    try:
        from pypdf import PdfReader
    except ImportError:
        return "UNVALIDATED", "No hay validador PDF instalado; se ha comprobado el CRC."

    pypdf_logger = logging.getLogger("pypdf")
    capture = _PypdfLogCapture()
    pypdf_logger.addHandler(capture)
    try:
        reader = PdfReader(path, strict=False)
        if reader.is_encrypted:
            return "UNVALIDATED", "PDF cifrado: solo se ha comprobado el CRC."
        _ = len(reader.pages)
    except Exception as exc:
        return "INVALID", str(exc)
    finally:
        pypdf_logger.removeHandler(capture)

    diagnostics = capture.messages
    eof_errors = [m for m in diagnostics if "eof marker not found" in m.lower()]
    if eof_errors:
        return "INVALID", "; ".join(eof_errors)
    if diagnostics:
        return "VALIDATED", "Advertencias recuperables de pypdf: " + "; ".join(diagnostics)
    return "VALIDATED", ""
