import os
import tempfile
import unittest
from types import SimpleNamespace

from flask import Flask, jsonify, render_template, request

from database import connect_db
from routes.configuration import register_configuration_routes


class FilesystemBackupBooleanValidationTests(unittest.TestCase):
    def _app(self, db_path):
        core = SimpleNamespace(
            connect_db=connect_db,
            DB_PATH=db_path,
            request=request,
            jsonify=jsonify,
            is_read_only_mode=lambda: False,
            get_config=lambda key: "",
            render_template=render_template,
            task_manager=object(),
            send_email_notification=lambda *args, **kwargs: False,
            get_ui_language=lambda: "es",
        )
        app = Flask(__name__)
        register_configuration_routes(app, core)
        return app

    def test_create_relation_rejects_string_boolean_values(self):
        with tempfile.TemporaryDirectory() as temp:
            source = os.path.join(temp, "source")
            os.makedirs(source)
            app = self._app(os.path.join(temp, "test.sqlite"))
            client = app.test_client()

            for field in ("enabled", "source_read_only"):
                with self.subTest(field=field):
                    response = client.post("/api/filesystem-backups", json={
                        "name": "Catalog",
                        "source_path": source,
                        "destination_path": "",
                        field: "false",
                    })
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("debe ser booleano", response.get_json()["message"])

    def test_create_relation_rejects_non_object_json(self):
        with tempfile.TemporaryDirectory() as temp:
            app = self._app(os.path.join(temp, "test.sqlite"))
            response = app.test_client().post(
                "/api/filesystem-backups",
                json=["not", "an", "object"],
            )
            self.assertEqual(response.status_code, 400)
            self.assertEqual(
                response.get_json()["message"],
                "El cuerpo de la solicitud debe ser un objeto JSON.",
            )


if __name__ == "__main__":
    unittest.main()
