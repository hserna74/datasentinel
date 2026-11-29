"""Rutas de salud, estadísticas y gestión de duplicados."""
import os
import threading

_duplicate_scan_cancel = threading.Event()
_duplicate_scan_lock = threading.Lock()

def _duplicate_file_signature(path):
    """Identidad y metadatos de un fichero para detectar cambios concurrentes."""
    stat = os.stat(path, follow_symlinks=False)
    if not os.path.isfile(path) or os.path.islink(path):
        raise OSError("El candidato ya no es un fichero regular.")
    return (
        stat.st_dev, stat.st_ino, stat.st_size,
        getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1_000_000_000)),
        getattr(stat, "st_ctime_ns", int(stat.st_ctime * 1_000_000_000)),
    )


def register_library_routes(app, core):
    connect_db = core.connect_db
    DB_PATH = core.DB_PATH
    configured_source_roots = getattr(core, "_configured_source_roots", lambda: [])
    shutil = core.shutil
    jsonify = core.jsonify
    is_read_only_mode = core.is_read_only_mode
    request = core.request
    sqlite3 = core.sqlite3
    datetime = core.datetime
    timedelta = core.timedelta
    io = core.io
    csv = core.csv
    Response = core.Response
    calculate_crc32 = core.calculate_crc32
    is_path_in_media = core.is_path_in_media
    os = core.os

    @app.route('/api/health')
    def api_health():
        """Resumen del estado de la fototeca y del almacenamiento."""
        conn = connect_db(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT status, COUNT(*) FROM files GROUP BY status")
        counts = dict(c.fetchall())
        c.execute("SELECT start_time, end_time, status, backup_count, duration_seconds FROM scans ORDER BY id DESC LIMIT 1")
        last_scan = c.fetchone()
        c.execute("SELECT start_time, end_time, status, copied_count, skipped_count, error_count FROM backup_runs ORDER BY id DESC LIMIT 1")
        last_backup = c.fetchone()
        conn.close()
        try:
            roots = configured_source_roots()
            available_roots = [item["source_path"] for item in roots
                               if os.path.isdir(item["source_path"])]
            usages = [shutil.disk_usage(path) for path in available_roots]
            storage = {
                "total_bytes": sum(item.total for item in usages),
                "used_bytes": sum(item.used for item in usages),
                "free_bytes": sum(item.free for item in usages),
            }
        except OSError:
            storage = {"total_bytes": 0, "used_bytes": 0, "free_bytes": 0}
        return jsonify({
            "read_only": is_read_only_mode(),
            "status": "critical" if counts.get("CORRUPT", 0) or counts.get("MISSING", 0) or (last_backup and last_backup[5]) else "healthy",
            "counts": {"ok": counts.get("OK", 0), "corrupt": counts.get("CORRUPT", 0),
                       "missing": counts.get("MISSING", 0), "total": sum(counts.values())},
            "storage": storage,
            "last_scan": {"start_time": last_scan[0], "end_time": last_scan[1],
                          "status": last_scan[2], "backup_count": last_scan[3] or 0,
                          "duration_seconds": last_scan[4] or 0} if last_scan else None,
            "last_backup": {"start_time": last_backup[0], "end_time": last_backup[1],
                            "status": last_backup[2], "copied": last_backup[3] or 0,
                            "skipped": last_backup[4] or 0, "errors": last_backup[5] or 0}
                           if last_backup else None
        })
    
    
    @app.route('/api/backups/history')
    def api_backup_history():
        try:
            limit = int(request.args.get("limit", "10"))
        except (TypeError, ValueError):
            limit = 10
        limit = min(100, max(1, limit))
        conn = connect_db(DB_PATH)
        rows = conn.execute(
            "SELECT id, start_time, end_time, status, copied_count, skipped_count, error_count, detail "
            "FROM backup_runs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        conn.close()
        return jsonify([{
            "id": row[0], "start_time": row[1], "end_time": row[2], "status": row[3],
            "copied": row[4] or 0, "skipped": row[5] or 0, "errors": row[6] or 0,
            "detail": row[7] or ""
        } for row in rows])
    
    
    @app.route('/api/statistics')
    def api_statistics():
        """Resumen histórico de escaneos, incidencias y copias de seguridad."""
        try:
            days = int(request.args.get("days", "30"))
        except (TypeError, ValueError):
            days = 30
        if days not in (0, 7, 30, 90, 365):
            return jsonify({"error": "days must be one of 0, 7, 30, 90, 365"}), 400
    
        cutoff = (datetime.now().date() - timedelta(days=days - 1)).isoformat() if days else None
        where = " WHERE date(s.start_time) >= ?" if cutoff else ""
        params = (cutoff,) if cutoff else ()
    
        conn = connect_db(DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            library_rows = conn.execute(
                "SELECT status, COUNT(*) AS amount FROM files GROUP BY status"
            ).fetchall()
            library = {row["status"]: row["amount"] for row in library_rows}
    
            scan_summary = conn.execute(
                "SELECT COUNT(s.id) AS runs, COALESCE(SUM(s.total_scanned), 0) AS scanned, "
                "COALESCE(SUM(s.backup_count), 0) AS copied, "
                "COALESCE(SUM(COALESCE(i.corrupt_count, s.corrupt_count, 0)), 0) AS corrupt, "
                "COALESCE(SUM(COALESCE(i.missing_count, s.missing_count, 0)), 0) AS missing, "
                "COALESCE(SUM(s.duration_seconds), 0) AS duration, "
                "SUM(CASE WHEN s.status = 'COMPLETADO' THEN 1 ELSE 0 END) AS completed "
                "FROM scans s LEFT JOIN ("
                "SELECT scan_id, "
                "SUM(CASE WHEN status = 'CORRUPT' THEN 1 ELSE 0 END) AS corrupt_count, "
                "SUM(CASE WHEN status = 'MISSING' THEN 1 ELSE 0 END) AS missing_count "
                "FROM scan_issues GROUP BY scan_id"
                ") i ON i.scan_id = s.id" + where,
                params
            ).fetchone()
    
            daily = conn.execute(
                "SELECT date(s.start_time) AS day, COUNT(s.id) AS runs, "
                "COALESCE(SUM(s.total_scanned), 0) AS scanned, "
                "COALESCE(SUM(s.backup_count), 0) AS copied, "
                "COALESCE(SUM(COALESCE(i.corrupt_count, s.corrupt_count, 0)), 0) AS corrupt, "
                "COALESCE(SUM(COALESCE(i.missing_count, s.missing_count, 0)), 0) AS missing, "
                "COALESCE(SUM(s.duration_seconds), 0) AS duration "
                "FROM scans s LEFT JOIN ("
                "SELECT scan_id, "
                "SUM(CASE WHEN status = 'CORRUPT' THEN 1 ELSE 0 END) AS corrupt_count, "
                "SUM(CASE WHEN status = 'MISSING' THEN 1 ELSE 0 END) AS missing_count "
                "FROM scan_issues GROUP BY scan_id"
                ") i ON i.scan_id = s.id" + where +
                " GROUP BY date(s.start_time) ORDER BY day ASC",
                params
            ).fetchall()
    
            backup_where = " WHERE date(start_time) >= ?" if cutoff else ""
            backup_summary = conn.execute(
                "SELECT COUNT(*) AS runs, COALESCE(SUM(copied_count), 0) AS copied, "
                "COALESCE(SUM(skipped_count), 0) AS skipped, "
                "COALESCE(SUM(error_count), 0) AS errors "
                "FROM backup_runs" + backup_where,
                params
            ).fetchone()
            verified_backups = conn.execute("SELECT COUNT(*) FROM backup_manifest").fetchone()[0]
            action_count = conn.execute(
                "SELECT COUNT(*) FROM file_actions" +
                (" WHERE date(created_at) >= ?" if cutoff else ""),
                params
            ).fetchone()[0]
        finally:
            conn.close()
    
        total_library = sum(library.values())
        return jsonify({
            "days": days,
            "cutoff": cutoff,
            "summary": {
                "scan_runs": scan_summary["runs"] or 0,
                "completed_scans": scan_summary["completed"] or 0,
                "scanned": scan_summary["scanned"] or 0,
                "copied": scan_summary["copied"] or 0,
                "corrupt": scan_summary["corrupt"] or 0,
                "missing": scan_summary["missing"] or 0,
                "duration_seconds": round(scan_summary["duration"] or 0, 1),
                "backup_runs": backup_summary["runs"] or 0,
                "backup_copied": backup_summary["copied"] or 0,
                "backup_skipped": backup_summary["skipped"] or 0,
                "backup_errors": backup_summary["errors"] or 0,
                "verified_backups": verified_backups,
                "file_actions": action_count
            },
            "library": {
                "total": total_library,
                "ok": library.get("OK", 0),
                "corrupt": library.get("CORRUPT", 0),
                "missing": library.get("MISSING", 0),
                "quarantined": library.get("QUARANTINED", 0),
                "other": sum(value for status, value in library.items()
                             if status not in ("OK", "CORRUPT", "MISSING", "QUARANTINED"))
            },
            "daily": [{
                "day": row["day"],
                "runs": row["runs"] or 0,
                "scanned": row["scanned"] or 0,
                "copied": row["copied"] or 0,
                "corrupt": row["corrupt"] or 0,
                "missing": row["missing"] or 0,
                "duration_seconds": round(row["duration"] or 0, 1)
            } for row in daily]
        })
    
    
    @app.route('/api/statistics/export.csv')
    def export_statistics_csv():
        """Exporta el resumen diario del periodo seleccionado a CSV."""
        response = api_statistics()
        if isinstance(response, tuple):
            return response
        data = response.get_json()
        output = io.StringIO()
        writer = csv.writer(output, delimiter=';')
        writer.writerow(['Fecha', 'Ejecuciones', 'Fotos examinadas', 'Copiadas', 'Corruptas registradas', 'Faltantes', 'Duración (segundos)'])
        for row in data.get("daily", []):
            writer.writerow([row["day"], row["runs"], row["scanned"], row["copied"],
                             row["corrupt"], row["missing"], row["duration_seconds"]])
        return Response(
            '\ufeff' + output.getvalue(),
            mimetype='text/csv; charset=utf-8',
            headers={'Content-Disposition': 'attachment; filename=estadisticas_fototeca.csv'}
        )
    
    
    task_manager = core.task_manager

    def run_duplicate_scan(payload, cancel_event):
        """Calcula duplicados dentro del worker central, con cancelación cooperativa."""
        conn = connect_db(DB_PATH)
        try:
            rows = conn.execute("SELECT filepath, mtime, size, crc32 FROM files WHERE status = 'OK' ORDER BY filepath").fetchall()
        finally:
            conn.close()
        grouped, errors, crc_updates = {}, 0, []
        total = len(rows)
        for index, (filepath, saved_mtime, saved_size, cached_crc) in enumerate(rows, 1):
            if cancel_event.is_set():
                return {"result": "cancelled", "cancelled": True, "processed": index - 1, "total": total}
            if not is_path_in_media(filepath) or not os.path.isfile(filepath):
                continue
            try:
                signature_before = _duplicate_file_signature(filepath)
                stat = os.stat(filepath, follow_symlinks=False)
                if stat.st_mtime != saved_mtime or stat.st_size != saved_size:
                    continue
                crc = cached_crc or calculate_crc32(filepath)
                signature_after = _duplicate_file_signature(filepath)
                if signature_after != signature_before:
                    errors += 1
                    continue
                if not crc:
                    errors += 1
                    continue
                if not cached_crc:
                    crc_updates.append((crc, filepath, saved_mtime, saved_size))
                grouped.setdefault((crc, saved_size), []).append(filepath)
            except OSError:
                errors += 1
        if cancel_event.is_set():
            return {"result": "cancelled", "cancelled": True, "processed": total, "total": total}
        if crc_updates and not is_read_only_mode():
            conn = connect_db(DB_PATH)
            try:
                conn.executemany("UPDATE files SET crc32 = ? WHERE filepath = ? AND mtime = ? AND size = ?", crc_updates)
                conn.commit()
            finally:
                conn.close()
        groups = []
        for (crc, size), paths in grouped.items():
            if len(paths) > 1:
                paths = sorted(paths)
                groups.append({"crc32": crc, "size": size, "count": len(paths), "files": paths, "keep": paths[0], "candidates": paths[1:]})
        groups.sort(key=lambda item: (-item["count"], -item["size"]))
        return {"result": "success", "cancelled": False, "groups": groups, "group_count": len(groups),
                "duplicate_files": sum(g["count"] - 1 for g in groups), "errors": errors,
                "method": "CRC32+size", "read_only": is_read_only_mode()}

    task_manager.register_handler("duplicates", run_duplicate_scan)

    def latest_duplicate_result():
        for task in task_manager.list_tasks(active_only=False, limit=1000):
            if task.get("task_type") == "duplicates" and task.get("status") in ("completed", "completed_with_errors"):
                result = task.get("result")
                if isinstance(result, dict) and result.get("result") == "success":
                    return result
        return None

    @app.route('/api/duplicates')
    def api_duplicates():
        """Encola la búsqueda de duplicados en la cola FIFO central."""
        active = next((task for task in task_manager.list_tasks(active_only=True, limit=1000) if task.get("task_type") == "duplicates"), None)
        if active:
            return jsonify({"result": "already_running", "task": active}), 409
        task = task_manager.submit("duplicates", "Comprobación de duplicados")
        return jsonify({"result": "queued", "task": task}), 202

    @app.route('/api/duplicates/cancel', methods=['POST'])
    def cancel_duplicate_scan():
        """Solicita la cancelación de la tarea central de duplicados."""
        active = next((task for task in task_manager.list_tasks(active_only=True, limit=1000) if task.get("task_type") == "duplicates"), None)
        if not active:
            return jsonify({"result": "not_running", "cancelled": False}), 409
        task = task_manager.cancel(active["id"])
        return jsonify({"result": "cancellation_requested", "cancelled": True, "task": task})

    @app.route('/api/duplicates/export.csv')
    def export_duplicate_candidates_csv():
        """Exporta candidatas a eliminación sin modificar ningún archivo."""
        data = latest_duplicate_result()
        if data is None:
            return jsonify({"result": "no_completed_duplicate_scan"}), 409
        output = io.StringIO()
        writer = csv.writer(output, delimiter=';')
        writer.writerow(['CRC32', 'Tamaño (bytes)', 'Ruta', 'Acción propuesta'])
        for group in data.get('groups', []):
            for filepath in group.get('candidates', []):
                writer.writerow([group['crc32'], group['size'], filepath, 'Candidata; revisar antes de borrar'])
        return Response(
            '\ufeff' + output.getvalue(),
            mimetype='text/csv; charset=utf-8',
            headers={'Content-Disposition': 'attachment; filename=candidatas_duplicados.csv'}
        )
    
    
    @app.route('/api/duplicates/delete', methods=['POST'])
    def delete_duplicate_candidates():
        """Elimina únicamente duplicados seleccionados y registra el borrado intencionado."""
        if is_read_only_mode():
            return jsonify({"result": "read_only_mode"}), 403
        data = request.get_json(silent=True) or {}
        if data.get('confirmed') is not True:
            return jsonify({"result": "confirmation_required"}), 400
        selected = data.get('paths')
        if not isinstance(selected, list) or not selected:
            return jsonify({"result": "no_selection"}), 400
        if any(not isinstance(path, str) or not path or not is_path_in_media(path) for path in selected):
            return jsonify({"result": "invalid_path"}), 400
        if len(set(selected)) != len(selected):
            return jsonify({"result": "duplicate_selection"}), 400
    
        duplicate_data = latest_duplicate_result()
        if duplicate_data is None:
            return jsonify({"result": "no_completed_duplicate_scan"}), 409
        group_by_path = {}
        for group in duplicate_data.get('groups', []):
            for path in group['files']:
                group_by_path[path] = group
        if any(path not in group_by_path for path in selected):
            return jsonify({"result": "not_a_current_duplicate"}), 409
    
        selected_set = set(selected)
        for group in duplicate_data.get('groups', []):
            selected_in_group = selected_set.intersection(group['files'])
            if selected_in_group and len(selected_in_group) >= len(group['files']):
                return jsonify({"result": "must_keep_one_per_group", "group": group['files']}), 400
    
        # The latest completed scan can become stale while waiting in the queue.
        # Revalidate every member of each selected group, not only selected files.
        for group in duplicate_data.get('groups', []):
            selected_in_group = selected_set.intersection(group['files'])
            if not selected_in_group:
                continue
            current_members = []
            for path in group['files']:
                if not is_path_in_media(path) or not os.path.isfile(path):
                    continue
                try:
                    signature_before = _duplicate_file_signature(path)
                    current_crc = calculate_crc32(path)
                    signature_after = _duplicate_file_signature(path)
                except OSError:
                    continue
                if (signature_before == signature_after
                        and signature_after[2] == group['size']
                        and current_crc == group['crc32']):
                    current_members.append(path)
            if len(current_members) < 2 or not selected_in_group.issubset(current_members):
                return jsonify({"result": "not_a_current_duplicate", "group": group['files']}), 409

        # Conservar la firma validada para impedir que un cambio posterior
        # convierta una ruta seleccionada en otro fichero distinto.
        validated_signatures = {}
        for group in duplicate_data.get('groups', []):
            selected_in_group = selected_set.intersection(group['files'])
            if not selected_in_group:
                continue
            for filepath in group['files']:
                if filepath not in selected_set:
                    continue
                try:
                    signature = _duplicate_file_signature(filepath)
                    current_crc = calculate_crc32(filepath)
                    if (_duplicate_file_signature(filepath) != signature
                            or signature[2] != group['size']
                            or current_crc != group['crc32']):
                        return jsonify({"result": "not_a_current_duplicate", "group": group['files']}), 409
                    validated_signatures[filepath] = signature
                except OSError:
                    return jsonify({"result": "not_a_current_duplicate", "group": group['files']}), 409

        conn = connect_db(DB_PATH)
        deleted, failures = [], []
        try:
            for filepath in selected:
                # Revalidar ruta, tipo e identidad justo antes del unlink.
                if not is_path_in_media(filepath) or not os.path.isfile(filepath) or os.path.islink(filepath):
                    failures.append({"path": filepath, "reason": "file_not_found_or_unsafe"})
                    continue
                try:
                    if _duplicate_file_signature(filepath) != validated_signatures.get(filepath):
                        failures.append({"path": filepath, "reason": "file_changed_after_validation"})
                        continue
                    os.remove(filepath)
                    conn.execute(
                        "UPDATE files SET status = 'MISSING_DELETED', error = ?, last_checked = CURRENT_TIMESTAMP WHERE filepath = ?",
                        ("Duplicado eliminado intencionadamente desde la herramienta de duplicados", filepath)
                    )
                    conn.execute(
                        "INSERT INTO file_actions (action, original_path, resulting_path, detail) VALUES (?, ?, ?, ?)",
                        ("duplicate_delete", filepath, None, "Borrado intencionado confirmado desde la comprobación de duplicados")
                    )
                    deleted.append(filepath)
                except OSError as exc:
                    failures.append({"path": filepath, "reason": str(exc)})
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return jsonify({"result": "success" if not failures else "partial",
                        "deleted": deleted, "failures": failures})
