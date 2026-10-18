# PDF integrity validation

DataSentinel checks PDF files with the existing CRC32 pass and an additional structural read using `pypdf` during catalog integrity scans.

- A structurally readable PDF is marked as validated.
- A PDF that fails structural parsing is recorded as an `invalid_pdf` issue and is not cached as a successful validation.
- Encrypted PDFs, or cases where a semantic validator is unavailable, are reported as `unvalidated_pdf`; they are not falsely classified as corrupt. CRC32 is still calculated.
- This is a structural check, not a visual rendering of every page and not a guarantee that every embedded stream or image is semantically correct.
- The same PDF validator is used by the catalog backup flow to prevent treating an unreadable source PDF as validated.

The `pypdf` dependency is installed from `requirements.txt`, including in the Docker image build.
