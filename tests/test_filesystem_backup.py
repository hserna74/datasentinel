import os
import tempfile
import unittest
from unittest.mock import patch

from backup import calculate_crc32
from database import connect_db
from operation_manifest import cache_is_valid, mark_file_state
from filesystem_backup import (
    add_filesystem_backup_relation,
    delete_filesystem_backup_relation,
    list_filesystem_backup_relations,
    list_file_type_extensions,
    save_file_type_extensions,
    classify_file_type,
    run_configured_filesystem_backups,
    audit_backup_integrity,
    run_catalog_operation,
)


class FilesystemBackupTests(unittest.TestCase):
    def _database(self, root):
        path = os.path.join(root, "test.db")
        with connect_db(path) as conn:
            conn.execute("""CREATE TABLE backup_manifest (
                filepath TEXT PRIMARY KEY, backup_path TEXT NOT NULL, crc32 TEXT NOT NULL,
                size INTEGER NOT NULL, verified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
        return path

    def test_relation_crud_persists_source_destination_and_flags(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "source")
            destination = os.path.join(temp, "destination")
            os.mkdir(source)
            os.mkdir(destination)
            relation_id = add_filesystem_backup_relation(
                db, "Audio", source, destination, source_read_only=True, enabled=False
            )
            relation = list_filesystem_backup_relations(db)[0]
            self.assertEqual(relation["id"], relation_id)
            self.assertEqual(relation["name"], "Audio")
            self.assertEqual(relation["source_path"], source)
            self.assertEqual(relation["destination_path"], destination)
            self.assertTrue(relation["source_read_only"])
            self.assertFalse(relation["enabled"])
            self.assertTrue(delete_filesystem_backup_relation(db, relation_id))
            self.assertEqual(list_filesystem_backup_relations(db), [])

    def test_source_only_catalog_is_valid_and_never_selected_for_backup(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "analysis-only")
            os.mkdir(source)
            relation_id = add_filesystem_backup_relation(db, "Solo análisis", source, "")
            relation = next(item for item in list_filesystem_backup_relations(db)
                            if item["id"] == relation_id)
            self.assertEqual(relation["name"], "Solo análisis")
            self.assertEqual(relation["source_path"], source)
            self.assertIsNone(relation["destination_path"])
            result = run_configured_filesystem_backups(db)
            self.assertEqual(result["copied"], 0)
            self.assertEqual(result["errors"], 0)

    def test_catalog_operation_filters_selected_catalogs_and_finds_duplicates(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source_a = os.path.join(temp, "source-a")
            source_b = os.path.join(temp, "source-b")
            os.makedirs(source_a)
            os.makedirs(source_b)
            with open(os.path.join(source_a, "one.bin"), "wb") as handle:
                handle.write(b"same-content")
            with open(os.path.join(source_b, "two.bin"), "wb") as handle:
                handle.write(b"same-content")
            first = add_filesystem_backup_relation(db, "Catálogo A", source_a, "")
            second = add_filesystem_backup_relation(db, "Catálogo B", source_b, "")
            result = run_catalog_operation(db, "duplicates", [first, second])
            self.assertEqual(result["processed"], 2)
            self.assertEqual(result["issue_count"], 0)
            self.assertEqual(len(result["groups"]), 1)
            self.assertEqual({item["catalog"] for item in result["groups"][0]["files"]},
                             {"Catálogo A", "Catálogo B"})
            with connect_db(db) as conn:
                cached = conn.execute(
                    "SELECT COUNT(*) FROM operation_file_state "
                    "WHERE operation='duplicates' AND state='completed' AND source_crc IS NOT NULL"
                ).fetchone()[0]
            self.assertEqual(cached, 2)

            # The second duplicate scan should read cached CRCs, not file contents.
            with patch("filesystem_backup.calculate_crc32",
                       side_effect=AssertionError("No debería recalcular los CRC almacenados")):
                second_result = run_catalog_operation(db, "duplicates", [first, second])
            self.assertEqual(second_result["processed"], 2)
            self.assertEqual(len(second_result["groups"]), 1)

            with connect_db(db) as conn:
                indexes = {row[1] for row in conn.execute(
                    "PRAGMA index_list(operation_file_state)"
                )}
            self.assertIn("idx_operation_file_state_crc_groups", indexes)

            # Removed paths must not survive in SQL grouping just because their
            # previous CRC is still present in the operation manifest.
            os.remove(os.path.join(source_b, "two.bin"))
            third_result = run_catalog_operation(db, "duplicates", [first, second])
            self.assertEqual(third_result["processed"], 1)
            self.assertEqual(third_result["groups"], [])

    def test_duplicates_reuse_crc_cached_by_integrity(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "source")
            os.mkdir(source)
            source_file = os.path.join(source, "one.bin")
            with open(source_file, "wb") as handle:
                handle.write(b"contents")
            relation_id = add_filesystem_backup_relation(db, "Catalog", source, "")
            run_catalog_operation(db, "integrity", [relation_id])

            with patch("filesystem_backup.calculate_crc32",
                       side_effect=AssertionError("Debe reutilizar el CRC de integridad")):
                result = run_catalog_operation(db, "duplicates", [relation_id])

            self.assertEqual(result["processed"], 1)
            self.assertEqual(result["errors"], 0)
            with connect_db(db) as conn:
                cached = conn.execute(
                    "SELECT source_crc FROM operation_file_state "
                    "WHERE operation='duplicates' AND relation_id=? AND filepath=?",
                    (relation_id, source_file),
                ).fetchone()
            self.assertIsNotNone(cached)
            self.assertTrue(cached[0])

    def test_catalog_backup_operation_rejects_missing_destination(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "analysis-only")
            os.mkdir(source)
            relation_id = add_filesystem_backup_relation(db, "Solo análisis", source, "")
            with self.assertRaisesRegex(ValueError, "requieren destino"):
                run_catalog_operation(db, "backup", [relation_id])

    def test_generic_audio_is_copied_and_crc_recorded_without_semantic_validator(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "music")
            destination = os.path.join(temp, "backup")
            os.mkdir(source)
            os.mkdir(destination)
            source_file = os.path.join(source, "recording.flac")
            with open(source_file, "wb") as stream:
                stream.write(b"audio bytes without a dedicated validator")
            add_filesystem_backup_relation(db, "Music", source, destination)
            progress = []
            result = run_configured_filesystem_backups(db, progress.append)
            target = os.path.join(destination, "recording.flac")
            self.assertTrue(os.path.isfile(target))
            self.assertEqual(calculate_crc32(source_file), calculate_crc32(target))
            self.assertEqual(result["copied"], 1)
            self.assertEqual(result["errors"], 0)
            self.assertEqual(result["unvalidated"], 1)
            with connect_db(db) as conn:
                manifest = conn.execute(
                    "SELECT backup_path, crc32 FROM backup_manifest WHERE filepath = ?", (source_file,)
                ).fetchone()
            self.assertEqual(manifest, (target, calculate_crc32(source_file)))
            self.assertFalse(progress[-1]["is_running"])

            # A second run should reuse the per-file result without recalculating
            # CRCs when source and destination metadata remain unchanged.
            with patch("filesystem_backup.calculate_crc32",
                       side_effect=AssertionError("CRC should be cached")):
                second_result = run_configured_filesystem_backups(db)
            self.assertEqual(second_result["reused_previous_result"], 1)
            self.assertEqual(second_result["copied"], 0)
            from events import query_events
            messages = [event["message"] for event in query_events(db, limit=20)["events"]]
            self.assertFalse(any("Fichero copiado al backup" in message for message in messages))

    def test_configured_excluded_folders_are_not_backed_up_or_validated(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            with connect_db(db) as conn:
                conn.execute("CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT)")
                conn.execute(
                    "INSERT INTO config (key, value) VALUES ('exclude_folders', '#recycle,@eaDir')"
                )
            source = os.path.join(temp, "photos")
            destination = os.path.join(temp, "backup")
            excluded = os.path.join(source, "#recycle")
            os.makedirs(excluded)
            os.mkdir(destination)
            with open(os.path.join(excluded, "broken.jpg"), "wb") as stream:
                stream.write(b"not an image")
            add_filesystem_backup_relation(db, "Fotos", source, destination)
            with patch("filesystem_backup._semantic_validation") as validator:
                result = run_configured_filesystem_backups(db)
            validator.assert_not_called()
            self.assertEqual(result["processed"], 0)
            self.assertEqual(result["copied"], 0)
            self.assertFalse(os.path.exists(os.path.join(destination, "#recycle", "broken.jpg")))

    def test_nested_destination_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "source")
            os.mkdir(source)
            with self.assertRaises(ValueError):
                add_filesystem_backup_relation(
                    db, "Unsafe", source, os.path.join(source, "backup")
                )

    def test_valid_crc_conflict_is_listed_and_not_overwritten_automatically(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "photos")
            destination = os.path.join(temp, "backup")
            os.mkdir(source)
            os.mkdir(destination)
            source_file = os.path.join(source, "same.jpg")
            target = os.path.join(destination, "same.jpg")
            with open(source_file, "wb") as stream:
                stream.write(b"new source bytes")
            with open(target, "wb") as stream:
                stream.write(b"older destination bytes")
            add_filesystem_backup_relation(db, "Photos", source, destination)
            from filesystem_backup import resolve_backup_conflict
            with patch("filesystem_backup._semantic_validation", return_value=("VALIDATED", "")):
                result = run_configured_filesystem_backups(db)
                self.assertEqual(len(result["conflicts"]), 1)
                self.assertEqual(result["conflicts"][0]["relative_path"], "same.jpg")
                with open(target, "rb") as stream:
                    self.assertEqual(stream.read(), b"older destination bytes")
                kept = resolve_backup_conflict(db, result["conflicts"][0]["relation_id"], "same.jpg", False)
                self.assertEqual(kept["decision"], "kept")
                with open(target, "rb") as stream:
                    self.assertEqual(stream.read(), b"older destination bytes")
                replaced = resolve_backup_conflict(db, result["conflicts"][0]["relation_id"], "same.jpg", True)
                self.assertEqual(replaced["decision"], "overwritten")
                with open(target, "rb") as stream:
                    self.assertEqual(stream.read(), b"new source bytes")
                self.assertEqual(calculate_crc32(source_file), calculate_crc32(target))

    def test_backup_reports_each_copy_reason_and_crc_conflict_per_catalog(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "source")
            destination = os.path.join(temp, "destination")
            os.mkdir(source)
            os.mkdir(destination)

            contents = {
                "missing.bin": (b"new file", None),
                "same.bin": (b"same bytes", b"same bytes"),
                "bad.jpg": (b"valid source image", b"invalid destination image"),
                "conflict.jpg": (b"new valid image", b"old valid image"),
            }
            for name, (source_bytes, destination_bytes) in contents.items():
                with open(os.path.join(source, name), "wb") as stream:
                    stream.write(source_bytes)
                if destination_bytes is not None:
                    with open(os.path.join(destination, name), "wb") as stream:
                        stream.write(destination_bytes)

            relation_id = add_filesystem_backup_relation(db, "Fotos", source, destination)

            def validate(path, _db, _extensions):
                name = os.path.basename(path)
                if name == "bad.jpg" and os.path.dirname(path) == destination:
                    return "INVALID", "mock invalid destination"
                if name in {"bad.jpg", "conflict.jpg"}:
                    return "VALIDATED", ""
                return "UNVALIDATED", "no semantic validator"

            progress = []
            with patch("filesystem_backup._semantic_validation", side_effect=validate):
                result = run_configured_filesystem_backups(
                    db, progress_callback=lambda update: progress.append(update)
                )

            stats = result["relation_stats"][str(relation_id)]
            self.assertEqual(stats["copied_missing_destination"], 1)
            self.assertEqual(stats["copied_invalid_destination"], 1)
            self.assertEqual(stats["skipped_existing_destination"], 1)
            self.assertEqual(stats["crc_conflicts"], 1)
            self.assertEqual(len(result["conflicts"]), 1)
            self.assertTrue(progress[-1]["step"].endswith("conflictos pendientes"))
            from events import query_events
            summaries = [
                event for event in query_events(db, limit=30)["events"]
                if "archivos comprobados" in event["message"]
            ]
            self.assertTrue(summaries)
            self.assertEqual(summaries[0]["priority"], "WARNING")
            with open(os.path.join(destination, "bad.jpg"), "rb") as stream:
                self.assertEqual(stream.read(), b"valid source image")
            with open(os.path.join(destination, "conflict.jpg"), "rb") as stream:
                self.assertEqual(stream.read(), b"old valid image")

    def test_identical_file_is_skipped_and_video_validator_is_selected(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "recordings")
            destination = os.path.join(temp, "backup")
            os.mkdir(source)
            os.mkdir(destination)
            source_file = os.path.join(source, "clip.mp4")
            target = os.path.join(destination, "clip.mp4")
            for path in (source_file, target):
                with open(path, "wb") as stream:
                    stream.write(b"mock valid video")
            add_filesystem_backup_relation(db, "Recordings", source, destination)
            with patch("filesystem_backup._semantic_validation", return_value=("VALIDATED", "")) as validator:
                result = run_configured_filesystem_backups(db)
            validator.assert_called_once_with(source_file, db, unittest.mock.ANY)
            self.assertEqual(result["skipped"], 1)
            self.assertEqual(result["copied"], 0)
            self.assertEqual(result["errors"], 0)


    def test_configurable_extensions_classify_photos_videos_and_other_files(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            saved = save_file_type_extensions(db, {
                "Fotos": "jpg, jpeg, bmp, c2r",
                "Vídeos": "avi, mp4, mpeg",
                "Otros": "flac, pdf, txt",
            })
            self.assertIn(".c2r", saved["Fotos"])
            self.assertEqual(classify_file_type("image.c2r", db), "Fotos")
            self.assertEqual(classify_file_type("movie.avi", db), "Vídeos")
            self.assertEqual(classify_file_type("music.flac", db), "Otros")
            self.assertEqual(classify_file_type("unknown.xyz", db), "Otros")
            self.assertEqual(list_file_type_extensions(db)["Vídeos"], [".avi", ".mp4", ".mpeg"])

    def test_extension_cannot_belong_to_two_categories(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            with self.assertRaises(ValueError):
                save_file_type_extensions(db, {
                    "Fotos": "jpg, mp4",
                    "Vídeos": "mp4, avi",
                    "Otros": "flac",
                })

    def test_relation_summary_and_failure_events_include_relation_name(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "videos")
            destination = os.path.join(temp, "backup")
            os.mkdir(source)
            os.mkdir(destination)
            with open(os.path.join(source, "clip.avi"), "wb") as stream:
                stream.write(b"video")
            add_filesystem_backup_relation(db, "Biblioteca de vídeos", source, destination)
            with patch("filesystem_backup._semantic_validation", return_value=("INVALID", "corrupt")):
                result = run_configured_filesystem_backups(db)
            self.assertEqual(result["errors"], 1)
            from events import query_events
            events = query_events(db, limit=20)["events"]
            messages = [event["message"] for event in events]
            self.assertTrue(any("Biblioteca de vídeos" in message and "clip.avi" in message for message in messages))
            self.assertTrue(any("Biblioteca de vídeos" in message and "archivos comprobados" in message for message in messages))



    def test_integrity_emits_photo_hash_counts_and_final_summary(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "photos")
            os.mkdir(source)
            photo_a = os.path.join(source, "one.jpg")
            photo_b = os.path.join(source, "two.jpeg")
            for path in (photo_a, photo_b):
                with open(path, "wb") as stream:
                    stream.write(b"photo fixture")
            relation_id = add_filesystem_backup_relation(db, "Fotos personales", source, "")
            with patch("filesystem_backup.run_configured_filesystem_backups",
                       side_effect=AssertionError("La integridad no debe iniciar un backup")):
                with patch("visual_similarity.get_or_create_phash",
                           side_effect=["0123456789abcdef", "fedcba9876543210"]):
                    result = run_catalog_operation(db, "integrity", [relation_id])

            self.assertEqual(result["catalog_total"], 2)
            self.assertEqual(result["photo_files_total"], 2)
            self.assertEqual(result["photo_hashes_pending"], 2)
            self.assertEqual(result["photo_hashes_created"], 2)
            self.assertEqual(result["processed"], 2)

            from events import query_events
            events = query_events(db, limit=20, category="integrity")["events"]
            messages = [event["message"] for event in events]
            self.assertTrue(any("2 archivos en catálogo" in message and
                                "2 huellas perceptuales pendientes" in message
                                for message in messages))
            self.assertTrue(any("2 huellas generadas" in message and
                                "0 errores" in message for message in messages))

    def test_integrity_emits_zero_pending_hashes_when_photo_hashes_are_cached(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "photos")
            os.mkdir(source)
            photo = os.path.join(source, "one.jpg")
            with open(photo, "wb") as stream:
                stream.write(b"photo fixture")
            relation_id = add_filesystem_backup_relation(db, "Fotos personales", source, "")
            with patch("visual_similarity.get_cached_phash", return_value="0123456789abcdef"):
                result = run_catalog_operation(db, "integrity", [relation_id])

            self.assertEqual(result["photo_files_total"], 1)
            self.assertEqual(result["photo_hashes_pending"], 0)
            self.assertEqual(result["photo_hashes_created"], 0)
            self.assertEqual(result["pending_total"], 1)

            from events import query_events
            events = query_events(db, limit=20, category="integrity")["events"]
            self.assertTrue(any("1 fotos elegibles y 0 huellas perceptuales pendientes" in event["message"]
                                for event in events))


    def test_integrity_rebuilds_missing_photo_hash_even_when_crc_cache_is_current(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "photos")
            os.mkdir(source)
            photo = os.path.join(source, "one.jpg")
            with open(photo, "wb") as handle:
                handle.write(b"photo fixture")
            relation_id = add_filesystem_backup_relation(db, "Fotos personales", source, "")

            # Simulate an unexpired CRC/integrity result from a prior run, while
            # the newly introduced visual-hash tables are still empty.
            source_crc = calculate_crc32(photo)
            from operation_manifest import mark_file_state
            mark_file_state(
                db, "integrity", relation_id, photo, "",
                state="completed", source_crc=source_crc, verified=True,
            )

            with patch("filesystem_backup.calculate_crc32",
                       side_effect=AssertionError("El CRC vigente no debe recalcularse")) as crc:
                with patch("visual_similarity.calculate_phash",
                           return_value="0123456789abcdef") as calculate:
                    result = run_catalog_operation(db, "integrity", [relation_id])

            crc.assert_not_called()
            calculate.assert_called_once()
            self.assertEqual(result["photo_files_total"], 1)
            self.assertEqual(result["photo_hashes_pending"], 1)
            self.assertEqual(result["photo_hashes_created"], 1)
            self.assertEqual(result["processed"], 1)

            with connect_db(db) as conn:
                stored_hash = conn.execute(
                    "SELECT phash FROM visual_hashes WHERE filepath = ?",
                    (os.path.abspath(photo),),
                ).fetchone()
                band_count = conn.execute(
                    "SELECT COUNT(*) FROM visual_hash_bands WHERE filepath = ?",
                    (os.path.abspath(photo),),
                ).fetchone()[0]
            self.assertEqual(stored_hash[0], "0123456789abcdef")
            self.assertEqual(band_count, 8)


    def test_integrity_backfills_empty_visual_hash_tables_without_catalog_reconciliation(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "photos")
            os.mkdir(source)
            photo_a = os.path.join(source, "one.jpg")
            photo_b = os.path.join(source, "two.jpeg")
            for path in (photo_a, photo_b):
                with open(path, "wb") as handle:
                    handle.write(b"photo fixture")
            relation_id = add_filesystem_backup_relation(db, "Fotos personales", source, "")

            # An initial integrity scan must populate perceptual hashes and all
            # index bands, but it must not run the backup catalog reconciliation.
            with patch("filesystem_backup.reconcile_catalog_file_registry",
                       side_effect=AssertionError("La integridad no debe reconciliar el catálogo")) as reconcile:
                with patch("visual_similarity.calculate_phash", side_effect=[
                    "0123456789abcdef", "fedcba9876543210"
                ]) as calculate:
                    result = run_catalog_operation(db, "integrity", [relation_id])

            reconcile.assert_not_called()
            self.assertEqual(calculate.call_count, 2)
            self.assertEqual(result["photo_files_total"], 2)
            self.assertEqual(result["photo_hashes_pending"], 2)
            self.assertEqual(result["photo_hashes_created"], 2)

            with connect_db(db) as conn:
                hashes = conn.execute(
                    "SELECT filepath, algorithm, phash FROM visual_hashes ORDER BY filepath"
                ).fetchall()
                band_counts = dict(conn.execute(
                    "SELECT filepath, COUNT(*) FROM visual_hash_bands GROUP BY filepath"
                ).fetchall())

            self.assertEqual(len(hashes), 2)
            self.assertEqual({row[1] for row in hashes}, {"phash64-v1"})
            self.assertEqual({row[2] for row in hashes},
                             {"0123456789abcdef", "fedcba9876543210"})
            self.assertEqual(band_counts, {
                os.path.abspath(photo_a): 8,
                os.path.abspath(photo_b): 8,
            })


    def test_integrity_reports_progress_while_catalog_is_being_enumerated(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "source")
            os.mkdir(source)
            for index in range(500):
                with open(os.path.join(source, f"file-{index:04d}.bin"), "wb") as stream:
                    stream.write(b"x")
            relation_id = add_filesystem_backup_relation(db, "Catálogo grande", source, "")
            updates = []

            with patch("filesystem_backup.calculate_crc32", return_value="12345678"):
                result = run_catalog_operation(
                    db, "integrity", [relation_id], progress_callback=updates.append
                )

            self.assertEqual(result["catalog_total"], 500)
            self.assertTrue(updates)
            self.assertIn("iniciando recorrido", updates[0]["message"])
            self.assertTrue(any(
                "500 ficheros localizados" in update["message"] for update in updates
            ))
            self.assertTrue(any(
                "requieren comprobación: 500" in update["message"] for update in updates
            ))


    def test_backup_metrics_compare_cold_and_warm_cache_runs(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "source")
            destination = os.path.join(temp, "destination")
            os.mkdir(source)
            os.mkdir(destination)
            source_file = os.path.join(source, "one.bin")
            with open(source_file, "wb") as stream:
                stream.write(b"cold-to-warm-cache")
            add_filesystem_backup_relation(db, "Cache metrics", source, destination)

            cold = run_configured_filesystem_backups(db)
            self.assertEqual(cold["metrics"]["files_discovered"], 1)
            self.assertEqual(cold["metrics"]["files_processed"], 1)
            self.assertEqual(cold["metrics"]["cache_misses"], 1)
            self.assertEqual(cold["metrics"]["cache_hits"], 0)
            self.assertGreater(cold["metrics"]["crc_calculations"], 0)
            self.assertGreater(cold["metrics"]["bytes_hashed"], 0)
            self.assertGreater(cold["metrics"]["sqlite_read_statements"], 0)
            self.assertGreater(cold["metrics"]["sqlite_write_statements"], 0)

            with patch("filesystem_backup.calculate_crc32",
                       side_effect=AssertionError("La caché caliente no debe calcular CRC")):
                warm = run_configured_filesystem_backups(db)

            self.assertEqual(warm["metrics"]["cache_hits"], 1)
            self.assertEqual(warm["metrics"]["cache_misses"], 0)
            self.assertEqual(warm["metrics"]["crc_calculations"], 0)
            self.assertEqual(warm["metrics"]["bytes_hashed"], 0)
            self.assertLess(
                warm["metrics"]["sqlite_write_statements"],
                cold["metrics"]["sqlite_write_statements"],
            )
            self.assertGreaterEqual(warm["metrics"]["duration_seconds"], 0)

    def test_cache_invalidates_same_size_source_rewrite_with_restored_mtime(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "source.bin")
            destination = os.path.join(temp, "destination.bin")
            with open(source, "wb") as stream:
                stream.write(b"original")
            with open(destination, "wb") as stream:
                stream.write(b"original")
            relation_id = add_filesystem_backup_relation(db, "Cache identity", temp, "")
            # Use a standalone operation-manifest row so this test isolates the
            # cache signature rather than the backup conflict policy.
            mark_file_state(
                db, "backup", relation_id, source, destination,
                state="completed", source_crc="12345678", destination_crc="12345678",
                verified=True,
            )
            self.assertTrue(cache_is_valid(db, "backup", relation_id, source, destination,
                                           max_age_seconds=3600))
            original_stat = os.stat(source)
            replacement = source + ".replacement"
            with open(replacement, "wb") as stream:
                stream.write(b"modified")
            os.utime(replacement, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
            os.replace(replacement, source)
            self.assertEqual(os.path.getsize(source), original_stat.st_size)
            self.assertEqual(os.stat(source).st_mtime_ns, original_stat.st_mtime_ns)
            self.assertFalse(cache_is_valid(db, "backup", relation_id, source, destination,
                                            max_age_seconds=3600))

    def test_expired_cache_forces_crc_revalidation(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "source")
            destination = os.path.join(temp, "destination")
            os.mkdir(source)
            os.mkdir(destination)
            with open(os.path.join(source, "one.bin"), "wb") as stream:
                stream.write(b"same contents")
            add_filesystem_backup_relation(db, "Expired cache", source, destination)
            first = run_configured_filesystem_backups(db)
            self.assertEqual(first["metrics"]["cache_misses"], 1)
            with patch("filesystem_backup.backup_cache_ttl_seconds", return_value=0):
                second = run_configured_filesystem_backups(db)
            self.assertEqual(second["metrics"]["cache_hits"], 0)
            self.assertEqual(second["metrics"]["cache_misses"], 1)
            self.assertGreater(second["metrics"]["crc_calculations"], 0)

    def test_read_error_is_not_cached_as_a_verified_result(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "source")
            destination = os.path.join(temp, "destination")
            os.mkdir(source)
            os.mkdir(destination)
            source_file = os.path.join(source, "one.bin")
            with open(source_file, "wb") as stream:
                stream.write(b"first contents")
            add_filesystem_backup_relation(db, "Read error", source, destination)
            run_configured_filesystem_backups(db)
            with open(source_file, "wb") as stream:
                stream.write(b"changed contents")
            with patch("filesystem_backup.calculate_crc32", side_effect=OSError("read denied")):
                result = run_configured_filesystem_backups(db)
            self.assertEqual(result["metrics"]["cache_hits"], 0)
            self.assertEqual(result["metrics"]["cache_misses"], 1)
            self.assertEqual(result["errors"], 1)
            self.assertEqual(result["metrics"]["files_processed"], 1)

    def test_crc_conflict_is_rechecked_instead_of_reused_from_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "source")
            destination = os.path.join(temp, "destination")
            os.mkdir(source)
            os.mkdir(destination)
            with open(os.path.join(source, "same.jpg"), "wb") as stream:
                stream.write(b"new source bytes")
            with open(os.path.join(destination, "same.jpg"), "wb") as stream:
                stream.write(b"older destination bytes")
            add_filesystem_backup_relation(db, "Conflict cache", source, destination)
            with patch("filesystem_backup._semantic_validation", return_value=("VALIDATED", "")):
                first = run_configured_filesystem_backups(db)
                second = run_configured_filesystem_backups(db)
            self.assertEqual(first["crc_conflicts"], 1)
            self.assertEqual(second["crc_conflicts"], 1)
            self.assertEqual(second["metrics"]["cache_hits"], 0)
            self.assertEqual(second["metrics"]["cache_misses"], 1)
            self.assertGreater(second["metrics"]["crc_calculations"], 0)


    def test_backup_integrity_audit_reports_missing_mismatch_and_extra_without_mutation(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "source")
            destination = os.path.join(temp, "destination")
            os.makedirs(source)
            os.makedirs(destination)
            with open(os.path.join(source, "good.bin"), "wb") as stream:
                stream.write(b"identical")
            with open(os.path.join(destination, "good.bin"), "wb") as stream:
                stream.write(b"identical")
            with open(os.path.join(source, "changed.bin"), "wb") as stream:
                stream.write(b"source-content")
            with open(os.path.join(destination, "changed.bin"), "wb") as stream:
                stream.write(b"other-content")
            with open(os.path.join(source, "missing.bin"), "wb") as stream:
                stream.write(b"not-backed-up")
            with open(os.path.join(destination, "extra.bin"), "wb") as stream:
                stream.write(b"destination-only")
            relation_id = add_filesystem_backup_relation(db, "Audit", source, destination)

            source_before = {
                name: open(os.path.join(source, name), "rb").read()
                for name in os.listdir(source)
            }
            destination_before = {
                name: open(os.path.join(destination, name), "rb").read()
                for name in os.listdir(destination)
            }
            result = audit_backup_integrity(db, [relation_id])

            self.assertEqual(result["status"], "WARNING")
            self.assertEqual(result["files_checked"], 3)
            self.assertEqual(result["verified"], 1)
            self.assertEqual(result["missing"], 1)
            self.assertEqual(result["size_mismatch"], 1)
            self.assertEqual(result["extra_destination"], 1)
            self.assertEqual(source_before, {
                name: open(os.path.join(source, name), "rb").read()
                for name in os.listdir(source)
            })
            self.assertEqual(destination_before, {
                name: open(os.path.join(destination, name), "rb").read()
                for name in os.listdir(destination)
            })

    def test_backup_integrity_audit_detects_same_size_crc_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "source")
            destination = os.path.join(temp, "destination")
            os.makedirs(source)
            os.makedirs(destination)
            with open(os.path.join(source, "file.bin"), "wb") as stream:
                stream.write(b"AAAA")
            with open(os.path.join(destination, "file.bin"), "wb") as stream:
                stream.write(b"BBBB")
            add_filesystem_backup_relation(db, "Audit CRC", source, destination)

            result = audit_backup_integrity(db)

            self.assertEqual(result["checksum_mismatch"], 1)
            self.assertEqual(result["size_mismatch"], 0)
            self.assertEqual(result["status"], "WARNING")

    def test_backup_integrity_audit_does_not_modify_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._database(temp)
            source = os.path.join(temp, "source")
            destination = os.path.join(temp, "destination")
            os.makedirs(source)
            os.makedirs(destination)
            with open(os.path.join(source, "file.bin"), "wb") as stream:
                stream.write(b"same")
            with open(os.path.join(destination, "file.bin"), "wb") as stream:
                stream.write(b"same")
            with connect_db(db) as conn:
                conn.execute(
                    "INSERT INTO backup_manifest (filepath, backup_path, crc32, size) VALUES (?, ?, ?, ?)",
                    (os.path.join(source, "file.bin"), os.path.join(destination, "file.bin"), "keep-me", 4),
                )
            add_filesystem_backup_relation(db, "Audit manifest", source, destination)

            audit_backup_integrity(db)

            with connect_db(db) as conn:
                row = conn.execute("SELECT crc32, size FROM backup_manifest").fetchone()
            self.assertEqual(tuple(row), ("keep-me", 4))


if __name__ == "__main__":
    unittest.main()

