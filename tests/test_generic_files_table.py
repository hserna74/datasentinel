import pathlib
import re
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


class GenericFilesTableTests(unittest.TestCase):
    def test_application_schema_creates_generic_files_inventory(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertRegex(
            source,
            r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+files\b",
        )
        self.assertNotRegex(
            source,
            r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+photos\b",
        )

    def test_python_code_does_not_query_legacy_photos_table(self):
        legacy_table_sql = re.compile(
            r"\b(?:FROM|INTO|UPDATE|JOIN)\s+photos\b|"
            r"\bCREATE\s+TABLE(?:\s+IF\s+NOT\s+EXISTS)?\s+photos\b",
            re.IGNORECASE,
        )
        offenders = []
        for path in ROOT.rglob("*.py"):
            if any(part in {".git", "__pycache__"} for part in path.parts):
                continue
            for line_number, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), start=1
            ):
                if legacy_table_sql.search(line):
                    offenders.append(f"{path.relative_to(ROOT)}:{line_number}: {line.strip()}")
        self.assertEqual(offenders, [], "\n".join(offenders))


if __name__ == "__main__":
    unittest.main()
