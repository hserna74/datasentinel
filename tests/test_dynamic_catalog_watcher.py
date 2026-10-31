import os
import tempfile
import unittest
from unittest.mock import patch

from dynamic_catalog_watcher import DynamicCatalogWatcher, _ignored, _directory_count
from filesystem_backup import (
    add_filesystem_backup_relation,
    list_filesystem_backup_relations,
    update_filesystem_backup_relation,
)


class FakeObserver:
    def __init__(self):
        self.scheduled = []
        self.started = False
        self.stopped = False
    def schedule(self, handler, path, recursive=False):
        record = {"handler": handler, "path": path, "recursive": recursive}
        self.scheduled.append(record)
        return record
    def unschedule(self, watch):
        if watch in self.scheduled:
            self.scheduled.remove(watch)
    def start(self):
        self.started = True
    def stop(self):
        self.stopped = True
    def join(self, timeout=None):
        return None


class DynamicCatalogWatcherTests(unittest.TestCase):
    def test_ignored_paths_and_extensions(self):
        self.assertTrue(_ignored("/source/@eaDir/thumb.jpg", set(), set()))
        self.assertTrue(_ignored("/source/upload.part", set(), set()))
        self.assertTrue(_ignored("/source/desktop.ini", set(), {".ini"}))
        self.assertFalse(_ignored("/source/photo.jpg", set(), set()))

    def test_one_recursive_schedule_per_catalog(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "one", "two"))
            relation = {"id": 1, "name": "Fotos", "source_path": root,
                        "enabled": True, "dynamic_monitoring": True}
            with patch("dynamic_catalog_watcher.Observer", FakeObserver), \
                 patch("dynamic_catalog_watcher._read_kernel_limit",
                       side_effect=lambda name: 65536 if name == "max_user_watches" else 128):
                watcher = DynamicCatalogWatcher(
                    [relation], lambda *_: None, lambda: set(), lambda: set(),
                    reserve_watches=0,
                )
            try:
                self.assertEqual(_directory_count(root), 3)
                self.assertEqual(len(watcher.observer.scheduled), 1)
                self.assertTrue(watcher.observer.scheduled[0]["recursive"])
                self.assertEqual(watcher.status()["directories_required"], 3)
                self.assertTrue(watcher.observer.started)
            finally:
                watcher.stop()

    def test_legacy_debug_environment_does_not_add_an_inotify_instance(self):
        with tempfile.TemporaryDirectory() as root, \
             patch.dict(os.environ, {"DATASENTINEL_INOTIFY_DEBUG": "1"}), \
             patch("dynamic_catalog_watcher.Observer", FakeObserver), \
             patch("dynamic_catalog_watcher._read_kernel_limit",
                   side_effect=lambda name: 65536 if name == "max_user_watches" else 128):
            relation = {"id": 12, "name": "Fotos", "source_path": root,
                        "enabled": True, "dynamic_monitoring": True}
            watcher = DynamicCatalogWatcher(
                [relation], lambda *_: None, lambda: set(), lambda: set(),
                reserve_watches=0,
            )
            try:
                self.assertEqual(watcher.status()["inotify_instances_required"], 2)
            finally:
                watcher.stop()

    def test_shared_source_uses_one_watch_group_and_dispatches_to_each_catalog(self):
        with tempfile.TemporaryDirectory() as root:
            os.mkdir(os.path.join(root, "subdir"))
            relations = [
                {"id": 10, "name": "Fotos", "source_path": root,
                 "enabled": True, "dynamic_monitoring": True},
                {"id": 11, "name": "Fotos-secundario", "source_path": root,
                 "enabled": True, "dynamic_monitoring": True},
            ]
            with patch("dynamic_catalog_watcher.Observer", FakeObserver), \\
                 patch("dynamic_catalog_watcher._read_kernel_limit",
                       side_effect=lambda name: 65536 if name == "max_user_watches" else 128):
                watcher = DynamicCatalogWatcher(
                    relations, lambda *_: None, lambda: set(), lambda: set(),
                    reserve_watches=0,
                )
            try:
                self.assertEqual(len(watcher.observer.scheduled), 1)
                scheduled_handler = watcher.observer.scheduled[0]["handler"]
                self.assertEqual({item["id"] for item in scheduled_handler.relations}, {10, 11})
            finally:
                watcher.stop()
    def test_manager_can_enable_first_catalog_without_restarting_application(self):
        with tempfile.TemporaryDirectory() as root:
            relation = {"id": 3, "name": "Catálogo nuevo", "source_path": root,
                        "enabled": True, "dynamic_monitoring": True}
            with patch("dynamic_catalog_watcher.Observer", FakeObserver), \\
                 patch("dynamic_catalog_watcher._read_kernel_limit",
                       side_effect=lambda name: 65536 if name == "max_user_watches" else 128):
                watcher = DynamicCatalogWatcher([], lambda *_: None, lambda: set(),
                                                lambda: set(), reserve_watches=0)
                self.assertFalse(watcher.observer.started)
                self.assertTrue(watcher.refresh([relation]))
            try:
                self.assertTrue(watcher.observer.started)
                self.assertEqual(len(watcher.observer.scheduled), 1)
            finally:
                watcher.stop()
    def test_insufficient_kernel_watch_limit_does_not_start_partial_monitoring(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "one", "two"))
            relation = {"id": 2, "name": "Vídeos", "source_path": root,
                        "enabled": True, "dynamic_monitoring": True}
            with patch("dynamic_catalog_watcher.Observer", FakeObserver), \
                 patch("dynamic_catalog_watcher._read_kernel_limit",
                       side_effect=lambda name: 2 if name == "max_user_watches" else 128):
                watcher = DynamicCatalogWatcher(
                    [relation], lambda *_: None, lambda: set(), lambda: set(),
                    reserve_watches=0,
                )
            try:
                self.assertFalse(watcher.status()["ready"])
                self.assertEqual(watcher.observer.scheduled, [])
                self.assertFalse(watcher.observer.started)
            finally:
                watcher.stop()

    def test_monitoring_flag_is_persisted_and_can_be_updated(self):
        with tempfile.TemporaryDirectory() as temp:
            db = os.path.join(temp, "catalog.db")
            source = os.path.join(temp, "source")
            os.mkdir(source)
            relation_id = add_filesystem_backup_relation(
                db, "Fotos", source, "", dynamic_monitoring=True
            )
            second_id = add_filesystem_backup_relation(
                db, "Fotos - destino alternativo", source,
                os.path.join(temp, "backup-alternativo"), dynamic_monitoring=False
            )
            relations = list_filesystem_backup_relations(db)
            self.assertEqual({item["id"] for item in relations}, {relation_id, second_id})
            self.assertTrue(all(item["dynamic_monitoring"] for item in relations))
            from database import connect_db
            with connect_db(db) as conn:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(filesystem_backup_relations)")}
                self.assertNotIn("dynamic_monitoring", columns)
                setting = conn.execute("SELECT dynamic_monitoring FROM filesystem_catalog_settings WHERE source_path=?",
                                       (source,)).fetchone()
            self.assertEqual(setting[0], 1)
            self.assertTrue(update_filesystem_backup_relation(
                db, relation_id, name="Fotos", source_path=source,
                destination_path="", dynamic_monitoring=False,
            ))
            self.assertTrue(all(not item["dynamic_monitoring"]
                                for item in list_filesystem_backup_relations(db)))


if __name__ == "__main__":
    unittest.main()
