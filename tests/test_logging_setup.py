import logging
import tempfile
import unittest
from unittest.mock import patch

import logging_setup


class LoggingSetupTests(unittest.TestCase):
    def test_configure_logging_is_idempotent(self):
        root = logging.getLogger()
        previous_handlers = list(root.handlers)
        previous_level = root.level
        previous_flag = getattr(root, "_datasentinel_configured", None)
        previous_dir = logging_setup.LOG_DIR
        previous_path = logging_setup.LOG_PATH
        added_handlers = []

        try:
            for handler in list(root.handlers):
                root.removeHandler(handler)
            if hasattr(root, "_datasentinel_configured"):
                delattr(root, "_datasentinel_configured")

            with tempfile.TemporaryDirectory() as temp_dir:
                logging_setup.LOG_DIR = temp_dir
                logging_setup.LOG_PATH = temp_dir + "/datasentinel.log"
                logging_setup.configure_logging()
                added_handlers = list(root.handlers)
                self.assertTrue(getattr(root, "_datasentinel_configured", False))
                self.assertEqual(len(added_handlers), 2)

                logging_setup.configure_logging()
                self.assertEqual(root.handlers, added_handlers)
                self.assertEqual(len(root.handlers), 2)
        finally:
            for handler in list(root.handlers):
                root.removeHandler(handler)
                if handler not in previous_handlers:
                    handler.close()
            for handler in previous_handlers:
                root.addHandler(handler)
            root.setLevel(previous_level)
            logging_setup.LOG_DIR = previous_dir
            logging_setup.LOG_PATH = previous_path
            if previous_flag is None:
                if hasattr(root, "_datasentinel_configured"):
                    delattr(root, "_datasentinel_configured")
            else:
                root._datasentinel_configured = previous_flag


if __name__ == "__main__":
    unittest.main()
