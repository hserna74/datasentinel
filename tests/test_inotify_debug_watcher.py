import unittest
from unittest.mock import patch

from watchdog.events import FileClosedEvent, FileCreatedEvent, FileDeletedEvent, FileMovedEvent

from inotify_debug_watcher import InotifyChangeHandler, _is_ignored_path


class InotifyDebugWatcherTests(unittest.TestCase):
    def setUp(self):
        self.handler = InotifyChangeHandler("Fotos", "/media/Photos", debounce_seconds=0)

    @patch("inotify_debug_watcher.logger.debug")
    def test_close_write_logs_completed_file_change(self, debug):
        self.handler.on_closed(FileClosedEvent("/media/Photos/foto.jpg"))
        debug.assert_called_once()
        self.assertIn("WRITE_CLOSED", debug.call_args.args[0])
        self.assertIn("/media/Photos/foto.jpg", debug.call_args.args)

    @patch("inotify_debug_watcher.logger.debug")
    def test_file_created_event_waits_for_close_write(self, debug):
        self.handler.on_created(FileCreatedEvent("/media/Photos/new.jpg"))
        debug.assert_not_called()

    @patch("inotify_debug_watcher.logger.debug")
    def test_rename_logs_both_paths(self, debug):
        self.handler.on_moved(FileMovedEvent(
            "/media/Photos/temp.tmp", "/media/Photos/final.jpg"
        ))
        debug.assert_called_once()
        self.assertIn("FILE_MOVED", debug.call_args.args[0])
        self.assertIn("/media/Photos/temp.tmp", debug.call_args.args)
        self.assertIn("/media/Photos/final.jpg", debug.call_args.args)

    @patch("inotify_debug_watcher.logger.debug")
    def test_temporary_upload_renamed_to_final_name_is_reported(self, debug):
        self.handler.on_moved(FileMovedEvent(
            "/media/Photos/upload.part", "/media/Photos/final.jpg"
        ))
        debug.assert_called_once()
        self.assertIn("FILE_MOVED", debug.call_args.args[0])
        self.assertIn("/media/Photos/final.jpg", debug.call_args.args)

    @patch("inotify_debug_watcher.logger.debug")
    def test_delete_logs_file(self, debug):
        self.handler.on_deleted(FileDeletedEvent("/media/Photos/old.jpg"))
        debug.assert_called_once()
        self.assertIn("FILE_DELETED", debug.call_args.args[0])

    def test_known_temporary_and_synology_metadata_paths_are_ignored(self):
        self.assertTrue(_is_ignored_path("/media/Photos/upload.part"))
        self.assertTrue(_is_ignored_path("/media/Photos/~$document.docx"))
        self.assertTrue(_is_ignored_path("/media/Photos/@eaDir/thumb.jpg"))
        self.assertFalse(_is_ignored_path("/media/Photos/foto.jpg"))


if __name__ == "__main__":
    unittest.main()
