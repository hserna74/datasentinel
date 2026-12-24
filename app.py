import os
import sys
import sqlite3
import threading
import logging
import time
import csv
import json
import io
import shutil
from datetime import datetime, timedelta
from flask import Flask, render_template, jsonify, Response, send_file, request
from apscheduler.schedulers.background import BackgroundScheduler
from backup import calculate_crc32
from settings import get_ui_language, is_read_only_mode
from file_validation import is_image_corrupt, is_video_corrupt, is_audio_corrupt, AUDIO_EXTENSIONS
from notifications import send_webhook_notification
from logging_setup import configure_logging, set_debug_mode, LOG_PATH
from email_notifications import build_backup_email_summary, send_email_notification
from events import emit_event, query_events, ensure_events_table
from database import connect_db, configure_database
from operation_manifest import cache_is_valid, mark_file_state
from build_info import get_build_info


configure_logging()
logger = logging.getLogger(__name__)


app = Flask(__name__)

@app.context_processor
def inject_ui_language():
    return {"ui_language": get_ui_language(), "build_info": get_build_info(),
            "app_timezone": os.environ.get("TZ", "Europe/Madrid")}

DB_PATH = "/data/datasentinel.db"



def _configured_catalog_relations(enabled_only=True):
    """Return catalog definitions persisted by the catalog configuration UI."""
    from filesystem_backup import list_filesystem_backup_relations
    return list_filesystem_backup_relations(DB_PATH, enabled_only=enabled_only)


def _configured_source_roots():
    """Return configured active catalogs with a non-empty source path."""
    return [relation for relation in _configured_catalog_relations(enabled_only=True)
            if str(relation.get("source_path") or "").strip()]

# Estado global en vivo del proceso actual
current_status = {
    "is_running": False,
    "step": "En reposo",
    "current_file": "",
    "scanned": 0,
    "total_estimated": 0,
    "start_time": None
}

# Estado independiente para mostrar el progreso de la copia de seguridad
backup_status = {
    "is_running": False,
    "step": "Backup en reposo",
    "current_file": "",
    "processed": 0,
    "total": 0,
    "copied": 0,
    "skipped": 0,
    "errors": 0,
    "percent": 0
}

# Bandera de control para la cancelación del análisis
cancel_scan_flag = threading.Event()
backup_cancel_flag = threading.Event()
backup_lock = threading.Lock()

