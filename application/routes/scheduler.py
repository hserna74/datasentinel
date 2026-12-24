"""Weekly task scheduling backed by SQLite and the shared task queue."""
import json
import re
import sqlite3
from datetime import datetime

from apscheduler.triggers.cron import CronTrigger

ALLOWED_OPERATIONS = {
    "backup": "Copia de seguridad",
    "integrity": "Comprobación de integridad",
    "backup_verification": "Verificación de copias",
}
VALID_DAYS = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}
TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def register_scheduler_routes(app, core):
    connect_db = core.connect_db
    DB_PATH = core.DB_PATH
    request = core.request
    jsonify = core.jsonify
    render_template = core.render_template
    scheduler = core.scheduler
    task_manager = core.task_manager
    get_config = core.get_config
    from filesystem_backup import ensure_filesystem_backup_table, list_filesystem_backup_relations

    def schedule_db():
        """Open a scheduler connection that returns named SQLite rows."""
        conn = connect_db(DB_PATH)
        conn.row_factory = sqlite3.Row
        return conn

    def ensure_schedule_table():
        with schedule_db() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS scheduled_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    days_of_week TEXT NOT NULL,
                    time_of_day TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    last_run_at TEXT,
                    catalog_ids TEXT NOT NULL DEFAULT '[]'
                )
            """)
            columns = {row[1] for row in conn.execute('PRAGMA table_info(scheduled_tasks)')}
            if 'catalog_ids' not in columns:
                conn.execute("ALTER TABLE scheduled_tasks ADD COLUMN catalog_ids TEXT NOT NULL DEFAULT '[]'")

    def eligible_catalogs(operation):
        ensure_filesystem_backup_table(DB_PATH)
        relations = list_filesystem_backup_relations(DB_PATH, enabled_only=True)
        if operation in ("backup", "backup_verification"):
            relations = [item for item in relations if item.get("destination_path")]
        return relations

    def serialize_schedule(row):
        item = dict(row)
        item["days"] = [day for day in item.pop("days_of_week").split(",") if day]
        item["day_labels"] = [day.upper() for day in item["days"]]
        try:
            item["catalog_ids"] = [int(value) for value in json.loads(item.get("catalog_ids") or "[]")]
        except (TypeError, ValueError, json.JSONDecodeError):
            item["catalog_ids"] = []
        catalog_map = {catalog["id"]: catalog["name"] for catalog in eligible_catalogs(item["operation"])}
        item["catalog_names"] = [catalog_map[catalog_id] for catalog_id in item["catalog_ids"] if catalog_id in catalog_map]
        item["next_run_at"] = None
        job = scheduler.get_job(f"scheduled_task_{item['id']}")
        if item["status"] == "active" and job and job.next_run_time:
            item["next_run_at"] = job.next_run_time.isoformat()
        return item

    def load_schedule(row):
        job_id = f"scheduled_task_{row['id']}"
        if row["status"] != "active":
            try:
                scheduler.remove_job(job_id)
            except Exception:
                pass
            return
        days = ",".join(day for day in row["days_of_week"].split(",") if day in VALID_DAYS)
        if not days:
            return
        hour, minute = (int(part) for part in row["time_of_day"].split(":"))
        scheduler.add_job(
            enqueue_schedule, CronTrigger(day_of_week=days, hour=hour, minute=minute),
            id=job_id, args=[row["id"]], replace_existing=True,
            max_instances=1, coalesce=True, misfire_grace_time=3600,
        )

    def enqueue_schedule(schedule_id, force=False):
        with schedule_db() as conn:
            row = conn.execute("SELECT * FROM scheduled_tasks WHERE id=?", (schedule_id,)).fetchone()
            if not row or row["status"] == "cancelled" or (row["status"] != "active" and not force):
                return {"result": "skipped", "message": "La programación no está activa."}
            conn.execute("UPDATE scheduled_tasks SET last_run_at=? WHERE id=?",
                         (datetime.now().astimezone().isoformat(), schedule_id))
        operation = row["operation"]
        if operation not in ALLOWED_OPERATIONS:
            app.logger.error("Tipo de programación no válido: %s", operation)
            return {"result": "skipped", "message": "Tipo de tarea no válido."}
        if operation in ("backup", "backup_verification") and get_config("backup_enabled") != "true":
            app.logger.info("Se omite la programación %s porque las copias están deshabilitadas", schedule_id)
            return {"result": "skipped", "message": "Las copias de seguridad están deshabilitadas en Configuración."}
        try:
            selected_ids = [int(value) for value in json.loads(row["catalog_ids"] or "[]")]
        except (TypeError, ValueError, json.JSONDecodeError):
            selected_ids = []
        catalogs = eligible_catalogs(operation)
        catalog_map = {item["id"]: item for item in catalogs}
        if not selected_ids or any(catalog_id not in catalog_map for catalog_id in selected_ids):
            app.logger.warning("La programación %s tiene catálogos seleccionados inexistentes o desactivados", schedule_id)
            return {"result": "skipped", "message": "Uno o varios catálogos seleccionados ya no están disponibles."}
        catalogs = [catalog_map[catalog_id] for catalog_id in selected_ids]
        names = [item["name"] for item in catalogs]
        task = task_manager.submit(
            "catalog_operation", f"{row['name']} — {ALLOWED_OPERATIONS[operation]}",
            catalog_name=", ".join(names),
            payload={
                "operation": operation,
                "catalog_ids": [item["id"] for item in catalogs],
                "catalog_names": names,
                "scheduled": True,
                "schedule_id": schedule_id,
            },
        )
        return {"result": "queued", "task": task}

    def validate_payload(data):
        name = str(data.get("name") or "").strip()
        operation = str(data.get("operation") or "").strip()
        days = data.get("days", data.get("days_of_week"))
        time_of_day = str(data.get("time") or data.get("time_of_day") or "").strip()
        if not name or len(name) > 100:
            raise ValueError("Indica un nombre de hasta 100 caracteres.")
        if operation not in ALLOWED_OPERATIONS:
            raise ValueError("Selecciona un tipo de tarea válido.")
        if not isinstance(days, list) or not days:
            raise ValueError("Selecciona al menos un día de la semana.")
        normalized_set = {str(day).lower() for day in days}
        if any(day not in VALID_DAYS for day in normalized_set):
            raise ValueError("Los días seleccionados no son válidos.")
        normalized_days = sorted(normalized_set, key=["mon","tue","wed","thu","fri","sat","sun"].index)
        if not TIME_RE.match(time_of_day):
            raise ValueError("La hora debe tener el formato HH:MM.")
        raw_catalog_ids = data.get("catalog_ids")
        if not isinstance(raw_catalog_ids, list) or not raw_catalog_ids:
            raise ValueError("Selecciona al menos un catálogo.")
        try:
            catalog_ids = list(dict.fromkeys(int(value) for value in raw_catalog_ids))
        except (TypeError, ValueError):
            raise ValueError("La selección de catálogos no es válida.")
        allowed_ids = {item["id"] for item in eligible_catalogs(operation)}
        if not catalog_ids or any(value not in allowed_ids for value in catalog_ids):
            raise ValueError("Hay catálogos que no están disponibles para este tipo de tarea.")
        enabled = data.get("enabled", True)
        if isinstance(enabled, str):
            enabled = enabled.lower() == "true"
        return name, operation, ",".join(normalized_days), time_of_day, "active" if enabled else "paused", catalog_ids

    # Some route-registration tests use non-callable database placeholders.
    # In production, initialize the table and restore schedules during startup.
    if callable(connect_db):
        ensure_schedule_table()
        # Preserve legacy schedules: before catalog selection existed, they ran
        # against every compatible enabled catalog. Materialize that scope once.
        with schedule_db() as conn:
            legacy = conn.execute(
                "SELECT id, operation FROM scheduled_tasks WHERE catalog_ids IS NULL OR catalog_ids = '' OR catalog_ids = '[]'"
            ).fetchall()
            for legacy_row in legacy:
                ids = [item["id"] for item in eligible_catalogs(legacy_row["operation"])]
                if ids:
                    conn.execute("UPDATE scheduled_tasks SET catalog_ids=? WHERE id=?",
                                 (json.dumps(ids), legacy_row["id"]))
            existing = conn.execute("SELECT * FROM scheduled_tasks WHERE status != 'cancelled'").fetchall()
        # Remove legacy interval-based jobs. Automatic execution is controlled only here.
        for legacy_job in ("photo_scan_job", "backup_verification_job"):
            try:
                scheduler.remove_job(legacy_job)
            except Exception:
                pass
        for row in existing:
            try:
                load_schedule(row)
            except Exception:
                app.logger.exception("No se pudo cargar la programación %s", row["id"])

    @app.route("/scheduler")
    def scheduler_page():
        return render_template("scheduler.html", active_page="scheduler")

    @app.route("/api/schedule-catalogs")
    def schedule_catalogs_api():
        operation = str(request.args.get("operation") or "integrity")
        if operation not in ALLOWED_OPERATIONS:
            return jsonify({"result": "error", "message": "Tipo de tarea no válido."}), 400
        return jsonify({"catalogs": [{"id": item["id"], "name": item["name"]} for item in eligible_catalogs(operation)]})

    @app.route("/api/schedules", methods=["GET", "POST"])
    def schedules_api():
        if request.method == "GET":
            with schedule_db() as conn:
                rows = conn.execute("SELECT * FROM scheduled_tasks ORDER BY id DESC").fetchall()
            return jsonify({"schedules": [serialize_schedule(row) for row in rows]})
        data = request.get_json(silent=True) or {}
        try:
            name, operation, days, time_of_day, status, catalog_ids = validate_payload(data)
            now = datetime.now().astimezone().isoformat()
            with schedule_db() as conn:
                cursor = conn.execute("""
                    INSERT INTO scheduled_tasks (name, operation, days_of_week, time_of_day, status, created_at, updated_at, catalog_ids)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (name, operation, days, time_of_day, status, now, now, json.dumps(catalog_ids)))
                row = conn.execute("SELECT * FROM scheduled_tasks WHERE id=?", (cursor.lastrowid,)).fetchone()
            load_schedule(row)
            return jsonify({"result": "saved", "schedule": serialize_schedule(row)}), 201
        except ValueError as exc:
            return jsonify({"result": "error", "message": str(exc)}), 400

    @app.route("/api/schedules/<int:schedule_id>", methods=["PUT"])
    def update_schedule_api(schedule_id):
        data = request.get_json(silent=True) or {}
        try:
            name, operation, days, time_of_day, status, catalog_ids = validate_payload(data)
            now = datetime.now().astimezone().isoformat()
            with schedule_db() as conn:
                cursor = conn.execute("""
                    UPDATE scheduled_tasks SET name=?, operation=?, days_of_week=?, time_of_day=?,
                        status=?, updated_at=?, catalog_ids=? WHERE id=? AND status != 'cancelled'
                """, (name, operation, days, time_of_day, status, now, json.dumps(catalog_ids), schedule_id))
                row = conn.execute("SELECT * FROM scheduled_tasks WHERE id=?", (schedule_id,)).fetchone()
            if not row or not cursor.rowcount:
                return jsonify({"result": "not_found", "message": "No existe esa programación activa."}), 404
            load_schedule(row)
            return jsonify({"result": "saved", "schedule": serialize_schedule(row)})
        except ValueError as exc:
            return jsonify({"result": "error", "message": str(exc)}), 400

    @app.route("/api/schedules/<int:schedule_id>/<action>", methods=["POST"])
    def schedule_action_api(schedule_id, action):
        if action not in ("pause", "resume", "cancel", "run-now"):
            return jsonify({"result": "error", "message": "Acción no válida."}), 400
        with schedule_db() as conn:
            row = conn.execute("SELECT * FROM scheduled_tasks WHERE id=?", (schedule_id,)).fetchone()
            if not row:
                return jsonify({"result": "not_found", "message": "No existe esa programación."}), 404
            if action == "run-now":
                if row["status"] == "cancelled":
                    return jsonify({"result": "error", "message": "La programación está cancelada."}), 409
                result = enqueue_schedule(schedule_id, force=True)
                if not result or result.get("result") != "queued":
                    return jsonify(result or {"result": "error", "message": "No se pudo encolar la tarea."}), 409
                return jsonify(result), 202
            if action == "pause":
                status = "paused"
            elif action == "resume":
                if row["status"] == "cancelled":
                    return jsonify({"result": "error", "message": "Una programación cancelada no se puede reactivar."}), 409
                status = "active"
            else:
                status = "cancelled"
            now = datetime.now().astimezone().isoformat()
            conn.execute("UPDATE scheduled_tasks SET status=?, updated_at=? WHERE id=?",
                         (status, now, schedule_id))
            updated = conn.execute("SELECT * FROM scheduled_tasks WHERE id=?", (schedule_id,)).fetchone()
        load_schedule(updated)
        return jsonify({"result": status, "schedule": serialize_schedule(updated)})
