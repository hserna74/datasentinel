import os
import tempfile
import unittest

from routes.observability import _read_log_tail


class ReadLogTailTests(unittest.TestCase):
    def _read(self, content, limit, **kwargs):
        with tempfile.NamedTemporaryFile(delete=False) as handle:
            path = handle.name
            handle.write(content)
        try:
            return _read_log_tail(path, limit, **kwargs)
        finally:
            os.unlink(path)

    def test_returns_only_requested_last_lines(self):
        content = b"".join(f"line-{index}\n".encode() for index in range(100))
        self.assertEqual(self._read(content, 3), ["line-97\n", "line-98\n", "line-99\n"])

    def test_handles_file_without_trailing_newline(self):
        self.assertEqual(self._read(b"one\ntwo\nthree", 2), ["two\n", "three"])

    def test_handles_utf8_split_between_chunks(self):
        content = "uno\nniño\nfin\n".encode("utf-8")
        self.assertEqual(self._read(content, 2, chunk_size=2), ["niño\n", "fin\n"])

    def test_empty_file(self):
        self.assertEqual(self._read(b"", 5), [])

    def test_applies_byte_cap_to_extremely_long_line(self):
        result = self._read(b"x" * 10000, 5, chunk_size=128, max_bytes=256)
        self.assertLessEqual(sum(len(line.encode("utf-8")) for line in result), 256)


if __name__ == "__main__":
    unittest.main()
