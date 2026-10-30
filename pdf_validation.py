"""Independent structural validation for PDF files."""
def validate_pdf(path):
    """Return (status, detail) for a PDF structural check.

    Status is VALIDATED, INVALID, or UNVALIDATED. Encrypted PDFs and missing
    optional validation dependencies are not classified as corrupt.
    """
    try:
        from pypdf import PdfReader
        reader = PdfReader(path, strict=True)
        if reader.is_encrypted:
            return "UNVALIDATED", "PDF cifrado: solo se ha comprobado el CRC."
        _ = len(reader.pages)
        return "VALIDATED", ""
    except ImportError:
        return "UNVALIDATED", "No hay validador PDF instalado; se ha comprobado el CRC."
    except Exception as exc:
        return "INVALID", str(exc)
