"""Read-only verification of backup files against the stored CRC32 manifest."""
import logging
import os
import threading
from datetime import datetime

from backup import calculate_crc32
from database import connect_db

logger = logging.getLogger(__name__)
verification_status = {
    "is_running": False, "step": "En reposo", "processed": 0, "total": 0,
    "verified": 0, "missing": 0, "mismatched": 0, "errors": 0, "percent": 0,
    "last_run": None, "run_id": None,
}
verification_lock = threading.Lock()
verification_cancel_event = threading.Event()


def ensure_verification_tables(db_path):
    with connect_db(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS backup_verification_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                start_time TIMESTAMP NOT NULL,
                end_time TIMESTAMP,
                status TEXT NOT NULL,
                total_count INTEGER DEFAULT 0,
                verified_count INTEGER DEFAULT 0,
                missing_count INTEGER DEFAULT 0,
                mismatch_count INTEGER DEFAULT 0,
                error_count INTEGER DEFAULT 0,
                detail TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS backup_verification_issues (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id INTEGER NOT NULL,
                filepath TEXT NOT NULL,
                backup_path TEXT,
                status TEXT NOT NULL,
                expected_crc32 TEXT,
                actual_crc32 TEXT,
                detail TEXT,
                checked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Additive migration for databases created by earlier DataSentinel versions.
        issue_columns = {row[1] for row in conn.execute("PRAGMA table_info(backup_verification_issues)").fetchall()}
        if "catalog_name" not in issue_columns:
            conn.execute("ALTER TABLE backup_verification_issues ADD COLUMN catalog_name TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_backup_verification_issues_run ON backup_verification_issues(run_id)")


def run_backup_verification(db_path, get_config_func, progress_callback=None, relation_ids=None):
    """Compare manifest CRCs read-only, optionally limited to enabled filesystem relations."""
    if not verification_lock.acquire(blocking=False):
        return {"result": "already_running"}
    started = datetime.now()
    run_id = None
    verification_cancel_event.clear()
    verification_status.update({"is_running": True, "step": "Preparando verificación", "processed": 0, "total": 0, "verified": 0, "missing": 0, "mismatched": 0, "errors": 0, "percent": 0})
    try:
        ensure_verification_tables(db_path)
        destination = get_config_func("backup_destination_dir") or "/media/backup"
        if not os.path.isdir(destination):
            # A missing mount must not be reported as thousands of deleted backups.
            raise FileNotFoundError(
                "No se puede acceder al destino del backup; comprueba que el volumen está montado."
            )
        selected_relations = None
        if relation_ids is not None:
            from filesystem_backup import list_filesystem_backup_relations
            if not isinstance(relation_ids, (list, tuple)) or not relation_ids:
                raise ValueError("Selecciona al menos una relación habilitada.")
            try:
                selected_ids = [int(value) for value in relation_ids]
            except (TypeError, ValueError):
                raise ValueError("La selección de relaciones no es válida.")
            if len(set(selected_ids)) != len(selected_ids):
                raise ValueError("La selección contiene relaciones repetidas.")
            enabled_relations = list_filesystem_backup_relations(db_path, enabled_only=True)
            relation_by_id = {relation["id"]: relation for relation in enabled_relations}
            if any(relation_id not in relation_by_id for relation_id in selected_ids):
                raise ValueError("La selección contiene relaciones desconocidas o deshabilitadas.")
            # Keep the order submitted by the HMI: relations are verified one by one.
            selected_relations = [relation_by_id[relation_id] for relation_id in selected_ids]
        with connect_db(db_path) as conn:
            manifest_rows = conn.execute(
                "SELECT filepath, backup_path, crc32, size FROM backup_manifest ORDER BY filepath"
            ).fetchall()
            if selected_relations is not None:
                def belongs_to_relation(row, relation):
                    try:
                        source_root = os.path.realpath(relation["source_path"])
                        destination_root = os.path.realpath(relation["destination_path"])
                        source_file = os.path.realpath(row[0])
                        backup_file = os.path.realpath(row[1])
                        return (
                            os.path.commonpath([source_root, source_file]) == source_root
                            and os.path.commonpath([destination_root, backup_file]) == destination_root
                        )
                    except (OSError, ValueError, TypeError):
                        return False
                rows = [
                    (relation["name"], row)
                    for relation in selected_relations
                    for row in manifest_rows
                    if belongs_to_relation(row, relation)
                ]
                selection_detail = "Relaciones (orden secuencial): " + ", ".join(
                    relation["name"] for relation in selected_relations
                )
            else:
                rows = [("Manifiesto", row) for row in manifest_rows]
                selection_detail = "Todas las entradas del manifiesto (modo heredado)."
            cursor = conn.execute(
                "INSERT INTO backup_verification_runs (start_time, status, total_count, detail) VALUES (?, 'RUNNING', ?, ?)",
                (started, len(rows), selection_detail),
            )
            run_id = cursor.lastrowid
        status = {
            "is_running": True, "step": "Verificando copias de seguridad",
            "processed": 0, "total": len(rows), "verified": 0, "missing": 0,
            "mismatched": 0, "errors": 0, "percent": 0,
            "last_run": started.isoformat(timespec="seconds"), "run_id": run_id,
        }
        verification_status.update(status)
        cancelled = False
        for relation_name, row in rows:
            filepath, backup_path, expected_crc, expected_size = row
            if verification_cancel_event.is_set():
                cancelled = True
                break
            actual_crc = None
            issue_status = None
            detail = None
            try:
                if not os.path.isfile(backup_path):
                    issue_status = "MISSING"
                    detail = "La copia no existe en la ruta registrada."
                elif os.path.getsize(backup_path) != expected_size:
                    issue_status = "CRC_MISMATCH"
                    detail = "El tamaño actual no coincide con el tamaño del manifiesto."
                    actual_crc = calculate_crc32(backup_path)
                else:
                    actual_crc = calculate_crc32(backup_path)
                    if actual_crc is None:
                        issue_status = "ERROR"
                        detail = "No se pudo leer el fichero para calcular el CRC32."
                    elif actual_crc.upper() != str(expected_crc).upper():
                        issue_status = "CRC_MISMATCH"
                        detail = "El CRC32 actual no coincide con el registrado."
                if issue_status is None:
                    status["verified"] += 1
                elif issue_status == "MISSING":
                    status["missing"] += 1
                elif issue_status == "CRC_MISMATCH":
                    status["mismatched"] += 1
                else:
                    status["errors"] += 1
            except OSError as exc:
                status["errors"] += 1
                issue_status = "ERROR"
                detail = str(exc)
            status["processed"] += 1
            status["percent"] = round(status["processed"] * 100 / len(rows)) if rows else 100
            status["step"] = f"{relation_name}: {os.path.basename(backup_path)}"
            issue_detail = f"[{relation_name}] {detail}" if detail else None
            with connect_db(db_path) as conn:
                conn.execute("INSERT INTO backup_verification_issues (run_id, filepath, backup_path, status, expected_crc32, actual_crc32, detail, catalog_name) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (run_id, filepath, backup_path, issue_status or "OK", expected_crc, actual_crc, issue_detail, relation_name))
                conn.execute("UPDATE backup_verification_runs SET verified_count = ?, missing_count = ?, mismatch_count = ?, error_count = ?, detail = ? WHERE id = ?", (status["verified"], status["missing"], status["mismatched"], status["errors"], f"Verificación en curso — {relation_name}", run_id))
            verification_status.update(status)
            if progress_callback:
                progress_callback(dict(status))
        if verification_cancel_event.is_set():
            cancelled = True
        ended = datetime.now()
        final_state = "CANCELLED" if cancelled else (
            "COMPLETED_WITH_ISSUES" if (
                status["missing"] or status["mismatched"] or status["errors"]
            ) else "COMPLETED"
        )
        with connect_db(db_path) as conn:
            conn.execute("""
                UPDATE backup_verification_runs
                SET end_time = ?, status = ?, verified_count = ?, missing_count = ?,
                    mismatch_count = ?, error_count = ?, detail = ?
                WHERE id = ?
            """, (ended, final_state, status["verified"], status["missing"],
                  status["mismatched"], status["errors"],
                  ("Verificación cancelada por el usuario." if cancelled else "Verificación de solo lectura; no se han modificado copias ni manifiesto."), run_id))
        status.update({"is_running": False, "step": final_state,
                       "last_run": ended.isoformat(timespec="seconds")})
        verification_status.update(status)
        logger.info("Verificación de backup #%s: correctas=%s ausentes=%s CRC_distinto=%s errores=%s",
                    run_id, status["verified"], status["missing"], status["mismatched"], status["errors"])
        return {"result": "completed", **status}
    except Exception as exc:
        logger.exception("No se pudo completar la verificación de backups")
        verification_status.update({"is_running": False, "step": str(exc), "errors": 1})
        if run_id is not None:
            with connect_db(db_path) as conn:
                conn.execute("UPDATE backup_verification_runs SET end_time = ?, status = 'ERROR', error_count = 1, detail = ? WHERE id = ?",
                             (datetime.now(), str(exc), run_id))
        return {"result": "error", "message": str(exc), **verification_status}
    finally:
        verification_lock.release()
