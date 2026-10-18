import os
import tempfile
import unittest
from unittest.mock import patch

from database import connect_db
from filesystem_backup import add_filesystem_backup_relation, run_catalog_operation


class PdfIntegrityTests(unittest.TestCase):
    def _database(self, root):
        path = os.path.join(root, "test.db")
        with connect_db(path) as conn:
            conn.execute("""CREATE TABLE backup_manifest (
                filepath TEXT PRIMARY KEY, backup_path TEXT NOT NULL, crc32 TEXT NOT NULL,
                size INTEGER NOT NULL, verified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
        return path

    def test_integrity_checks_pdf_structure_after_crc(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "documents")
            os.mkdir(source)
            pdf = os.path.join(source, "report.pdf")
            with open(pdf, "wb") as stream:
                stream.write(b"%PDF-1.7 placeholder bytes")
            relation_id = add_filesystem_backup_relation(db, "Documents", source, "")

            with patch("filesystem_backup._semantic_validation",
                       return_value=("INVALID", "EOF marker missing")) as validator:
                result = run_catalog_operation(db, "integrity", [relation_id])

            validator.assert_called_once_with(pdf, db)
            self.assertEqual(result["processed"], 1)
            self.assertEqual(result["errors"], 1)
            self.assertEqual(result["issue_count"], 1)
            self.assertEqual(result["issues"][0]["issue"], "invalid_pdf")
            with connect_db(db) as conn:
                row = conn.execute(
                    "SELECT state, detail FROM operation_file_state "
                    "WHERE operation='integrity' AND filepath=?", (pdf,)
                ).fetchone()
            self.assertEqual(row, ("invalid", "EOF marker missing"))

    def test_encrypted_or_unavailable_pdf_is_reported_unvalidated_not_corrupt(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "documents")
            os.mkdir(source)
            pdf = os.path.join(source, "protected.pdf")
            with open(pdf, "wb") as stream:
                stream.write(b"%PDF-1.7 placeholder bytes")
            relation_id = add_filesystem_backup_relation(db, "Documents", source, "")

            with patch("filesystem_backup._semantic_validation",
                       return_value=("UNVALIDATED", "PDF cifrado")):
                result = run_catalog_operation(db, "integrity", [relation_id])

            self.assertEqual(result["errors"], 0)
            self.assertEqual(result["issues"][0]["issue"], "unvalidated_pdf")
            with connect_db(db) as conn:
                state = conn.execute(
                    "SELECT state FROM operation_file_state "
                    "WHERE operation='integrity' AND filepath=?", (pdf,)
                ).fetchone()[0]
            self.assertEqual(state, "unvalidated")

    def test_valid_pdf_is_marked_completed(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "documents")
            os.mkdir(source)
            pdf = os.path.join(source, "report.pdf")
            with open(pdf, "wb") as stream:
                stream.write(b"%PDF-1.7 placeholder bytes")
            relation_id = add_filesystem_backup_relation(db, "Documents", source, "")

            with patch("filesystem_backup._semantic_validation",
                       return_value=("VALIDATED", "")):
                result = run_catalog_operation(db, "integrity", [relation_id])

            self.assertEqual(result["errors"], 0)
            self.assertEqual(result["issue_count"], 0)
            with connect_db(db) as conn:
                state = conn.execute(
                    "SELECT state FROM operation_file_state "
                    "WHERE operation='integrity' AND filepath=?", (pdf,)
                ).fetchone()[0]
            self.assertEqual(state, "completed")

    def test_existing_incremental_cache_does_not_skip_new_pdf_validation(self):
        from operation_manifest import mark_file_state
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "documents")
            os.mkdir(source)
            pdf = os.path.join(source, "cached.pdf")
            with open(pdf, "wb") as stream:
                stream.write(b"%PDF-1.7 placeholder bytes")
            relation_id = add_filesystem_backup_relation(db, "Documents", source, "")
            mark_file_state(
                db, "integrity", relation_id, pdf, "",
                state="completed", source_crc="OLDCRC", verified=True,
            )

            with patch("filesystem_backup._semantic_validation",
                       return_value=("INVALID", "bad PDF")) as validator:
                result = run_catalog_operation(db, "integrity", [relation_id])

            validator.assert_called_once_with(pdf, db)
            self.assertEqual(result["issues"][0]["issue"], "invalid_pdf")


if __name__ == "__main__":
    unittest.main()
