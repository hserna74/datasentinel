import os
import tempfile
import unittest
from unittest.mock import patch

from watchdog.events import FileClosedEvent, FileCreatedEvent, FileDeletedEvent, FileMovedEvent

from inotify_debug_watcher import (
    InotifyChangeHandler, _is_ignored_path, start_inotify_debug_watcher,
)


class InotifyDebugWatcherTests(unittest.TestCase):
    def setUp(self):
        self.handler = InotifyChangeHandler("Vídeos", "/media/Video/Test", debounce_seconds=0)

    @patch("inotify_debug_watcher.logger.debug")
    def test_close_write_logs_completed_file_change(self, debug):
        self.handler.on_closed(FileClosedEvent("/media/Video/Test/fichero.txt"))
        debug.assert_called_once()
        self.assertIn("WRITE_CLOSED", debug.call_args.args[0])

    @patch("inotify_debug_watcher.logger.debug")
    def test_file_created_event_waits_for_close_write(self, debug):
        self.handler.on_created(FileCreatedEvent("/media/Video/Test/nuevo.txt"))
        debug.assert_not_called()

    @patch("inotify_debug_watcher.logger.debug")
    def test_rename_logs_both_paths(self, debug):
        self.handler.on_moved(FileMovedEvent(
            "/media/Video/Test/temp.tmp", "/media/Video/Test/final.txt"
        ))
        debug.assert_called_once()
        self.assertIn("FILE_MOVED", debug.call_args.args[0])

    @patch("inotify_debug_watcher.logger.debug")
    def test_temporary_upload_renamed_to_final_name_is_reported(self, debug):
        self.handler.on_moved(FileMovedEvent(
            "/media/Video/Test/upload.part", "/media/Video/Test/final.txt"
        ))
        debug.assert_called_once()
        self.assertIn("FILE_MOVED", debug.call_args.args[0])

    @patch("inotify_debug_watcher.logger.debug")
    def test_delete_logs_file(self, debug):
        self.handler.on_deleted(FileDeletedEvent("/media/Video/Test/old.txt"))
        debug.assert_called_once()
        self.assertIn("FILE_DELETED", debug.call_args.args[0])

    def test_known_temporary_and_synology_metadata_paths_are_ignored(self):
        self.assertTrue(_is_ignored_path("/media/Video/Test/upload.part"))
        self.assertTrue(_is_ignored_path("/media/Video/Test/~$document.docx"))
        self.assertTrue(_is_ignored_path("/media/Video/Test/@eaDir/thumb.jpg"))
        self.assertFalse(_is_ignored_path("/media/Video/Test/fichero.txt"))

    @patch("inotify_debug_watcher.platform.system", return_value="Linux")
    @patch("inotify_debug_watcher.Observer")
    def test_observes_only_configured_test_folder_non_recursively(self, observer_cls, _platform):
        with tempfile.TemporaryDirectory() as catalog_root:
            test_dir = os.path.join(catalog_root, "Test")
            os.mkdir(test_dir)
            with patch.dict(os.environ, {"DATASENTINEL_INOTIFY_DEBUG_PATH": test_dir}):
                observer = observer_cls.return_value
                watcher = start_inotify_debug_watcher([
                    {"id": 7, "name": "Grabaciones", "source_path": catalog_root}
                ])
            observer.schedule.assert_called_once()
            args, kwargs = observer.schedule.call_args
            self.assertEqual(args[1], os.path.realpath(test_dir))
            self.assertIs(kwargs.get("recursive"), False)
            observer.start.assert_called_once()
            self.assertIsNotNone(watcher)

    @patch.dict(os.environ, {"DATASENTINEL_INOTIFY_DEBUG_PATH": "/tmp/outside"})
    @patch("inotify_debug_watcher.platform.system", return_value="Linux")
    @patch("inotify_debug_watcher.os.path.isdir", return_value=True)
    @patch("inotify_debug_watcher.Observer")
    def test_rejects_test_path_outside_catalog_source(self, observer_cls, _isdir, _platform):
        watcher = start_inotify_debug_watcher([
            {"id": 7, "name": "Grabaciones", "source_path": "/media/Video"}
        ])
        self.assertIsNone(watcher)
        observer_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
