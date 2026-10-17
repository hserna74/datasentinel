"""Manual and scheduled, read-only backup integrity verification."""
import os


def register_backup_verification_routes(app, core):
    connect_db = core.connect_db
    DB_PATH = core.DB_PATH
    get_config = core.get_config
    request = core.request
    jsonify = core.jsonify
    render_template = core.render_template
    task_manager = core.task_manager
    from backup_verification import (
        run_backup_verification, verification_status, verification_lock, verification_cancel_event,
    )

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
                    SELECT filepath, backup_path, status, expected_crc32, actual_crc32, detail, checked_at
                    FROM backup_verification_issues WHERE run_id = ? ORDER BY status, filepath
                """, (latest[0],)).fetchall()
                fields = ["filepath", "backup_path", "status", "expected_crc32",
                          "actual_crc32", "detail", "checked_at"]
                issues = [dict(zip(fields, row)) for row in rows]
        latest_fields = ["id","start_time","end_time","status","total_count","verified_count",
                         "missing_count","mismatch_count","error_count","detail"]
        return jsonify({"current": dict(verification_status),
                        "latest": dict(zip(latest_fields, latest)) if latest else None,
                        "issues": issues})

    @app.route("/api/backup-verification/start", methods=["POST"])
    def backup_verification_start():
        if any(t["task_type"] == "backup_verification" for t in task_manager.list_tasks(active_only=True)):
            return jsonify({"result": "already_queued"}), 409
        if not os.path.isdir(get_config("backup_destination_dir") or "/media/backup"):
            return jsonify({"result": "error", "message":
                "El destino de backup no está accesible. Comprueba que el volumen está montado."}), 409
        task = task_manager.submit("backup_verification", "Verificación de copias")
        return jsonify({"result": "queued", "task": task})

    @app.route("/api/backup-verification/stop", methods=["POST"])
    def backup_verification_stop():
        active = next((t for t in task_manager.list_tasks(active_only=True)
                       if t["task_type"] == "backup_verification"), None)
        if not active:
            return jsonify({"result": "not_running"}), 409
        return jsonify({"result": "cancellation_requested",
                        "task": task_manager.cancel(active["id"])})
