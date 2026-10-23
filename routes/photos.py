"""Rutas de restauración, incidencias y acciones sobre archivos."""

def register_photo_routes(app, core):
    connect_db = core.connect_db
    DB_PATH = core.DB_PATH
    get_verified_backup = core.get_verified_backup
    calculate_crc32 = core.calculate_crc32
    is_read_only_mode = core.is_read_only_mode
    configured_source_roots = getattr(core, "_configured_source_roots", lambda: [])
    is_path_in_media = core.is_path_in_media
    request = core.request
    jsonify = core.jsonify
    send_file = core.send_file
    os = core.os
    shutil = core.shutil
    Response = core.Response
    io = core.io
    csv = core.csv

    def quarantine_dir_for(filepath):
        """Devuelve la cuarentena dentro de la raíz de catálogo que contiene el archivo."""
        candidate = os.path.realpath(filepath)
        for relation in configured_source_roots():
            source_path = str(relation.get("source_path") or "").strip()
            if not source_path:
                continue
            root = os.path.realpath(source_path)
            try:
                if os.path.commonpath([root, candidate]) == root:
                    return os.path.join(root, "_cuarentena")
            except ValueError:
                continue
        return None

    @app.route('/api/photo/restore', methods=['POST'])
    def restore_photo_from_backup():
        """Restaura una fotografía explícitamente y conserva el original en cuarentena."""
        if is_read_only_mode():
            return jsonify({"result": "read_only_mode"}), 403
        data = request.get_json(silent=True) or {}
        filepath = data.get("path")
        if not filepath or not is_path_in_media(filepath):
            return jsonify({"result": "invalid_path"}), 400
    
        conn = connect_db(DB_PATH)
        photo = conn.execute("SELECT status FROM photos WHERE filepath = ?", (filepath,)).fetchone()
        conn.close()
        if not photo or photo[0] not in ("CORRUPT", "MISSING"):
            return jsonify({"result": "invalid_photo_status"}), 409
        if photo[0] == "CORRUPT" and not os.path.isfile(filepath):
            return jsonify({"result": "invalid_path"}), 400
        if photo[0] == "MISSING" and os.path.exists(filepath):
            return jsonify({"result": "photo_no_longer_missing"}), 409
    
        backup_path, backup_crc, verification_error = get_verified_backup(filepath)
        if verification_error:
            return jsonify({"result": verification_error}), 409
        expected_crc = backup_crc
    
        import tempfile
        fd, temp_path = tempfile.mkstemp(prefix=".restore-", suffix=".tmp", dir=os.path.dirname(filepath))
        os.close(fd)
        quarantine_path = None
        try:
            shutil.copy2(backup_path, temp_path)
            if calculate_crc32(temp_path) != expected_crc:
                return jsonify({"result": "restore_verification_failed"}), 409
            if os.path.isfile(filepath):
                quarantine_dir = quarantine_dir_for(filepath)
                if not quarantine_dir:
                    return jsonify({"result": "invalid_path"}), 400
                os.makedirs(quarantine_dir, exist_ok=True)
                stem, extension = os.path.splitext(os.path.basename(filepath))
                quarantine_path = os.path.join(quarantine_dir, f"{stem}.before-restore{extension}")
                suffix = 1
                while os.path.exists(quarantine_path):
                    quarantine_path = os.path.join(quarantine_dir, f"{stem}.before-restore-{suffix}{extension}")
                    suffix += 1
                shutil.move(filepath, quarantine_path)
            try:
                os.replace(temp_path, filepath)
            except Exception:
                if quarantine_path and not os.path.exists(filepath) and os.path.exists(quarantine_path):
                    shutil.move(quarantine_path, filepath)
                raise
            conn = connect_db(DB_PATH)
            stat = os.stat(filepath)
            conn.execute("UPDATE photos SET status = 'OK', error = 'Restaurado desde backup verificado', mtime = ?, size = ?, crc32 = ?, last_checked = CURRENT_TIMESTAMP WHERE filepath = ?",
                         (stat.st_mtime, stat.st_size, backup_crc, filepath))
            conn.execute("INSERT INTO file_actions (action, original_path, resulting_path, detail) VALUES (?, ?, ?, ?)",
                         ("restore", filepath, quarantine_path, f"Restaurado desde {backup_path}; CRC32={backup_crc}"))
            conn.commit()
            conn.close()
            return jsonify({"result": "success", "quarantined_original": quarantine_path, "crc32": backup_crc})
        except Exception as e:
            app.logger.exception("Error restaurando %s desde backup", filepath)
            return jsonify({"result": "restore_error", "message": str(e)}), 500
        finally:
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except OSError:
                pass

    @app.route('/api/scans/<int:scan_id>/details')
    def api_scan_details(scan_id):
        conn = connect_db(DB_PATH)
        c = conn.cursor()
        c.execute(
            "SELECT filepath, status, error FROM scan_issues WHERE scan_id = ? ORDER BY status, filepath",
            (scan_id,)
        )
        rows = c.fetchall()
    
        # Compatibilidad con ejecuciones antiguas anteriores a scan_issues.
        if not rows:
            c.execute(
                "SELECT filepath, status, error FROM photos "
                "WHERE last_scan_id = ? AND status IN ('CORRUPT', 'MISSING')",
                (scan_id,)
            )
            rows = c.fetchall()
        conn.close()
    
        details = []
        source_crcs = {}
        if rows:
            photo_conn = connect_db(DB_PATH)
            source_paths = [row[0] for row in rows]
            placeholders = ",".join("?" for _ in source_paths)
            source_rows = photo_conn.execute(
                f"SELECT filepath, crc32 FROM photos WHERE filepath IN ({placeholders})",
                source_paths,
            ).fetchall()
            photo_conn.close()
            source_crcs = {path: crc for path, crc in source_rows}

        for filepath, status, error in rows:
            backup_path, backup_crc, verification_error = get_verified_backup(filepath)
            source_crc = source_crcs.get(filepath)
            crc_mismatch = bool(source_crc and backup_crc and source_crc.upper() != str(backup_crc).upper())
            # If source and backup disagree, neither copy can be assumed correct.
            # Do not offer a one-click restore until the user has assessed the evidence.
            restore_available = verification_error is None and not crc_mismatch
            if crc_mismatch:
                discrepancy_type = "SOURCE_BACKUP_CRC_MISMATCH"
            elif status == "MISSING":
                discrepancy_type = "SOURCE_MISSING"
            elif status == "CORRUPT":
                discrepancy_type = "SOURCE_CORRUPT"
            else:
                discrepancy_type = "OTHER"
            details.append({
                "filepath": filepath,
                "status": status,
                "error": error,
                "source_crc": source_crc,
                "backup_crc": backup_crc,
                "backup_path": backup_path if verification_error is None else None,
                "crc_mismatch": crc_mismatch,
                "discrepancy_type": discrepancy_type,
                "restore_available": restore_available,
                "restore_unavailable_reason": (
                    "source_backup_crc_mismatch" if crc_mismatch else verification_error
                )
            })
        return jsonify(details)
    
    @app.route('/api/scans/<int:scan_id>/export/csv')
    def export_scan_csv(scan_id):
        conn = connect_db(DB_PATH)
        c = conn.cursor()
        c.execute(
            "SELECT filepath, status, error, last_checked FROM scan_issues "
            "WHERE scan_id = ? ORDER BY status, filepath",
            (scan_id,)
        )
        rows = c.fetchall()
    
        # Compatibilidad con ejecuciones antiguas anteriores a scan_issues.
        if not rows:
            c.execute(
                "SELECT filepath, status, error, last_checked FROM photos "
                "WHERE last_scan_id = ? AND status IN ('CORRUPT', 'MISSING')",
                (scan_id,)
            )
            rows = c.fetchall()
        conn.close()
    
        output = io.StringIO()
        writer = csv.writer(output, delimiter=';')
        writer.writerow(['Ruta del Archivo', 'Estado', 'Detalle del Error', 'Fecha de Verificación'])
        
        for row in rows:
            writer.writerow(row)
    
        csv_data = output.getvalue()
        filename = f"incidencias_fototeca_ejecucion_{scan_id}.csv"
        
        return Response(
            csv_data,
            mimetype="text/csv",
            headers={"Content-Disposition": f"attachment; filename={filename}"}
        )

    @app.route('/api/photo/preview')
    def preview_photo():
        filepath = request.args.get('path')
        if filepath and is_path_in_media(filepath) and os.path.isfile(filepath):
            try:
                return send_file(filepath)
            except Exception as e:
                return str(e), 500
        return "Archivo no encontrado", 404
    
    @app.route('/api/photo/quarantine', methods=['POST'])
    def move_to_quarantine():
        if is_read_only_mode():
            return jsonify({"result": "read_only_mode"}), 403
        data = request.json or {}
        filepath = data.get('path')
        
        if not filepath or not is_path_in_media(filepath) or not os.path.isfile(filepath):
            return jsonify({"result": "file_not_found"}), 404
    
        quarantine_dir = quarantine_dir_for(filepath)
        if not quarantine_dir:
            return jsonify({"result": "invalid_path"}), 400
        os.makedirs(quarantine_dir, exist_ok=True)
        filename = os.path.basename(filepath)
        stem, extension = os.path.splitext(filename)
        dest_path = os.path.join(quarantine_dir, filename)
        suffix = 1
        while os.path.exists(dest_path):
            dest_path = os.path.join(quarantine_dir, f"{stem}_{suffix}{extension}")
            suffix += 1
    
        try:
            shutil.move(filepath, dest_path)
            conn = connect_db(DB_PATH)
            c = conn.cursor()
            c.execute("UPDATE photos SET status = 'QUARANTINED', filepath = ? WHERE filepath = ?", (dest_path, filepath))
            c.execute("INSERT INTO file_actions (action, original_path, resulting_path, detail) VALUES (?, ?, ?, ?)",
                      ("quarantine", filepath, dest_path, "Movimiento manual desde la interfaz"))
            conn.commit()
            conn.close()
            return jsonify({"result": "success", "new_path": dest_path})
        except Exception as e:
            return jsonify({"result": "error", "message": str(e)}), 500
    
    @app.route('/api/photo/missing/resolve', methods=['POST'])
    def resolve_missing_photo():
        """Cierra manualmente una incidencia de archivo desaparecido."""
        data = request.get_json(silent=True) or {}
        filepath = data.get('path')
        action = data.get('action')
        if not filepath or not is_path_in_media(filepath):
            return jsonify({"result": "invalid_path"}), 400
        if action not in ('confirm_deleted', 'ignore'):
            return jsonify({"result": "invalid_action"}), 400
    
        new_status = 'MISSING_DELETED' if action == 'confirm_deleted' else 'MISSING_IGNORED'
        description = ('Borrado confirmado manualmente' if action == 'confirm_deleted'
                       else 'Excluido manualmente de futuras alertas')
        conn = connect_db(DB_PATH)
        c = conn.cursor()
        c.execute("UPDATE photos SET status = ?, error = ?, last_checked = CURRENT_TIMESTAMP WHERE filepath = ? AND status = 'MISSING'",
                  (new_status, description, filepath))
        changed = c.rowcount
        if changed:
            c.execute("INSERT INTO file_actions (action, original_path, resulting_path, detail) VALUES (?, ?, ?, ?)",
                      (action, filepath, None, description))
        conn.commit()
        conn.close()
        if not changed:
            return jsonify({"result": "not_pending"}), 404
        return jsonify({"result": "success", "status": new_status})
