"""Manual and scheduled, read-only backup integrity verification."""
import os
import threading


def register_backup_verification_routes(app, core):
    connect_db = core.connect_db
    DB_PATH = core.DB_PATH
    get_config = core.get_config
    request = core.request
    jsonify = core.jsonify
    render_template = core.render_template
    scheduler = core.scheduler
    from backup_verification import (
        run_backup_verification, verification_status, verification_lock, verification_cancel_event,
    )

    def run_scheduled_verification():
        if get_config("backup_enabled") == "true":
            run_backup_verification(DB_PATH, get_config)

    try:
        scheduler.add_job(
            run_scheduled_verification, "interval",
            hours=max(1, int(get_config("backup_verify_interval_hours") or "168")),
            id="backup_verification_job", replace_existing=True,
        )
    except Exception:
        app.logger.exception("No se pudo registrar la tarea de verificación de backups")

    @app.route("/backup-verification")
    def backup_verification_page():
        return render_template("backup_verification.html", active_page='backup-verification')

    @app.route("/api/backup-verification/status")
    def backup_verification_api_status():
        with connect_db(DB_PATH) as conn:
            latest = conn.execute("""
                SELECT id, start_time, end_time, status, total_count, verified_count,
                       missing_count, mismatch_count, error_count, detail
                FROM backup_verification_runs ORDER BY id DESC LIMIT 1
            """).fetchone()
            issues = []
            if latest:
                rows = conn.execute("""
                    SELECT filepath, backup_path, status, expected_crc32, actual_crc32, detail, checked_at, catalog_name
                    FROM backup_verification_issues WHERE run_id = ? ORDER BY status, catalog_name, filepath
                """, (latest[0],)).fetchall()
                fields = ["filepath", "backup_path", "status", "expected_crc32",
                          "actual_crc32", "detail", "checked_at", "catalog_name"]
                issues = [dict(zip(fields, row)) for row in rows]
        latest_fields = ["id","start_time","end_time","status","total_count","verified_count",
                         "missing_count","mismatch_count","error_count","detail"]
        return jsonify({"current": dict(verification_status),
                        "latest": dict(zip(latest_fields, latest)) if latest else None,
                        "issues": issues})

    @app.route("/api/backup-verification/start", methods=["POST"])
    def backup_verification_start():
        if verification_status.get("is_running") or verification_lock.locked():
            return jsonify({"result": "already_running"}), 409
        data = request.get_json(silent=True) or {}
        relation_ids = data.get("relation_ids")
        from filesystem_backup import list_filesystem_backup_relations
        enabled = list_filesystem_backup_relations(DB_PATH, enabled_only=True)
        if not isinstance(relation_ids, list) or not relation_ids:
            return jsonify({"result": "error", "message":
                "Selecciona al menos una relación para comprobar sus copias."}), 400
        try:
            selected_ids = [int(value) for value in relation_ids]
        except (TypeError, ValueError):
            return jsonify({"result": "error", "message":
                "La selección de relaciones no es válida."}), 400
        enabled_ids = {rel["id"] for rel in enabled}
        if (len(set(selected_ids)) != len(selected_ids)
                or not set(selected_ids).issubset(enabled_ids)):
            return jsonify({"result": "error", "message":
                "La selección contiene relaciones repetidas, desconocidas o deshabilitadas."}), 400
        if not os.path.isdir(get_config("backup_destination_dir") or "/media/backup"):
            return jsonify({"result": "error", "message":
                "El destino de backup no está accesible. Comprueba que el volumen está montado."}), 409
        threading.Thread(target=run_backup_verification,
                         kwargs={"db_path": DB_PATH, "get_config_func": get_config,
                                 "relation_ids": selected_ids}, daemon=True).start()
        return jsonify({"result": "started", "relation_ids": selected_ids})

    @app.route("/api/backup-verification/stop", methods=["POST"])
    def backup_verification_stop():
        if not verification_lock.locked() or not verification_status.get("is_running"):
            return jsonify({"result": "not_running"}), 409
        verification_cancel_event.set()
        return jsonify({"result": "cancellation_requested"})
    @app.route("/api/backup-verification/config", methods=["GET", "POST"])
    def backup_verification_config():
        if request.method == "POST":
            data = request.get_json(silent=True) or {}
            try:
                hours = int(data.get("interval_hours", 168))
                if not 1 <= hours <= 8760:
                    raise ValueError
            except (TypeError, ValueError):
                return jsonify({"result": "error", "message":
                    "El intervalo debe estar entre 1 y 8760 horas."}), 400
            with connect_db(DB_PATH) as conn:
                conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('backup_verify_interval_hours', ?)", (str(hours),))
            scheduler.reschedule_job("backup_verification_job", trigger="interval", hours=hours)
            return jsonify({"result": "saved", "interval_hours": hours})
        return jsonify({"interval_hours": int(get_config("backup_verify_interval_hours") or "168")})
