import csv
import io
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace

from flask import Flask, jsonify, request, send_file, Response

from routes.photos import register_photo_routes


class PhotoQuarantineSafetyTests(unittest.TestCase):
    def test_quarantine_rejects_symlinked_quarantine_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            source = os.path.join(temp, "catalog")
            outside = os.path.join(temp, "outside")
            os.makedirs(source)
            os.makedirs(outside)
            photo = os.path.join(source, "photo.jpg")
            with open(photo, "wb") as stream:
                stream.write(b"original-photo")
            os.symlink(outside, os.path.join(source, "_cuarentena"))

            core = SimpleNamespace(
                connect_db=lambda *_: None,
                DB_PATH=os.path.join(temp, "unused.sqlite"),
                get_verified_backup=lambda *_: (None, None, "not_available"),
                calculate_crc32=lambda *_: "",
                is_read_only_mode=lambda: False,
                _configured_source_roots=lambda: [{"source_path": source}],
                is_path_in_media=lambda path: os.path.realpath(path).startswith(os.path.realpath(source) + os.sep),
                request=request,
                jsonify=jsonify,
                send_file=send_file,
                os=os,
                shutil=shutil,
                Response=Response,
                io=io,
                csv=csv,
            )
            app = Flask(__name__)
            register_photo_routes(app, core)

            response = app.test_client().post("/api/photo/quarantine", json={"path": photo})

            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.get_json()["result"], "invalid_path")
            self.assertTrue(os.path.isfile(photo))
            self.assertEqual(os.listdir(outside), [])
            with open(photo, "rb") as stream:
                self.assertEqual(stream.read(), b"original-photo")


if __name__ == "__main__":
    unittest.main()
