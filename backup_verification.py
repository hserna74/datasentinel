"""Read-only verification of backup files against the stored CRC32 manifest."""
import logging
import os
import threading
from datetime import datetime

from backup import calculate_crc32
from database import connect_db
from operation_manifest import cache_is_valid, mark_file_state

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
        conn.execute("CREATE INDEX IF NOT EXISTS idx_backup_verification_issues_run ON backup_verification_issues(run_id)")


def _file_signature(path):
    """Return a stable metadata signature for detecting concurrent file changes."""
    stat = os.stat(path, follow_symlinks=True)
    return (
        stat.st_dev,
        stat.st_ino,
        stat.st_size,
        getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1_000_000_000)),
        getattr(stat, "st_ctime_ns", int(stat.st_ctime * 1_000_000_000)),
    )


def run_backup_verification(db_path, get_config_func, progress_callback=None,
                            selected_paths=None, excluded_paths=None, task_id=None,
                            task_manager=None):
    """Compare existing backup files to manifest CRCs without changing either file."""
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
        with connect_db(db_path) as conn:
            rows = conn.execute(
                "SELECT filepath, backup_path, crc32, size FROM backup_manifest ORDER BY filepath"
            ).fetchall()
            if selected_paths is not None:
                from filesystem_backup import _path_is_selected, list_filesystem_backup_relations
                relations = list_filesystem_backup_relations(db_path, enabled_only=True)
                def is_selected_source(filepath):
                    real_file = os.path.realpath(filepath)
                    for relation in relations:
                        relation_id = str(relation["id"])
                        chosen = selected_paths.get(relation_id, selected_paths.get(relation["id"], []))
                        excluded = (excluded_paths or {}).get(relation_id, (excluded_paths or {}).get(relation["id"], []))
                        source = os.path.realpath(relation["source_path"])
                        try:
                            if os.path.commonpath([source, real_file]) != source:
                                continue
                        except ValueError:
                            continue
                        rel = os.path.relpath(real_file, source).replace(os.sep, "/")
                        return _path_is_selected(rel, chosen, excluded)
                    return False
                rows = [row for row in rows if is_selected_source(row[0])]
            cursor = conn.execute(
                "INSERT INTO backup_verification_runs (start_time, status, total_count, detail) VALUES (?, 'RUNNING', ?, '')",
                (started, len(rows)),
            )
            run_id = cursor.lastrowid

        if task_id and task_manager is not None:
            task_manager.link_execution(task_id, "backup_verification", run_id)

        status = {
            "is_running": True, "step": "Verificando copias de seguridad",
            "processed": 0, "total": len(rows), "verified": 0, "missing": 0,
            "mismatched": 0, "errors": 0, "percent": 0,
            "last_run": started.isoformat(timespec="seconds"), "run_id": run_id,
        }
        verification_status.update(status)
        cancelled = False
        for filepath, backup_path, expected_crc, expected_size in rows:
            if verification_cancel_event.is_set():
                cancelled = True
                break
            actual_crc = None
            issue_status = None
            detail = None
            try:
                # Verification has its own persistent state: a successful backup does not
                # imply that its destination has been independently re-verified.
                cached = False
                if os.path.isfile(backup_path) and os.path.getsize(backup_path) == expected_size:
                    try:
                        cached = cache_is_valid(
                            db_path, "backup_verification", 0, backup_path, ""
                        )
                        if cached:
                            with connect_db(db_path) as conn:
                                cached_row = conn.execute(
                                    """SELECT source_crc, destination_crc
                                       FROM operation_file_state
                                       WHERE operation='backup_verification'
                                         AND relation_id=0 AND filepath=? AND destination_path=''""",
                                    (backup_path,),
                                ).fetchone()
                            cached = bool(
                                cached_row
                                and str(cached_row[0] or "").upper() == str(expected_crc or "").upper()
                                and str(cached_row[1] or "").upper() == str(expected_crc or "").upper()
                            )
                    except Exception:
                        logger.debug("No se pudo reutilizar la verificación de %s", backup_path, exc_info=True)
                        cached = False
                if not os.path.isfile(backup_path):
                    issue_status = "MISSING"
                    detail = "La copia no existe en la ruta registrada."
                elif cached:
                    actual_crc = str(expected_crc)
                elif os.path.getsize(backup_path) != expected_size:
                    issue_status = "CRC_MISMATCH"
                    detail = "El tamaño actual no coincide con el tamaño del manifiesto."
                    actual_crc = calculate_crc32(backup_path)
                else:
                    # Do not cache a CRC if the destination changes while it is
                    # being read. Otherwise mark_file_state() could record the
                    # post-read metadata beside a CRC calculated from old bytes.
                    before_signature = _file_signature(backup_path)
                    actual_crc = calculate_crc32(backup_path)
                    after_signature = _file_signature(backup_path)
                    if before_signature != after_signature:
                        issue_status = "ERROR"
                        detail = "El fichero cambió durante la verificación; se repetirá en la próxima ejecución."
                    elif actual_crc is None:
                        issue_status = "ERROR"
                        detail = "No se pudo leer el fichero para calcular el CRC32."
                    elif actual_crc.upper() != str(expected_crc).upper():
                        issue_status = "CRC_MISMATCH"
                        detail = "El CRC32 actual no coincide con el registrado."
                if issue_status is None:
                    mark_file_state(
                        db_path, "backup_verification", 0, backup_path, "",
                        state="completed", source_crc=str(expected_crc),
                        destination_crc=actual_crc, verified=True,
                    )
                else:
                    mark_file_state(
                        db_path, "backup_verification", 0, backup_path, "",
                        state="error", source_crc=str(expected_crc) if expected_crc is not None else None,
                        destination_crc=actual_crc, detail=detail,
                    )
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
            status["step"] = os.path.basename(backup_path)
            with connect_db(db_path) as conn:
                conn.execute("INSERT INTO backup_verification_issues (run_id, filepath, backup_path, status, expected_crc32, actual_crc32, detail) VALUES (?, ?, ?, ?, ?, ?, ?)", (run_id, filepath, backup_path, issue_status or "OK", expected_crc, actual_crc, detail))
                conn.execute("UPDATE backup_verification_runs SET verified_count = ?, missing_count = ?, mismatch_count = ?, error_count = ?, detail = ? WHERE id = ?", (status["verified"], status["missing"], status["mismatched"], status["errors"], "Verificación en curso", run_id))
            if task_id and task_manager is not None:
                task_manager.record_file_result(
                    task_id, str(filepath), issue_status or "OK",
                    detail=detail or ("Verificación correcta" if issue_status is None else str(detail)),
                )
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