def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    configure_database(DB_PATH)
    conn = connect_db(DB_PATH)
    # Schema bootstrap is additive and non-destructive. A deployment that starts
    # with a new SQLite file gets a clean schema; startup must never drop legacy
    # tables or delete configuration values as a side effect.
    c = conn.cursor()
    
    # Tabla genérica para el inventario de archivos
    c.execute('''CREATE TABLE IF NOT EXISTS files 
                 (filepath TEXT PRIMARY KEY, 
                  status TEXT, 
                  error TEXT, 
                  mtime REAL, 
                  size INTEGER, 
                  last_scan_id INTEGER,
                  last_checked TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                  crc32 TEXT)''')
    
    # Tabla para el historial de ejecuciones
    c.execute('''CREATE TABLE IF NOT EXISTS scans 
                 (id INTEGER PRIMARY KEY AUTOINCREMENT, 
                  start_time TIMESTAMP, 
                  end_time TIMESTAMP, 
                  total_scanned INTEGER, 
                  corrupt_count INTEGER, 
                  missing_count INTEGER,
                  status TEXT,
                  backup_count INTEGER DEFAULT 0,
                  duration_seconds REAL DEFAULT 0)''')

    c.execute('''CREATE TABLE IF NOT EXISTS backup_manifest
                 (filepath TEXT PRIMARY KEY,
                  backup_path TEXT NOT NULL,
                  crc32 TEXT NOT NULL,
                  size INTEGER NOT NULL,
                  verified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
    c.execute('''CREATE TABLE IF NOT EXISTS backup_runs
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  start_time TIMESTAMP NOT NULL,
                  end_time TIMESTAMP,
                  status TEXT NOT NULL,
                  copied_count INTEGER DEFAULT 0,
                  skipped_count INTEGER DEFAULT 0,
                  error_count INTEGER DEFAULT 0,
                  detail TEXT)''')

    # Historial permanente de incidencias por ejecución.
    # No depende del estado actual de cada archivo en la tabla files.
    c.execute('''CREATE TABLE IF NOT EXISTS scan_issues
                 (scan_id INTEGER NOT NULL,
                  filepath TEXT NOT NULL,
                  status TEXT NOT NULL,
                  error TEXT,
                  last_checked TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                  PRIMARY KEY (scan_id, filepath))''')

    c.execute('''CREATE TABLE IF NOT EXISTS file_actions
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  action TEXT NOT NULL,
                  original_path TEXT NOT NULL,
                  resulting_path TEXT,
                  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                  detail TEXT)''')

    # Historial persistente de eventos estructurados para el visor de actividad.
    c.execute('''CREATE TABLE IF NOT EXISTS events
                 (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, priority TEXT NOT NULL,
                  category TEXT NOT NULL, message TEXT NOT NULL, task_id TEXT, details TEXT)''')
    c.execute("CREATE INDEX IF NOT EXISTS idx_events_timestamp ON events(timestamp DESC)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_events_priority ON events(priority)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_events_category ON events(category)")

    # Tabla para la configuración global
    c.execute('''CREATE TABLE IF NOT EXISTS config 
                 (key TEXT PRIMARY KEY, value TEXT)''')

    # Valores por defecto de configuración
    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('webhook_url', '')")
    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('exclude_folders', '@eaDir,#recycle,@tmp,_cuarentena')")
    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('exclude_file_extensions', '')")
    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('debug_mode', 'false')")

    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('backup_enabled', 'false')")
    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('backup_destination_dir', '/media/backup')")
    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('integrity_validity_hours', '1440')")
    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('crc_refresh_max_per_hour', '100')")

    debug_row = c.execute("SELECT value FROM config WHERE key = 'debug_mode'").fetchone()
    set_debug_mode(bool(debug_row and str(debug_row[0]).lower() == 'true'))
    conn.commit()
    conn.close()

def cleanup_orphaned_scans():
    """Marca como INTERRUMPIDO cualquier escaneo que se haya quedado colgado por un reinicio."""
    init_db()
    conn = connect_db(DB_PATH)
    c = conn.cursor()
    c.execute("UPDATE scans SET status = 'INTERRUMPIDO', end_time = ? WHERE status = 'EN_PROCESO'", (datetime.now(),))
    conn.commit()
    conn.close()

def get_config(key):
    """Read one configuration value without repeating the schema bootstrap."""
    with connect_db(DB_PATH) as conn:
        row = conn.execute(
            "SELECT value FROM config WHERE key = ?", (key,)
        ).fetchone()
    return row[0] if row else ""

def scan_photos(library="photos", selected_paths=None, excluded_paths=None, task_id=None, force_crc_recalculation=False):
    global current_status, backup_status
    library = library if library in ("photos", "videos", "all") else "photos"
    if current_status["is_running"] or backup_status.get("is_running"):
        logger.warning("Scan request ignored because a scan is already running")
        return

    logger.info("Iniciando análisis de la fototeca y comprobación de integridad.")

    init_db()
    cancel_scan_flag.clear()
    backup_cancel_flag.clear()
    start_time = datetime.now()
    
    conn = connect_db(DB_PATH)
    c = conn.cursor()
    c.execute("INSERT INTO scans (start_time, total_scanned, corrupt_count, missing_count, status) VALUES (?, 0, 0, 0, 'EN_PROCESO')", (start_time,))
    scan_id = c.lastrowid
    conn.commit()
    if task_id and "task_manager" in globals():
        task_manager.link_execution(task_id, "scan", scan_id)
    emit_event(DB_PATH, "INFO", "scanner", "Escaneo iniciado" if get_ui_language() == "es" else "Scan started", task_id=scan_id, details={"started_at": start_time.isoformat()})

    current_status = {
        "is_running": True,
        "step": "Buscando archivos...",
        "current_file": "",
        "scanned": 0,
        "total_estimated": 0,
        "start_time": start_time.strftime('%H:%M:%S')
    }

    exclude_list = [f.strip() for f in get_config('exclude_folders').split(',') if f.strip()]
    excluded_file_extensions = {
        (value.strip().lower() if value.strip().startswith('.') else '.' + value.strip().lower())
        for value in get_config('exclude_file_extensions').replace(';', ',').split(',')
        if value.strip()
    }
    image_extensions = ('.jpg', '.jpeg', '.png', '.webp', '.tiff', '.bmp', '.cr2', '.nef', '.arw', '.dng', '.heic', '.heif')
    video_extensions = ('.mp4', '.mov', '.mkv', '.avi', '.m4v', '.mts', '.m2ts', '.3gp', '.webm')
    audio_extensions = tuple(sorted(AUDIO_EXTENSIONS))
    scan_roots = []
    selected_paths = selected_paths if isinstance(selected_paths, dict) else None
    excluded_paths = excluded_paths if isinstance(excluded_paths, dict) else {}
    configured_roots = _configured_source_roots()
    if not configured_roots:
        logger.warning("No hay catálogos activos con rutas de origen configuradas; se omite el escaneo.")
    for relation in configured_roots:
        source_path = relation["source_path"]
        if library in ("photos", "all"):
            scan_roots.append((relation, source_path, image_extensions))
        if library in ("videos", "all"):
            scan_roots.append((relation, source_path, video_extensions))
        if library in ("audio", "all"):
            scan_roots.append((relation, source_path, audio_extensions))
    files_to_scan = []

    def selected_for_relation(relation_id):
        key = str(relation_id)
        chosen = (selected_paths or {}).get(key, (selected_paths or {}).get(relation_id, []))
        excluded = excluded_paths.get(key, excluded_paths.get(relation_id, []))
        return chosen, excluded

    def is_selected_path(relation_id, full_path, source_root):
        if selected_paths is None:
            return True
        chosen, excluded = selected_for_relation(relation_id)
        rel = os.path.relpath(full_path, source_root).replace(os.sep, "/")
        best_depth, state = -1, False
        for entries, selected_state in ((chosen, True), (excluded, False)):
            for entry in entries:
                base = str(entry.get("path", "")).strip("/")
                is_catalog_root = base == "" and entry.get("type") == "directory"
                matches = is_catalog_root or (
                    bool(base) and (
                        rel == base
                        or (entry.get("type") == "directory" and rel.startswith(base + "/"))
                    )
                )
                if matches:
                    depth = 0 if is_catalog_root else base.count("/") + 1
                    if depth > best_depth or (depth == best_depth and not selected_state):
                        best_depth, state = depth, selected_state
        return state

    for relation, scan_root, valid_extensions in scan_roots:
        if not os.path.isdir(scan_root):
            logger.warning("Directorio de biblioteca no accesible: %s", scan_root)
            continue
        for root, dirs, files in os.walk(scan_root):
            if cancel_scan_flag.is_set():
                break
            dirs[:] = [d for d in dirs if d not in exclude_list and not any(ex in os.path.join(root, d) for ex in exclude_list)]
            for file in files:
                if (file.lower().endswith(valid_extensions)
                        and os.path.splitext(file)[1].lower() not in excluded_file_extensions):
                    candidate = os.path.join(root, file)
                    if is_selected_path(relation["id"], candidate, scan_root):
                        files_to_scan.append(candidate)

    if cancel_scan_flag.is_set():
        end_time = datetime.now()
        c.execute("UPDATE scans SET end_time = ?, duration_seconds = ?, status = 'INTERRUMPIDO' WHERE id = ?", (end_time, (end_time - start_time).total_seconds(), scan_id))
        conn.commit()
        conn.close()
        emit_event(DB_PATH, "WARNING", "scanner", "Escaneo cancelado por el usuario" if get_ui_language() == "es" else "Scan cancelled by user", task_id=scan_id, details={"scanned": 0})
        current_status = {
            "is_running": False,
            "step": "Análisis interrumpido por el usuario",
            "current_file": "",
            "scanned": 0,
            "total_estimated": 0,
            "start_time": None
        }
        return

    # Inventory pass: register newly discovered paths without reading contents or CRC.
    # Newly inserted records are PENDING and are validated in the loop below.
    for discovered_path in files_to_scan:
        if cancel_scan_flag.is_set():
            break
        try:
            discovered_stat = os.stat(discovered_path)
        except OSError:
            continue
        c.execute(
            """INSERT OR IGNORE INTO files
               (filepath, status, error, mtime, size, last_scan_id, crc32)
               VALUES (?, 'PENDING', 'Pendiente de primera validación', ?, ?, NULL, NULL)""",
            (discovered_path, discovered_stat.st_mtime, discovered_stat.st_size),
        )
    conn.commit()

    current_status["total_estimated"] = len(files_to_scan)
    logger.info("Inventario completado: %s archivos encontrados para comprobar.", len(files_to_scan))
    current_status["step"] = "Verificando archivos multimedia..."

    try:
        integrity_validity_hours = max(1, min(8760, int(get_config("integrity_validity_hours") or "1440")))
    except (TypeError, ValueError):
        integrity_validity_hours = 1440
    integrity_cache_ttl_seconds = integrity_validity_hours * 60 * 60

    scanned_count = 0
    corrupt_in_this_scan = 0
    existing_paths = set()

    # 1. Escaneo y verificación
    for full_path in files_to_scan:
        if cancel_scan_flag.is_set():
            break

        existing_paths.add(full_path)
        scanned_count += 1
        current_status["scanned"] = scanned_count
        current_status["current_file"] = os.path.basename(full_path)

        try:
            stat = os.stat(full_path)
            current_mtime = stat.st_mtime
            current_size = stat.st_size
        except OSError:
            continue

        c.execute("SELECT mtime, size, status, crc32 FROM files WHERE filepath = ?", (full_path,))
        row = c.fetchone()
        extension = os.path.splitext(full_path)[1].lower()
        previous_crc = row[3] if row else None
        # Every explicit integrity run calculates the on-disk CRC32; do not
        # trust metadata or a recent validation cache for this operation.
        current_crc = calculate_crc32(full_path)
        crc_changed = bool(previous_crc and current_crc and previous_crc != current_crc)
        validation_corrupt, validation_error = False, None
        if not current_crc:
            validation_corrupt = True
            validation_error = "No se pudo calcular el CRC32 del archivo"
        elif extension in video_extensions:
            validation_corrupt, validation_error = is_video_corrupt(full_path)
        elif extension in AUDIO_EXTENSIONS:
            validation_corrupt, validation_error = is_audio_corrupt(full_path)
        else:
            validation_corrupt, validation_error = is_image_corrupt(full_path)

        # A changed CRC is always reported as an incident, even in forced mode.
        # Forced mode only accepts the current CRC as the new stored reference;
        # it must not erase evidence that the file changed during this run.
        errors = []
        if crc_changed:
            errors.append(f"CRC32 no coincide: esperado {previous_crc}, actual {current_crc}")
        if validation_error:
            errors.append(validation_error)
        corrupt = not current_crc or crc_changed or validation_corrupt
        error = "; ".join(errors) if errors else None

        status = "CORRUPT" if corrupt else "OK"
        if corrupt:
            corrupt_in_this_scan += 1
            logger.warning("Archivo dañado o con CRC32 distinto: %s — %s", full_path, error or "fallo de validación")
        # Without force, keep the old reference when the calculated CRC differs
        # so the discrepancy can be investigated. Forced mode accepts the new
        # reference. A missing/failed calculation never overwrites a known CRC.
        saved_crc = (
            current_crc if current_crc and (force_crc_recalculation or not previous_crc or not crc_changed)
            else previous_crc
        )
        c.execute('''INSERT OR REPLACE INTO files
                     (filepath, status, error, mtime, size, last_scan_id, last_checked, crc32)
                     VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?)''',
                  (full_path, status, error or "OK", current_mtime, current_size, scan_id, saved_crc))
        mark_file_state(
            DB_PATH, "integrity", 0, full_path, "",
            state="completed" if status == "OK" else "invalid",
            source_crc=current_crc, detail=error,
            verified=(status == "OK"),
        )
        
        if scanned_count % 100 == 0 or scanned_count == len(files_to_scan):
            logger.info("Progreso de comprobación: %s/%s archivos (%.1f%%).", scanned_count, len(files_to_scan), scanned_count * 100 / len(files_to_scan) if files_to_scan else 100)
        if scanned_count % 10 == 0:
            conn.commit()
        time.sleep(0.002)

    end_time = datetime.now()

    if cancel_scan_flag.is_set():
        c.execute('''UPDATE scans 
                     SET end_time = ?, total_scanned = ?, corrupt_count = ?, duration_seconds = ?, status = 'INTERRUMPIDO' 
                     WHERE id = ?''', (end_time, scanned_count, corrupt_in_this_scan, (end_time - start_time).total_seconds(), scan_id))
        conn.commit()
        conn.close()
        emit_event(DB_PATH, "WARNING", "scanner", "Escaneo cancelado por el usuario" if get_ui_language() == "es" else "Scan cancelled by user", task_id=scan_id, details={"scanned": scanned_count})
        current_status = {
            "is_running": False,
            "step": "Análisis interrumpido por el usuario",
            "current_file": "",
            "scanned": scanned_count,
            "total_estimated": len(files_to_scan),
            "start_time": None
        }
        return

    # 2. Comprobar desaparecidos pendientes. Se mantienen activos en cada
    # escaneo hasta que el usuario confirme su resolución desde la interfaz.
    current_status["step"] = "Verificando archivos desaparecidos..."
    resolved_statuses = ('MISSING_DELETED', 'MISSING_IGNORED', 'QUARANTINED')
    placeholders = ','.join('?' for _ in resolved_statuses)
    c.execute(f"SELECT filepath FROM files WHERE status NOT IN ({placeholders})", resolved_statuses)
    db_paths = [r[0] for r in c.fetchall()]
    scan_root_specs = [(os.path.realpath(root), extensions, relation, root)
                       for relation, root, extensions in scan_roots]
    db_paths = [path for path in db_paths if any(
        os.path.commonpath([real_root, os.path.realpath(path)]) == real_root
        and path.lower().endswith(extensions)
        and is_selected_path(relation["id"], path, original_root)
        for real_root, extensions, relation, original_root in scan_root_specs
    )]

    for db_path in db_paths:
        if cancel_scan_flag.is_set():
            break
        if db_path not in existing_paths and not os.path.exists(db_path):
            c.execute("UPDATE files SET status = 'MISSING', error = 'Archivo no encontrado en disco; requiere confirmación manual', last_scan_id = ?, last_checked = CURRENT_TIMESTAMP WHERE filepath = ?",
                      (scan_id, db_path))

    # Snapshot de incidencias de esta ejecución antes de que otros análisis
    # puedan cambiar el estado o last_scan_id de las fotos.
    c.execute("""
        INSERT OR REPLACE INTO scan_issues
            (scan_id, filepath, status, error, last_checked)
        SELECT ?, filepath, status, error, CURRENT_TIMESTAMP
        FROM files
        WHERE last_scan_id = ?
    """, (scan_id, scan_id))

    if cancel_scan_flag.is_set():
        end_time = datetime.now()
        c.execute("UPDATE scans SET end_time = ?, total_scanned = ?, duration_seconds = ?, status = 'INTERRUMPIDO' WHERE id = ?",
                  (end_time, scanned_count, (end_time - start_time).total_seconds(), scan_id))
        conn.commit()
        conn.close()
        emit_event(DB_PATH, "WARNING", "scanner", "Escaneo cancelado por el usuario" if get_ui_language() == "es" else "Scan cancelled by user", task_id=scan_id, details={"scanned": scanned_count})
        current_status = {"is_running": False, "step": "Análisis interrumpido por el usuario",
                          "current_file": "", "scanned": scanned_count,
                          "total_estimated": len(files_to_scan), "start_time": None}
        return

    # Cuenta todos los desaparecidos aún pendientes, no solo los nuevos.
    c.execute("SELECT COUNT(*) FROM files WHERE status = 'MISSING'")
    missing_count = c.fetchone()[0]

    logger.info("Comprobación de integridad finalizada: revisados=%s, dañados=%s, ausentes=%s.", scanned_count, corrupt_in_this_scan, missing_count)
    scan_priority = "WARNING" if corrupt_in_this_scan or missing_count else "INFO"
    scan_message = (("Escaneo finalizado: {scanned} archivos revisados, {corrupt} dañados y {missing} ausentes" if get_ui_language() == "es" else "Scan completed: {scanned} files checked, {corrupt} corrupt and {missing} missing").format(scanned=scanned_count, corrupt=corrupt_in_this_scan, missing=missing_count))
    emit_event(DB_PATH, scan_priority, "integrity", scan_message, task_id=scan_id, details={"scanned": scanned_count, "corrupt": corrupt_in_this_scan, "missing": missing_count})

    # Actualizar estado finalizado del escaneo
    c.execute('''UPDATE scans 
                 SET end_time = ?, total_scanned = ?, corrupt_count = ?, missing_count = ?, status = 'COMPLETADO' 
                 WHERE id = ?''', (end_time, scanned_count, corrupt_in_this_scan, missing_count, scan_id))
    conn.commit()
    conn.close() # Cierre limpio y único de la conexión de base de datos

    if corrupt_in_this_scan > 0 or missing_count > 0:
        send_webhook_notification(scan_id, corrupt_in_this_scan, missing_count, get_config)

    end_time = datetime.now()
    duration_seconds = (end_time - start_time).total_seconds()
    history_conn = connect_db(DB_PATH)
    history_conn.execute(
        "UPDATE scans SET duration_seconds = ? WHERE id = ?",
        (duration_seconds, scan_id),
    )
    history_conn.commit()
    history_conn.close()

    current_status = {
        "is_running": False,
        "step": "En reposo (Última ejecución finalizada)",
        "current_file": "",
        "scanned": scanned_count,
        "total_estimated": scanned_count,
        "start_time": None
    }

    logger.info(
        "Scan #%s completed: scanned=%s corrupt=%s missing=%s duration_seconds=%.1f",
        scan_id, scanned_count, corrupt_in_this_scan, missing_count, duration_seconds
    )
    email_body = (
        f"Escaneo #{scan_id}: COMPLETADO\n"
        f"Archivos revisados: {scanned_count}\n"
        f"Archivos corruptos: {corrupt_in_this_scan}\n"
        f"Archivos desaparecidos pendientes: {missing_count}\n"
        f"Duración: {duration_seconds:.1f} segundos"
    )
    send_email_notification(
        f"DataSentinel — resumen del escaneo #{scan_id}",
        email_body,
        has_issues=bool(corrupt_in_this_scan or missing_count),
    )

_pending_catalog_refresh_ids = set()


def _enqueue_discovered_catalog_files(files=None, relation_ids=None):
    """Queue per-file CRC refreshes and record individual dynamic detections."""
    requested_files = {}
    for item in files or []:
        filepath, relation_id = item.get("filepath"), item.get("relation_id")
        if filepath and relation_id is not None:
            requested_files[(int(relation_id), str(filepath))] = item
    requested_ids = {int(value) for value in (relation_ids or []) if value is not None}
    if requested_ids:
        with connect_db(DB_PATH) as conn:
            placeholders = ",".join("?" for _ in requested_ids)
            rows = conn.execute(
                f"""SELECT relation_id, filepath FROM operation_file_state
                    WHERE operation='integrity' AND destination_path=''
                      AND state='pending' AND relation_id IN ({placeholders})""",
                tuple(sorted(requested_ids)),
            ).fetchall()
        for row in rows:
            requested_files[(int(row[0]), str(row[1]))] = {
                "relation_id": int(row[0]), "filepath": str(row[1])
            }
    if not requested_files:
        return
    relations = {int(item["id"]): item for item in _configured_source_roots()}
    for (relation_id, filepath), item in sorted(requested_files.items()):
        relation = relations.get(relation_id)
        if not relation:
            continue
        dynamic_event = bool(item.get("dynamic_event"))
        event_type = str(item.get("dynamic_event_type") or "modified").lower()
        if event_type not in {"created", "modified"}:
            event_type = "modified"
        idempotency_key = f"file:{relation_id}:{filepath}"
        if dynamic_event:
            # New filesystem signatures must enqueue a fresh refresh even if an
            # earlier version of this path is still queued or being processed.
            try:
                current_stat = os.stat(filepath)
                idempotency_key = "dynamic:{}:{}:{}:{}:{}:{}".format(
                    relation_id, filepath, current_stat.st_size,
                    getattr(current_stat, "st_mtime_ns", int(current_stat.st_mtime * 1e9)),
                    getattr(current_stat, "st_ctime_ns", int(current_stat.st_ctime * 1e9)),
                    getattr(current_stat, "st_ino", 0),
                )
            except OSError:
                continue
            # Invalidate the previous checksum immediately, before the queued
            # worker gets CPU time, so no other operation can reuse a stale CRC.
            try:
                from operation_manifest import mark_file_state
                mark_file_state(DB_PATH, "integrity", relation_id, filepath, "",
                                state="pending", detail="Cambio detectado; CRC pendiente",
                                clear_source_crc=True)
                with connect_db(DB_PATH) as conn:
                    conn.execute(
                        """UPDATE files SET crc32=NULL, status='PENDING',
                                  error='Cambio detectado; CRC pendiente'
                           WHERE filepath=?""",
                        (filepath,),
                    )
            except Exception:
                logger.exception("No se pudo invalidar el CRC anterior de %s", filepath)
            action = "creación" if event_type == "created" else "modificación"
            message = (f'Detectada {action} del fichero "{filepath}" '
                       f'del catálogo "{relation["name"]}".')
            logger.info("%s", message)
            emit_event(DB_PATH, "INFO", "catalog_monitoring", message, details={
                "event_type": event_type, "relation_id": relation_id,
                "catalog_name": relation["name"], "filepath": filepath,
            })
        task_manager.submit(
            "catalog_file_refresh",
            f"Refrescando fichero: {os.path.basename(filepath)}",
            catalog_name=relation["name"],
            payload={"relation_id": relation_id, "catalog_name": relation["name"],
                     "filepath": filepath,
                     "repair_photo_metadata": bool(item.get("repair_photo_metadata")),
                     "dynamic_event": dynamic_event,
                     "dynamic_event_type": event_type},
            idempotency_key=idempotency_key,
        )


def reconcile_media_catalog_registry():
    """Register new media paths and enqueue per-file repairs for missing mtime.

    Existing rows are preserved unless their filesystem metadata is missing or
    stale. Each file needing a metadata/CRC refresh receives its own queue task.
    """
    init_db()
    exclude_list = {
        value.strip() for value in get_config("exclude_folders").split(",")
        if value.strip()
    }
    excluded_extensions = {
        (value.strip().lower() if value.strip().startswith(".") else "." + value.strip().lower())
        for value in get_config("exclude_file_extensions").replace(";", ",").split(",")
        if value.strip()
    }
    image_extensions = (
        ".jpg", ".jpeg", ".png", ".webp", ".tiff", ".bmp", ".cr2",
        ".nef", ".arw", ".dng", ".heic", ".heif"
    )
    video_extensions = (
        ".mp4", ".mov", ".mkv", ".avi", ".m4v", ".mts", ".m2ts", ".3gp", ".webm"
    )
    audio_extensions = tuple(sorted(AUDIO_EXTENSIONS))
    roots = [(relation["source_path"], image_extensions + video_extensions + audio_extensions, relation)
             for relation in _configured_source_roots()]
    discovered = inserted = errors = 0
    metadata_repairs = []
    # Reuse the same filesystem walk for media registration and the broader
    # filesystem catalog registry, avoiding a second full traversal per catalog.
    catalog_inventory = {}
    conn = connect_db(DB_PATH)
    try:
        for scan_root, valid_extensions, relation in roots:
            if not os.path.isdir(scan_root):
                logger.warning("No se puede reconciliar el catálogo multimedia: ruta no accesible: %s", scan_root)
                continue
            inventory = catalog_inventory.setdefault(int(relation["id"]), [])
            for root, dirs, files in os.walk(scan_root):
                dirs[:] = sorted(
                    directory for directory in dirs
                    if directory not in exclude_list
                    and not os.path.islink(os.path.join(root, directory))
                )
                for filename in sorted(files):
                    extension = os.path.splitext(filename)[1].lower()
                    if extension in excluded_extensions:
                        continue
                    filepath = os.path.join(root, filename)
                    try:
                        stat = os.stat(filepath)
                    except OSError:
                        if extension in valid_extensions:
                            errors += 1
                        continue
                    inventory.append((filepath, stat))
                    if extension not in valid_extensions:
                        continue
                    discovered += 1
                    cursor = conn.execute(
                        """INSERT OR IGNORE INTO files
                           (filepath, status, error, mtime, size, last_scan_id, crc32)
                           VALUES (?, 'PENDING', 'Pendiente de primera validación', ?, ?, NULL, NULL)""",
                        (filepath, stat.st_mtime, stat.st_size),
                    )
                    inserted += max(0, cursor.rowcount)
                    if cursor.rowcount == 0:
                        existing = conn.execute(
                            "SELECT mtime, size FROM files WHERE filepath = ?",
                            (filepath,),
                        ).fetchone()
                        if existing and (
                            existing[0] is None
                            or existing[0] != stat.st_mtime
                            or existing[1] != stat.st_size
                        ):
                            # Queue a dedicated task for every existing file
                            # whose filesystem metadata needs to be repaired.
                            conn.execute(
                                """UPDATE files
                                   SET mtime = ?, size = ?, status = 'PENDING',
                                       error = 'Metadatos actualizados; CRC pendiente de regeneración',
                                       crc32 = NULL
                                   WHERE filepath = ?""",
                                (stat.st_mtime, stat.st_size, filepath),
                            )
                            metadata_repairs.append({
                                "catalog_name": relation["name"],
                                "filepath": filepath,
                                "relation_id": relation["id"],
                                "repair_photo_metadata": True,
                            })
        conn.commit()
    finally:
        conn.close()

    registry = {"discovered": 0, "already_registered": 0, "inserted": 0}
    try:
        from filesystem_backup import reconcile_catalog_file_registry
        registry = reconcile_catalog_file_registry(DB_PATH, inventory_by_relation=catalog_inventory)
    except Exception:
        errors += 1
        logger.exception("No se pudo reconciliar el registro de catálogos de filesystem")

    # The registry stores pending CRC work, but each queue item names one file.
    pending_files = []
    try:
        with connect_db(DB_PATH) as pending_conn:
            pending_files = [
                {"relation_id": int(row[0]), "filepath": str(row[1])}
                for row in pending_conn.execute(
                    """SELECT relation_id, filepath FROM operation_file_state
                       WHERE operation='integrity' AND destination_path=''
                         AND state='pending'"""
                ).fetchall()
            ]
    except Exception:
        errors += 1
        logger.exception("No se pudieron consultar los CRC pendientes por fichero")

    pending_files.extend(metadata_repairs)
    if "task_manager" in globals() and "catalog_file_refresh" in task_manager._handlers:
        _enqueue_discovered_catalog_files(files=pending_files)
    else:
        _pending_catalog_refresh_ids.update(
            (int(item["relation_id"]), str(item["filepath"]),
             bool(item.get("repair_photo_metadata")))
            for item in pending_files
        )

    registry_summary = {key: value for key, value in registry.items() if key != "new_files"}
    summary = {
        "discovered_media": discovered,
        "inserted_media": inserted,
        "metadata_repairs_queued": len(metadata_repairs),
        "already_registered_media": max(0, discovered - inserted),
        "filesystem_registry": registry_summary,
        "errors": errors,
    }
    message = (
        "Sincronización del catálogo multimedia completada: "
        f"{discovered} archivos encontrados, {inserted} nuevos registrados, "
        f"{max(0, discovered - inserted)} ya registrados y {errors} errores."
    )
    logger.info(message)
    emit_event(
        DB_PATH, "WARNING" if errors else "INFO", "catalog",
        message, details=summary,
    )
    return summary


def _catalog_reconciliation_interval_minutes():
    """Return the catalog refresh interval in minutes, migrating legacy hour settings."""
    try:
        configured = get_config("catalog_reconcile_interval_minutes")
        if configured:
            value = int(configured)
        else:
            legacy_hours = get_config("catalog_reconcile_interval_hours")
            if legacy_hours:
                value = int(legacy_hours) * 60
            else:
                value = int(os.getenv("DATASENTINEL_CATALOG_RECONCILE_INTERVAL_MINUTES", "60"))
        return max(1, min(525600, value))
    except (TypeError, ValueError):
        return 60


def _schedule_periodic_crc_refreshes():
    """Enqueue a bounded batch of CRC refreshes whose persisted due time has arrived."""
    from crc_refresh_scheduler import schedule_due_crc_refreshes
    try:
        summary = schedule_due_crc_refreshes(DB_PATH, task_manager)
        if summary.get("enqueued"):
            logger.info(
                "Planificación periódica CRC: %s tareas encoladas; %s pendientes vencidas; "
                "límite horario=%s.",
                summary["enqueued"], summary["due_remaining"], summary["max_per_hour"],
            )
        return summary
    except Exception:
        logger.exception("No se pudo ejecutar la planificación periódica de CRC.")
        raise


# Inicializar la base de datos y las tablas de verificación antes de registrar rutas.
init_db()
from backup_verification import ensure_verification_tables
ensure_verification_tables(DB_PATH)
cleanup_orphaned_scans()

# Programador: las tareas se cargan desde SQLite al registrar las rutas.
scheduler = BackgroundScheduler(daemon=True)
scheduler.add_job(
    reconcile_media_catalog_registry,
    trigger="interval",
    minutes=_catalog_reconciliation_interval_minutes(),
    id="periodic_catalog_reconciliation",
    name="Sincronización periódica de catálogos",
    replace_existing=True,
    max_instances=1,
    coalesce=True,
)
scheduler.add_job(
    _schedule_periodic_crc_refreshes,
    trigger="interval",
    hours=1,
    id="periodic_crc_refresh",
    name="Regeneración periódica y distribuida de CRC",
    replace_existing=True,
    max_instances=1,
    coalesce=True,
)
_audit_days = int(os.getenv("DATASENTINEL_AUDIT_DAYS", "7") or 0)
if _audit_days > 0:
    def _periodic_backup_audit():
        from filesystem_backup import audit_backup_integrity
        audit_backup_integrity(DB_PATH)

    scheduler.add_job(_periodic_backup_audit, "interval", days=_audit_days,
                      id="periodic_backup_audit", max_instances=1, coalesce=True)
scheduler.start()

# ENDPOINTS API Y FUNCIONALIDADES
def get_verified_backup(filepath):
    """Devuelve (backup_path, crc32, None) solo si la copia existe y pasa todas las validaciones."""
    conn = connect_db(DB_PATH)
    try:
        manifest = conn.execute(
            "SELECT backup_path, crc32, size FROM backup_manifest WHERE filepath = ?",
            (filepath,)
        ).fetchone()
    finally:
        conn.close()
    if not manifest:
        return None, None, "backup_not_verified"

    backup_root = os.path.realpath(get_config('backup_destination_dir') or '/media/backup')
    backup_path = os.path.realpath(manifest[0])
    expected_crc, expected_size = manifest[1], manifest[2]
    try:
        if os.path.commonpath([backup_root, backup_path]) != backup_root:
            return None, None, "invalid_backup_path"
    except ValueError:
        return None, None, "invalid_backup_path"

    if not os.path.isfile(backup_path):
        return None, None, "backup_not_found"
    try:
        if os.path.getsize(backup_path) != expected_size:
            return None, None, "backup_integrity_failed"
        backup_crc = calculate_crc32(backup_path)
        if not backup_crc or backup_crc != expected_crc:
            return None, None, "backup_integrity_failed"

        extension = os.path.splitext(filepath)[1].lower()
        video_extensions = ('.mp4', '.mov', '.mkv', '.avi', '.m4v', '.mts', '.m2ts', '.3gp', '.webm')
        if extension in AUDIO_EXTENSIONS:
            corrupt, _ = is_audio_corrupt(backup_path)
        elif extension in video_extensions:
            corrupt, _ = is_video_corrupt(backup_path)
        else:
            corrupt, _ = is_image_corrupt(backup_path)
        if corrupt:
            return None, None, "backup_format_invalid"
    except OSError:
        return None, None, "backup_not_found"
    return backup_path, backup_crc, None


def update_backup_progress_global(progress):
    """Actualiza el estado compartido de la copia manual para la HMI."""
    global backup_status
    previous = backup_status.copy()
    backup_status = progress.copy()
    queue_task_id = previous.get("task_id")
    if queue_task_id:
        backup_status["task_id"] = queue_task_id
    processed_now = int(progress.get("processed", 0) or 0)
    processed_before = int(previous.get("processed", 0) or 0)
    file_status = str(progress.get("file_status") or "")
    if (queue_task_id and processed_now > processed_before and progress.get("current_path")
            and file_status in {"COPIED", "SKIPPED", "ERROR"}):
        task_manager.record_file_result(
            queue_task_id, str(progress.get("current_path")),
            file_status, catalog_name=str(progress.get("current_relation") or ""),
            detail=str(progress.get("file_detail") or progress.get("step") or ""),
        )
    if progress.get("errors", 0) > previous.get("errors", 0):
        logger.warning("Error durante backup manual: %s", progress.get("current_file") or progress.get("step"))
    if progress.get("step") != previous.get("step"):
        step = str(progress.get("step", ""))
        if step == "Preparando copia de seguridad":
            emit_event(DB_PATH, "INFO", "backup", "Copia de seguridad manual iniciada" if get_ui_language() == "es" else "Manual backup started", details={"total": progress.get("total", 0)})
        elif step == "Backup finalizado":
            errors = int(progress.get("errors", 0) or 0)
            emit_event(DB_PATH, "WARNING" if errors else "INFO", "backup", ("Copia de seguridad manual finalizada: {copied} copiadas, {skipped} omitidas, {errors} errores" if get_ui_language() == "es" else "Manual backup finished: {copied} copied, {skipped} skipped, {errors} errors").format(copied=progress.get("copied", 0), skipped=progress.get("skipped", 0), errors=errors), details={"copied": progress.get("copied", 0), "skipped": progress.get("skipped", 0), "errors": errors})
        elif step == "Backup cancelado por el usuario":
            emit_event(DB_PATH, "WARNING", "backup", "Copia de seguridad manual cancelada" if get_ui_language() == "es" else "Manual backup cancelled")
        elif step.startswith("Backup omitido") or step in ("Backup deshabilitado", "Backup automático desactivado"):
            emit_event(DB_PATH, "WARNING" if step.startswith("Backup omitido") else "INFO", "backup", ("Copia de seguridad omitida: " + step if get_ui_language() == "es" else "Backup skipped: " + step))


def run_manual_backup(task_id, selected_paths=None, excluded_paths=None):
    """Ejecuta un backup explícito de la cola y guarda su historial."""
    if not task_id:
        raise ValueError("Una copia de seguridad requiere una tarea explícita en la cola.")
    global backup_status
    started = datetime.now()
    with backup_lock:
        conn = connect_db(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("INSERT INTO backup_runs (start_time, status) VALUES (?, 'RUNNING')", (started,))
        run_id = cursor.lastrowid
        conn.commit()
        conn.close()
        task_manager.link_execution(task_id, "backup", run_id)
        emit_event(DB_PATH, "INFO", "backup", "Solicitud de copia de seguridad manual aceptada" if get_ui_language() == "es" else "Manual backup request accepted", task_id=run_id, details={"queue_task_id": task_id, "backup_run_id": run_id})
        backup_cancel_flag.clear()
        backup_status = {
            "is_running": True, "step": "Preparando copia de seguridad",
            "task_id": task_id, "current_file": "", "processed": 0, "total": 0,
            "copied": 0, "skipped": 0, "errors": 0, "percent": 0
        }
    backup_result = None
    try:
        # Catalog configuration is the sole source of backup paths.
        from filesystem_backup import list_filesystem_backup_relations, run_configured_filesystem_backups
        relations = list_filesystem_backup_relations(DB_PATH, enabled_only=True)
        backup_relations = [item for item in relations if str(item.get("destination_path") or "").strip()]
        if not backup_relations:
            raise RuntimeError("No hay catálogos activos con destino de copia configurado.")
        backup_result = run_configured_filesystem_backups(
            DB_PATH, update_backup_progress_global, backup_cancel_flag,
            selected_paths=selected_paths, excluded_paths=excluded_paths,
        )
    except Exception as exc:
        logger.exception("Error inesperado durante backup manual")
        emit_event(DB_PATH, "ERROR", "backup", "Error inesperado durante la copia de seguridad manual" if get_ui_language() == "es" else "Unexpected error during manual backup", task_id=run_id, details=str(exc))
        backup_status = {
            "is_running": False, "step": f"Error en backup: {exc}",
            "current_file": "", "processed": 0, "total": 0,
            "copied": 0, "skipped": 0, "errors": 1, "percent": 100
        }
    finally:
        finished = datetime.now()
        step = str(backup_status.get("step", ""))
        errors = int(backup_status.get("errors", 0) or 0)
        if step == "Backup cancelado por el usuario":
            state = "CANCELLED"
        elif step.startswith("Backup omitido") or step in ("Backup deshabilitado", "Backup automático desactivado"):
            state = "SKIPPED"
        elif errors or step.startswith("Error en backup"):
            state = "ERROR"
        elif int(backup_status.get("crc_conflicts", 0) or 0) or "conflictos pendientes" in step.lower():
            state = "WARNING"
        else:
            state = "COMPLETED"
        conn = connect_db(DB_PATH)
        conn.execute(
            "UPDATE backup_runs SET end_time = ?, status = ?, copied_count = ?, skipped_count = ?, error_count = ?, detail = ? WHERE id = ?",
            (finished, state, int(backup_status.get("copied", 0) or 0),
             int(backup_status.get("skipped", 0) or 0), errors, step, run_id)
        )
        conn.commit()
        conn.close()

        # SMTP summaries for backups complement scan notifications. Delivery is
        # opt-in and send_email_notification never raises into the backup worker.
        if state != "SKIPPED":
            copied = int((backup_result or {}).get("copied", backup_status.get("copied", 0)) or 0)
            skipped = int((backup_result or {}).get("skipped", backup_status.get("skipped", 0)) or 0)
            errors = int((backup_result or {}).get("errors", backup_status.get("errors", 0)) or 0)
            conflicts = int((backup_result or {}).get("crc_conflicts", backup_status.get("crc_conflicts", 0)) or 0)
            subject, body, has_issues = build_backup_email_summary(
                run_id, state, copied, skipped, errors, conflicts, step, get_ui_language()
            )
            send_email_notification(subject, body, has_issues=has_issues)
        backup_status.pop("task_id", None)


@app.route('/api/status')
def api_status():
    status = current_status.copy()
    status["backup"] = backup_status.copy()
    return jsonify(status)

@app.route('/api/backup/start', methods=['POST'])
def api_start_backup():
    # El backup se encola incluso si hay otro trabajo activo.
    if get_config('backup_enabled') != 'true':
        return jsonify({"result": "backup_disabled"}), 409
    data = request.get_json(silent=True) or {}
    selected_paths = data.get("selected_paths")
    excluded_paths = data.get("excluded_paths", {})
    if selected_paths is not None and (not isinstance(selected_paths, dict) or not isinstance(excluded_paths, dict)):
        return jsonify({"result": "error", "message": "La selección de rutas no es válida."}), 400
    task = task_manager.submit("backup", "Copia de seguridad",
                               payload={"selected_paths": selected_paths, "excluded_paths": excluded_paths})
    return jsonify({"result": "queued", "task": task})


@app.route('/api/backup/audit', methods=['POST'])
def api_backup_integrity_audit():
    """Run a non-destructive full audit of selected backup catalogs."""
    data = request.get_json(silent=True) or {}
    relation_ids = data.get("relation_ids")
    if relation_ids is not None:
        if not isinstance(relation_ids, list):
            return jsonify({"result": "error", "message": "relation_ids debe ser una lista."}), 400
        try:
            relation_ids = [int(value) for value in relation_ids]
        except (TypeError, ValueError):
            return jsonify({"result": "error", "message": "relation_ids solo admite identificadores enteros."}), 400
    try:
        from filesystem_backup import audit_backup_integrity
        report = audit_backup_integrity(DB_PATH, relation_ids=relation_ids)
        return jsonify({"result": "ok", "report": report})
    except (ValueError, OSError) as exc:
        return jsonify({"result": "error", "message": str(exc)}), 400


@app.route('/api/backup/audit/history', methods=['GET'])
def api_backup_integrity_audit_history():
    """Return recent full-integrity audit events for the dashboard."""
    try:
        result = query_events(DB_PATH, limit=request.args.get("limit", default=10, type=int),
                              category="backup_audit")
        for event in result["events"]:
            try:
                event["details"] = json.loads(event["details"]) if event.get("details") else {}
            except (TypeError, ValueError):
                event["details"] = {}
        return jsonify({"result": "ok", **result})
    except (ValueError, OSError) as exc:
        return jsonify({"result": "error", "message": str(exc)}), 400


@app.route('/api/backup/cancel', methods=['POST'])
def api_cancel_backup():
    data = request.get_json(silent=True) or {}
    task_id = data.get("task_id")
    if task_id:
        try:
            return jsonify({"result": "cancellation_requested", "task": task_manager.cancel(str(task_id))})
        except TaskNotFound:
            return jsonify({"result": "not_found"}), 404
    active = next((t for t in task_manager.list_tasks(active_only=True)
                   if t["task_type"] == "backup" and t["status"] == "running"), None)
    if active:
        return jsonify({"result": "cancellation_requested", "task": task_manager.cancel(active["id"])})
    return jsonify({"result": "not_running"})


@app.route('/api/backup/conflicts/resolve', methods=['POST'])
def api_resolve_backup_conflict():
    data = request.get_json(silent=True) or {}
    relation_id = data.get("relation_id")
    relative_path = data.get("relative_path")
    overwrite = data.get("overwrite")
    if relation_id is None or not isinstance(relative_path, str) or not isinstance(overwrite, bool):
        return jsonify({"result": "error", "message": "Se requieren relation_id, relative_path y overwrite."}), 400
    try:
        from filesystem_backup import resolve_backup_conflict
        result = resolve_backup_conflict(DB_PATH, relation_id, relative_path, overwrite)
        return jsonify({"result": "ok", **result})
    except (ValueError, OSError) as exc:
        return jsonify({"result": "error", "message": str(exc)}), 400


@app.route('/api/backup/conflicts/thumbnail')
def api_backup_conflict_thumbnail():
    relation_id = request.args.get("relation_id", type=int)
    relative_path = request.args.get("relative_path", "")
    side = request.args.get("side", "source")
    if relation_id is None or side not in ("source", "destination"):
        return jsonify({"result": "error", "message": "Parámetros no válidos."}), 400
    try:
        import os
        from filesystem_backup import list_filesystem_backup_relations
        relation = next((item for item in list_filesystem_backup_relations(DB_PATH, enabled_only=True)
                         if item["id"] == relation_id), None)
        if not relation or not relation.get("destination_path"):
            return jsonify({"result": "error", "message": "Catálogo no disponible."}), 404
        relative_path = os.path.normpath(relative_path)
        if not relative_path or os.path.isabs(relative_path) or relative_path == os.pardir or relative_path.startswith(os.pardir + os.sep):
            return jsonify({"result": "error", "message": "Ruta no válida."}), 400
        root = relation["source_path"] if side == "source" else relation["destination_path"]
        root_real = os.path.realpath(root)
        candidate = os.path.realpath(os.path.join(root, relative_path))
        if os.path.commonpath([root_real, candidate]) != root_real or not os.path.isfile(candidate):
            return jsonify({"result": "error", "message": "Fichero no disponible."}), 404
        from filesystem_backup import classify_file_type
        if classify_file_type(candidate, DB_PATH) != "Fotos":
            return jsonify({"result": "error", "message": "El fichero no es una imagen."}), 415
        return send_file(candidate, conditional=True, max_age=0)
    except (OSError, ValueError) as exc:
        return jsonify({"result": "error", "message": str(exc)}), 400




@app.route('/api/scan/start', methods=['POST'])
def api_start_scan():
    data = request.get_json(silent=True) or {}
    library = data.get("library", "photos")
    if library not in ("photos", "videos", "all"):
        return jsonify({"result": "error", "message": "Biblioteca no válida"}), 400
    roots = _configured_source_roots()
    if not roots:
        return jsonify({"result": "error", "message": "No hay catálogos activos con rutas de origen configuradas."}), 400
    missing = [item["source_path"] for item in roots if not os.path.isdir(item["source_path"])]
    if missing:
        return jsonify({"result": "error", "message": "No son accesibles estas rutas de origen configuradas: " + ", ".join(missing)}), 400
    selected_paths = data.get("selected_paths")
    excluded_paths = data.get("excluded_paths", {})
    if selected_paths is not None:
        if not isinstance(selected_paths, dict) or not isinstance(excluded_paths, dict):
            return jsonify({"result": "error", "message": "La selección de rutas no es válida."}), 400
        allowed_ids = {str(item["id"]) for item in roots}
        if not selected_paths or any(str(key) not in allowed_ids for key in selected_paths):
            return jsonify({"result": "error", "message": "Selecciona al menos un catálogo activo."}), 400
        def valid_path_map(mapping):
            cleaned = {}
            for key, entries in mapping.items():
                if str(key) not in allowed_ids or not isinstance(entries, list):
                    raise ValueError("La selección no corresponde a los catálogos activos.")
                clean = []
                for entry in entries:
                    if not isinstance(entry, dict) or entry.get("type") not in ("file", "directory") or not isinstance(entry.get("path"), str):
                        raise ValueError("Entrada de ruta no válida.")
                    path = entry["path"].replace(chr(92), "/")
                    parts = path.split("/")
                    is_catalog_root = path == "" and entry["type"] == "directory"
                    if (not is_catalog_root and (
                            not path or path.startswith("/")
                            or any(part in ("", ".", "..") for part in parts)
                            or ":" in parts[0]
                    )):
                        raise ValueError("La selección contiene una ruta no válida.")
                    clean.append({"path": path, "type": entry["type"]})
                cleaned[str(key)] = clean
            return cleaned
        try:
            selected_paths = valid_path_map(selected_paths)
            excluded_paths = valid_path_map(excluded_paths)
        except ValueError as exc:
            return jsonify({"result": "error", "message": str(exc)}), 400
        if any(not selected_paths.get(str(key)) for key in selected_paths):
            return jsonify({"result": "error", "message": "Selecciona al menos una carpeta o fichero por catálogo."}), 400
    task = task_manager.submit("scan", "Escaneo de integridad", catalog_name=library,
                               payload={"library": library, "selected_paths": selected_paths,
                                        "excluded_paths": excluded_paths,
                                        "force_crc_recalculation": bool(data.get("force_crc_recalculation", False))})
    return jsonify({"result": "queued", "library": library, "task": task})


@app.route('/api/scan/cancel', methods=['POST'])
def api_cancel_scan():
    data = request.get_json(silent=True) or {}
    task_id = data.get("task_id")
    if task_id:
        try:
            return jsonify({"result": "cancellation_requested", "task": task_manager.cancel(str(task_id))})
        except TaskNotFound:
            return jsonify({"result": "not_found"}), 404
    active = next((t for t in task_manager.list_tasks(active_only=True)
                   if t["task_type"] == "scan" and t["status"] == "running"), None)
    if active:
        return jsonify({"result": "cancellation_requested", "task": task_manager.cancel(active["id"])})
    return jsonify({"result": "not_running"})

def is_path_in_media(filepath):
    """Impide que las rutas recibidas por la API accedan fuera de la fototeca."""
    try:
        candidate = os.path.realpath(filepath)
        for relation in _configured_source_roots():
            media_root = os.path.realpath(relation["source_path"])
            try:
                if os.path.commonpath([media_root, candidate]) == media_root:
                    return True
            except ValueError:
                continue
        return False
    except (OSError, ValueError):
        return False

# Cola central persistente. Los ejecutores se registran antes de arrancar el worker
# para evitar que una tarea pendiente se marque como fallida durante el arranque.
from task_manager import TaskManager, TaskNotFound

task_manager = TaskManager(DB_PATH, auto_start=False)


def _run_queued_scan(payload, cancel_event):
    library = payload.get("library", "photos")
    cancel_scan_flag.clear()
    backup_cancel_flag.clear()
    task_id = payload.get("_task_id")
    worker = threading.Thread(target=scan_photos, kwargs={
        "library": library, "selected_paths": payload.get("selected_paths"),
        "task_id": task_id,
        "excluded_paths": payload.get("excluded_paths"),
        "force_crc_recalculation": bool(payload.get("force_crc_recalculation", False)),
    }, daemon=True)
    worker.start()
    while worker.is_alive():
        if cancel_event.wait(0.1):
            # scan_photos inicializa su bandera al comenzar; esperar a que entre
            # en ejecución evita perder una cancelación solicitada muy pronto.
            deadline = time.monotonic() + 2
            while worker.is_alive() and not current_status.get("is_running") and time.monotonic() < deadline:
                time.sleep(0.02)
            cancel_scan_flag.set()
            backup_cancel_flag.set()
        worker.join(0.1)
    return {"library": library, "scanned": current_status.get("scanned", 0),
            "step": current_status.get("step", "")}


def _run_queued_verification(payload, cancel_event):
    """Run backup verification inside the shared queue and bridge cancellation."""
    from backup_verification import (
        run_backup_verification, verification_cancel_event, verification_status,
    )
    stop_monitor = threading.Event()

    def monitor_cancel():
        while not stop_monitor.wait(0.1):
            if cancel_event.is_set():
                verification_cancel_event.set()
                return

    monitor = threading.Thread(target=monitor_cancel, daemon=True)
    monitor.start()
    try:
        task_id = payload.get("_task_id")
        run_backup_verification(
            DB_PATH, get_config,
            progress_callback=lambda status: task_manager.update_progress(
                task_id, progress=status.get("percent"),
                message=status.get("step") or "Verificando copias",
            ) if task_id else None,
            selected_paths=payload.get("selected_paths"),
            excluded_paths=payload.get("excluded_paths"),
            task_id=task_id, task_manager=task_manager,
        )
        return {
            "verified": verification_status.get("verified", 0),
            "missing": verification_status.get("missing", 0),
            "mismatched": verification_status.get("mismatched", 0),
            "errors": verification_status.get("errors", 0),
            "step": verification_status.get("step", ""),
        }
    finally:
        stop_monitor.set()
        monitor.join(timeout=1)


def _run_queued_backup(payload, cancel_event):
    """Run the manual backup and mirror its live file counter into the task queue."""
    stop_monitor = threading.Event()
    task_id = payload.get("_task_id")
    if not task_id:
        raise ValueError("La copia de seguridad requiere un identificador de tarea en la cola.")

    def monitor_cancel_and_progress():
        while not stop_monitor.wait(0.2):
            if cancel_event.is_set():
                backup_cancel_flag.set()
            if task_id:
                status = backup_status.copy()
                processed = int(status.get("processed", 0) or 0)
                total = int(status.get("total", 0) or 0)
                percent = status.get("percent", 0)
                message = f"{processed:,} / {total:,} archivos".replace(",", ".")
                current_file = status.get("current_file")
                if current_file:
                    message += f" · {current_file}"
                task_manager.update_progress(
                    task_id,
                    progress=percent,
                    message=message,
                )

    monitor = threading.Thread(target=monitor_cancel_and_progress, daemon=True)
    monitor.start()
    try:
        run_manual_backup(task_id, payload.get("selected_paths"), payload.get("excluded_paths"))
        status = backup_status.copy()
        processed = int(status.get("processed", 0) or 0)
        total = int(status.get("total", 0) or 0)
        message = f"{processed:,} / {total:,} archivos".replace(",", ".")
        task_manager.update_progress(task_id, progress=status.get("percent", 100), message=message)
        return {"copied": status.get("copied", 0),
                "skipped": status.get("skipped", 0),
                "errors": status.get("errors", 0),
                "processed": processed, "total": total,
                "step": status.get("step", "")}
    finally:
        stop_monitor.set()
        monitor.join(timeout=1)


def _run_queued_catalog_operation(payload, cancel_event):
    """Revalidate selected catalog IDs and report live progress to the task queue."""
    from filesystem_backup import run_catalog_operation
    operation = payload.get("operation")
    catalog_ids = payload.get("catalog_ids") or []
    if not catalog_ids:
        raise ValueError("La tarea no contiene catálogos seleccionados.")
    task_id = payload.get("_task_id")
    def report_progress(update):
        if task_id:
            current_file = update.get("current_file")
            if current_file:
                task_manager.record_file_result(
                    task_id, str(current_file), "PROCESSED",
                    catalog_name=str(update.get("current_relation") or ""),
                    detail=str(update.get("step") or update.get("message") or ""),
                )
            task_manager.update_progress(
                task_id,
                progress=update.get("progress", update.get("percent")),
                message=update.get("message") or update.get("step", "") + (": " + update.get("current_file", "") if update.get("current_file") else ""),
            )
    return run_catalog_operation(
        DB_PATH, operation, catalog_ids, cancel_event=cancel_event,
        progress_callback=report_progress,
        selected_paths=payload.get("selected_paths"), excluded_paths=payload.get("excluded_paths"),
    )


def _run_queued_catalog_file_refresh(payload, cancel_event):
    """Refresh the CRC of exactly the file named by this queue task."""
    from backup import calculate_crc32
    from operation_manifest import mark_file_state

    relation_id = int(payload["relation_id"])
    filepath = str(payload["filepath"])
    task_id = payload.get("_task_id")
    file_size = None
    started = time.monotonic()

    def report(phase, progress=None):
        if task_id:
            task_manager.update_progress(
                task_id, progress=progress,
                message=f"{phase}: {os.path.basename(filepath)}",
            )

    logger.debug("Inicio CRC individual: task_id=%s relation_id=%s archivo=%s",
                 task_id, relation_id, filepath)
    if cancel_event.is_set():
        return {"relation_id": relation_id, "filepath": filepath,
                "processed": 0, "errors": 0, "cancelled": True}
    report("Validando estructura", 1.0)
    try:
        stat_before = os.stat(filepath)
        file_size = stat_before.st_size
        from filesystem_backup import _semantic_validation, list_filesystem_backup_relations
        relation = next((item for item in list_filesystem_backup_relations(DB_PATH, enabled_only=True)
                         if int(item["id"]) == relation_id), None)
        if relation is None or (payload.get("dynamic_event") and not relation.get("dynamic_monitoring")):
            return {"relation_id": relation_id, "filepath": filepath,
                    "processed": 0, "errors": 0, "cancelled": False, "ignored": True}
        source_root, candidate = os.path.realpath(relation["source_path"]), os.path.realpath(filepath)
        if os.path.commonpath([source_root, candidate]) != source_root or not os.path.isfile(candidate):
            raise ValueError("El fichero ya no pertenece al origen supervisado o no existe.")
        validation_status, validation_detail = _semantic_validation(filepath, DB_PATH)
        if cancel_event.is_set():
            return {"relation_id": relation_id, "filepath": filepath,
                    "processed": 0, "errors": 0, "cancelled": True}

        signature = lambda value: (
            value.st_size,
            getattr(value, "st_mtime_ns", int(value.st_mtime * 1e9)),
            getattr(value, "st_ctime_ns", int(value.st_ctime * 1e9)),
            getattr(value, "st_ino", None),
        )
        stat_after_validation = os.stat(filepath)
        if signature(stat_before) != signature(stat_after_validation):
            raise RuntimeError("El archivo cambió durante la validación; se requiere otro intento.")

        if validation_status == "INVALID":
            detail = validation_detail or "El validador estructural ha detectado corrupción."
            with connect_db(DB_PATH) as conn:
                conn.execute(
                    """INSERT INTO files
                       (filepath, status, error, mtime, size, last_checked, crc32)
                       VALUES (?, 'CORRUPT', ?, ?, ?, CURRENT_TIMESTAMP, NULL)
                       ON CONFLICT(filepath) DO UPDATE SET
                           mtime=excluded.mtime, size=excluded.size, crc32=NULL,
                           status='CORRUPT', error=excluded.error,
                           last_checked=CURRENT_TIMESTAMP""",
                    (filepath, detail, stat_after_validation.st_mtime,
                     stat_after_validation.st_size),
                )
            mark_file_state(DB_PATH, "integrity", relation_id, filepath, "",
                            state="invalid", detail=detail, clear_source_crc=True)
            message = (f"Fichero corrupto detectado en supervisión dinámica: "
                       f"{filepath} (catálogo: {relation['name']}).")
            emit_event(DB_PATH, "ERROR", "catalog_monitoring", message,
                       task_id=task_id, details={
                           "relation_id": relation_id, "catalog_name": relation["name"],
                           "filepath": filepath, "validation_status": "INVALID",
                           "validation_detail": detail,
                       })
            logger.error("%s Detalle: %s", message, detail)
            report("Fichero corrupto; CRC no generado", 100.0)
            return {"relation_id": relation_id, "filepath": filepath,
                    "processed": 1, "errors": 1, "corrupt": True, "cancelled": False}

        # VALIDATED and UNVALIDATED both get a new CRC. Lack of a validator
        # must not be treated as evidence of corruption.
        report("Calculando CRC32", 50.0)
        crc = calculate_crc32(filepath)
        if not crc:
            raise IOError("No se pudo calcular el CRC32.")
        stat_after = os.stat(filepath)
        if signature(stat_after_validation) != signature(stat_after):
            raise RuntimeError("El archivo cambió durante el recálculo del CRC32; se requiere otro intento.")

        is_validated = validation_status == "VALIDATED"
        file_status = "OK" if is_validated else "PENDING"
        detail = validation_detail or (
            "Validación estructural correcta" if is_validated
            else "CRC regenerado; no hay validador estructural disponible"
        )
        with connect_db(DB_PATH) as conn:
            conn.execute(
                """INSERT INTO files
                   (filepath, status, error, mtime, size, last_checked, crc32)
                   VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?)
                   ON CONFLICT(filepath) DO UPDATE SET
                       mtime=excluded.mtime, size=excluded.size, crc32=excluded.crc32,
                       status=excluded.status, error=excluded.error,
                       last_checked=CURRENT_TIMESTAMP""",
                (filepath, file_status, detail, stat_after.st_mtime,
                 stat_after.st_size, crc),
            )
        manifest_state = "completed" if is_validated else "unvalidated"
        mark_file_state(DB_PATH, "integrity", relation_id, filepath, "",
                        state=manifest_state, source_crc=crc, detail=detail,
                        verified=True)
        from crc_refresh_scheduler import mark_crc_refresh_completed
        mark_crc_refresh_completed(DB_PATH, relation_id, filepath)
        logger.debug("CRC individual completado: task_id=%s relation_id=%s archivo=%s "
                     "crc32=%s tamaño=%s bytes duración=%.2fs",
                     task_id, relation_id, filepath, crc, stat_after.st_size,
                     time.monotonic() - started)
        report("Fichero completado", 100.0)
        return {"relation_id": relation_id, "filepath": filepath,
                "processed": 1, "errors": 0, "cancelled": False,
                "validation_status": validation_status}
    except Exception as exc:
        logger.exception("CRC individual fallido: task_id=%s relation_id=%s archivo=%s "
                         "tamaño=%s bytes duración=%.2fs",
                         task_id, relation_id, filepath, file_size,
                         time.monotonic() - started)
        try:
            mark_file_state(DB_PATH, "integrity", relation_id, filepath, "",
                            state="error", detail=str(exc), clear_source_crc=True)
            with connect_db(DB_PATH) as conn:
                conn.execute(
                    "UPDATE files SET status='PENDING', error=?, crc32=NULL WHERE filepath=?",
                    (f"Error al regenerar CRC: {exc}", filepath),
                )
        except Exception:
            logger.exception("No se pudo guardar el error de CRC para %s", filepath)
        report("Error en fichero", 100.0)
        raise


task_manager.register_handler("catalog_file_refresh", _run_queued_catalog_file_refresh)
task_manager.register_handler("catalog_operation", _run_queued_catalog_operation)
task_manager.register_handler("scan", _run_queued_scan)
task_manager.register_handler("backup", _run_queued_backup)
task_manager.register_handler("backup_verification", _run_queued_verification)
task_manager.start()

# Source-only dynamic monitoring; callbacks enqueue per-file work and never hash inline.
dynamic_catalog_watcher = None
try:
    from dynamic_catalog_watcher import start_dynamic_catalog_watcher
    dynamic_catalog_watcher = start_dynamic_catalog_watcher(
        [item for item in _configured_source_roots() if item.get("dynamic_monitoring")],
        lambda relation, path, event_type: _enqueue_discovered_catalog_files(
            files=[{"relation_id": relation["id"], "filepath": path,
                    "dynamic_event": True, "dynamic_event_type": event_type}]
        ),
        excluded_folders=lambda: {
            value.strip() for value in get_config("exclude_folders").split(",") if value.strip()
        },
        excluded_extensions=lambda: {
            (value.strip().lower() if value.strip().startswith(".") else "." + value.strip().lower())
            for value in get_config("exclude_file_extensions").replace(";", ",").split(",")
            if value.strip()
        },
    )
except Exception:
    logger.exception("No se pudo iniciar la supervisión dinámica de catálogos.")

if _pending_catalog_refresh_ids:
    _enqueue_discovered_catalog_files(files=[
        {"relation_id": relation_id, "filepath": filepath,
         "repair_photo_metadata": repair}
        for relation_id, filepath, repair in _pending_catalog_refresh_ids
    ])
    _pending_catalog_refresh_ids.clear()

from routes import register_routes

register_routes(app, sys.modules[__name__])


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)
