import os
import sqlite3
import threading
import logging
import time
import csv
import io
import shutil
from datetime import datetime, timedelta
from flask import Flask, render_template, jsonify, Response, send_file, request
from apscheduler.schedulers.background import BackgroundScheduler
from backup import run_photo_backup, calculate_crc32
from settings import get_ui_language, is_read_only_mode
from photo_validation import is_image_corrupt, is_video_corrupt
from notifications import send_webhook_notification
from logging_setup import configure_logging, LOG_PATH
from email_notifications import send_email_notification
from events import emit_event, query_events, ensure_events_table

configure_logging()
logger = logging.getLogger(__name__)


app = Flask(__name__)

@app.context_processor
def inject_ui_language():
    return {"ui_language": get_ui_language()}

MEDIA_DIR = "/media/photos"
DB_PATH = "/data/photo_checker.db"
QUARANTINE_DIR = "/media/photos/_cuarentena"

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
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    
    # Tabla para el detalle de fotos
    c.execute('''CREATE TABLE IF NOT EXISTS photos 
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

    # Compatibilidad con bases de datos creadas en versiones anteriores
    c.execute("PRAGMA table_info(scans)")
    scan_columns = {row[1] for row in c.fetchall()}
    if "backup_count" not in scan_columns:
        c.execute("ALTER TABLE scans ADD COLUMN backup_count INTEGER DEFAULT 0")
    if "duration_seconds" not in scan_columns:
        c.execute("ALTER TABLE scans ADD COLUMN duration_seconds REAL DEFAULT 0")

    # CRC32 cache compatible con bases de datos existentes.
    c.execute("PRAGMA table_info(photos)")
    photo_columns = {row[1] for row in c.fetchall()}
    if "crc32" not in photo_columns:
        c.execute("ALTER TABLE photos ADD COLUMN crc32 TEXT")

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
    # No depende del estado actual de cada foto en la tabla photos.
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
    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('scan_interval_hours', '24')")
    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('webhook_url', '')")
    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('exclude_folders', '@eaDir,#recycle,@tmp,_cuarentena')")

    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('backup_enabled', 'false')")
    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('backup_after_scan', 'true')")
    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('backup_destination_dir', '/media/backup')")

    conn.commit()
    conn.close()

def cleanup_orphaned_scans():
    """Marca como INTERRUMPIDO cualquier escaneo que se haya quedado colgado por un reinicio."""
    init_db()
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("UPDATE scans SET status = 'INTERRUMPIDO', end_time = ? WHERE status = 'EN_PROCESO'", (datetime.now(),))
    conn.commit()
    conn.close()

def get_config(key):
    init_db()  # Asegura que las tablas existan antes de consultar
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT value FROM config WHERE key = ?", (key,))
    row = c.fetchone()
    conn.close()
    return row[0] if row else ""

def scan_photos():
    global current_status, backup_status
    if current_status["is_running"] or backup_status.get("is_running"):
        logger.warning("Scan request ignored because a scan is already running")
        return

    logger.info("Iniciando análisis de la fototeca y comprobación de integridad.")

    init_db()
    cancel_scan_flag.clear()
    backup_cancel_flag.clear()
    start_time = datetime.now()
    
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("INSERT INTO scans (start_time, total_scanned, corrupt_count, missing_count, status) VALUES (?, 0, 0, 0, 'EN_PROCESO')", (start_time,))
    scan_id = c.lastrowid
    conn.commit()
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
    image_extensions = ('.jpg', '.jpeg', '.png', '.webp', '.tiff', '.bmp', '.cr2', '.nef', '.arw', '.dng', '.heic', '.heif')
    video_extensions = ('.mp4', '.mov', '.mkv', '.avi', '.m4v', '.mts', '.m2ts', '.3gp', '.webm')
    valid_extensions = image_extensions + video_extensions
    files_to_scan = []

    for root, dirs, files in os.walk(MEDIA_DIR):
        if cancel_scan_flag.is_set():            break
        # Filtrar carpetas excluidas
        dirs[:] = [d for d in dirs if d not in exclude_list and not any(ex in os.path.join(root, d) for ex in exclude_list)]
        
        for file in files:
            if file.lower().endswith(valid_extensions):
                files_to_scan.append(os.path.join(root, file))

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

    current_status["total_estimated"] = len(files_to_scan)
    logger.info("Archivos encontrados para comprobar: %s.", len(files_to_scan))
    current_status["step"] = "Verificando imágenes..."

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

        c.execute("SELECT mtime, size, status FROM photos WHERE filepath = ?", (full_path,))
        row = c.fetchone()
        extension = os.path.splitext(full_path)[1].lower()
        # Reintenta HEIC/HEIF previamente marcados como corruptos: al actualizar
        # el decodificador, el archivo puede ser válido aunque mtime y tamaño no cambien.
        retry_heif = extension in ('.heic', '.heif') and row and row[2] == 'CORRUPT'
        
        if row and row[0] == current_mtime and row[1] == current_size and row[2] != 'MISSING' and not retry_heif:
            if row[2] == 'CORRUPT':
                corrupt_in_this_scan += 1
            c.execute("UPDATE photos SET last_scan_id = ? WHERE filepath = ?", (scan_id, full_path))
        else:
            if extension in video_extensions:
                corrupt, error = is_video_corrupt(full_path)
            else:
                corrupt, error = is_image_corrupt(full_path)
            status = "CORRUPT" if corrupt else "OK"
            if corrupt:
                corrupt_in_this_scan += 1
                logger.warning("Archivo dañado o no válido: %s — %s", full_path, error or "fallo de validación")
            
            c.execute('''INSERT OR REPLACE INTO photos 
                         (filepath, status, error, mtime, size, last_scan_id, last_checked) 
                         VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)''',
                      (full_path, status, error or "OK", current_mtime, current_size, scan_id))
        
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
    c.execute(f"SELECT filepath FROM photos WHERE status NOT IN ({placeholders})", resolved_statuses)
    db_paths = [r[0] for r in c.fetchall()]

    for db_path in db_paths:
        if cancel_scan_flag.is_set():
            break
        if db_path not in existing_paths and not os.path.exists(db_path):
            c.execute("UPDATE photos SET status = 'MISSING', error = 'Archivo no encontrado en disco; requiere confirmación manual', last_scan_id = ?, last_checked = CURRENT_TIMESTAMP WHERE filepath = ?",
                      (scan_id, db_path))

    # Snapshot de incidencias de esta ejecución antes de que otros análisis
    # puedan cambiar el estado o last_scan_id de las fotos.
    c.execute("""
        INSERT OR REPLACE INTO scan_issues
            (scan_id, filepath, status, error, last_checked)
        SELECT ?, filepath, status, error, CURRENT_TIMESTAMP
        FROM photos
        WHERE last_scan_id = ? AND status IN ('CORRUPT', 'MISSING')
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
    c.execute("SELECT COUNT(*) FROM photos WHERE status = 'MISSING'")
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

    # ---> LLAMADA AL MÓDULO EXTERNO DE BACKUP <---
    def update_backup_progress(progress):
        global backup_status
        previous = backup_status.copy()
        backup_status = progress.copy()
        processed = int(progress.get("processed", 0) or 0)
        total = int(progress.get("total", 0) or 0)
        if progress.get("is_running") and processed and (processed % 100 == 0 or processed == total):
            logger.info("Progreso de copia de seguridad: %s/%s archivos (%.1f%%).", processed, total, progress.get("percent", 0))
        if progress.get("errors", 0) > previous.get("errors", 0):
            logger.warning("Se ha producido un error al copiar: %s", progress.get("current_file") or progress.get("step"))
        if progress.get("step") != previous.get("step"):
            if progress.get("step") == "Preparando copia de seguridad":
                logger.info("Iniciando copia de seguridad de las fotos. Total: %s.", total)
            elif progress.get("step") == "Backup finalizado":
                logger.info("Copia de seguridad finalizada: copiadas=%s, idénticas=%s, errores=%s.", progress.get("copied", 0), progress.get("skipped", 0), progress.get("errors", 0))
            elif progress.get("step") == "Backup cancelado por el usuario":
                logger.warning("Copia de seguridad cancelada por el usuario.")
            elif progress.get("step", "").startswith("Backup omitido"):
                logger.warning("%s", progress.get("step"))
            step = str(progress.get("step", ""))
            if step == "Preparando copia de seguridad":
                emit_event(DB_PATH, "INFO", "backup", "Copia de seguridad automática iniciada" if get_ui_language() == "es" else "Automatic backup started", task_id=scan_id, details={"total": total})
            elif step == "Backup finalizado":
                errors = int(progress.get("errors", 0) or 0)
                emit_event(DB_PATH, "WARNING" if errors else "INFO", "backup", ("Copia de seguridad automática finalizada: {copied} copiadas, {skipped} omitidas, {errors} errores" if get_ui_language() == "es" else "Automatic backup finished: {copied} copied, {skipped} skipped, {errors} errors").format(copied=progress.get("copied", 0), skipped=progress.get("skipped", 0), errors=errors), task_id=scan_id, details={"copied": progress.get("copied", 0), "skipped": progress.get("skipped", 0), "errors": errors})
            elif step == "Backup cancelado por el usuario":
                emit_event(DB_PATH, "WARNING", "backup", "Copia de seguridad automática cancelada" if get_ui_language() == "es" else "Automatic backup cancelled", task_id=scan_id)
            elif step.startswith("Backup omitido") or step in ("Backup deshabilitado", "Backup automático desactivado"):
                emit_event(DB_PATH, "WARNING" if step.startswith("Backup omitido") else "INFO", "backup", ("Copia de seguridad omitida: " + step if get_ui_language() == "es" else "Backup skipped: " + step), task_id=scan_id)

    if is_read_only_mode():
        backup_status = {
            "is_running": False, "step": "Backup omitido: modo solo lectura",
            "current_file": "", "processed": 0, "total": 0,
            "copied": 0, "skipped": 0, "errors": 0, "percent": 100
        }

    backup_run_started = datetime.now()
    backup_conn = sqlite3.connect(DB_PATH)
    backup_cursor = backup_conn.cursor()
    backup_cursor.execute("INSERT INTO backup_runs (start_time, status) VALUES (?, 'RUNNING')", (backup_run_started,))
    backup_run_id = backup_cursor.lastrowid
    backup_conn.commit()
    backup_conn.close()

    try:
            run_photo_backup(DB_PATH, MEDIA_DIR, get_config, init_db, update_backup_progress, backup_cancel_flag)
    except Exception as e:
        logger.exception("Unexpected backup error for scan #%s", scan_id)
        backup_status = {
            "is_running": False,
            "step": f"Error en backup: {e}",
            "current_file": "",
            "processed": 0,
            "total": 0,
            "copied": 0,
            "skipped": 0,
            "errors": 1,
            "percent": 100
        }
    finally:
        # El tiempo total termina cuando concluye también el backup.
        end_time = datetime.now()
        duration_seconds = (end_time - start_time).total_seconds()
        backup_count = int(backup_status.get("copied", 0) or 0)
        backup_errors = int(backup_status.get("errors", 0) or 0)
        backup_step = str(backup_status.get("step", ""))
        if backup_step == "Backup cancelado por el usuario":
            backup_run_state = "CANCELLED"
        elif backup_step == "Backup deshabilitado":
            backup_run_state = "DISABLED"
        elif backup_step.startswith("Backup omitido") or backup_step == "Backup automático desactivado":
            backup_run_state = "SKIPPED"
        elif backup_errors:
            backup_run_state = "ERROR"
        else:
            backup_run_state = "COMPLETED"
        history_conn = sqlite3.connect(DB_PATH)
        history_conn.execute(
            "UPDATE scans SET end_time = ?, backup_count = ?, duration_seconds = ? WHERE id = ?",
            (end_time, backup_count, duration_seconds, scan_id)
        )
        history_conn.execute(
            "UPDATE backup_runs SET end_time = ?, status = ?, copied_count = ?, skipped_count = ?, error_count = ?, detail = ? WHERE id = ?",
            (end_time, backup_run_state, backup_count,
             int(backup_status.get("skipped", 0) or 0), backup_errors, backup_step, backup_run_id)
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
        "Scan #%s completed: scanned=%s corrupt=%s missing=%s backup_copied=%s backup_errors=%s duration_seconds=%.1f",
        scan_id, scanned_count, corrupt_in_this_scan, missing_count, backup_count, backup_errors, duration_seconds
    )
    email_body = (
        f"Escaneo #{scan_id}: COMPLETADO\n"
        f"Archivos revisados: {scanned_count}\n"
        f"Archivos corruptos: {corrupt_in_this_scan}\n"
        f"Archivos desaparecidos pendientes: {missing_count}\n"
        f"Backup: {backup_run_state}\n"
        f"Archivos copiados: {backup_count}\n"
        f"Archivos omitidos: {int(backup_status.get('skipped', 0) or 0)}\n"
        f"Errores de backup: {backup_errors}\n"
        f"Duración total: {duration_seconds:.1f} segundos"
    )
    send_email_notification(
        f"Synology Photo Checker — resumen del escaneo #{scan_id}",
        email_body,
        has_issues=bool(corrupt_in_this_scan or missing_count or backup_errors or backup_run_state == "ERROR"),
    )

# Inicializar Base de Datos y limpiar estados colgados anteriores
init_db()
cleanup_orphaned_scans()

# Programador
scheduler = BackgroundScheduler(daemon=True)
interval = int(get_config('scan_interval_hours') or '24')
scheduler.add_job(scan_photos, 'interval', hours=interval, id='photo_scan_job')
scheduler.start()

# ENDPOINTS API Y FUNCIONALIDADES
@app.route('/api/health')
def api_health():
    """Resumen del estado de la fototeca y del almacenamiento."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT status, COUNT(*) FROM photos GROUP BY status")
    counts = dict(c.fetchall())
    c.execute("SELECT start_time, end_time, status, backup_count, duration_seconds FROM scans ORDER BY id DESC LIMIT 1")
    last_scan = c.fetchone()
    c.execute("SELECT start_time, end_time, status, copied_count, skipped_count, error_count FROM backup_runs ORDER BY id DESC LIMIT 1")
    last_backup = c.fetchone()
    conn.close()
    try:
        usage = shutil.disk_usage(MEDIA_DIR)
        storage = {"total_bytes": usage.total, "used_bytes": usage.used, "free_bytes": usage.free}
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
    conn = sqlite3.connect(DB_PATH)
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

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        library_rows = conn.execute(
            "SELECT status, COUNT(*) AS amount FROM photos GROUP BY status"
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


@app.route('/api/duplicates')
def api_duplicates():
    """Busca duplicados exactos por CRC32 y tamaño, sin análisis visual."""
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("SELECT filepath, mtime, size, crc32 FROM photos WHERE status = 'OK' ORDER BY filepath").fetchall()
    conn.close()
    grouped, errors = {}, 0
    conn = sqlite3.connect(DB_PATH)
    try:
        for filepath, saved_mtime, saved_size, cached_crc in rows:
            if not is_path_in_media(filepath) or not os.path.isfile(filepath):
                continue
            try:
                stat = os.stat(filepath)
                if stat.st_mtime != saved_mtime or stat.st_size != saved_size:
                    continue
                crc = cached_crc or calculate_crc32(filepath)
                if not crc:
                    errors += 1
                    continue
                if not cached_crc:
                    conn.execute("UPDATE photos SET crc32 = ? WHERE filepath = ? AND mtime = ? AND size = ?",
                                 (crc, filepath, saved_mtime, saved_size))
                grouped.setdefault((crc, saved_size), []).append(filepath)
            except OSError:                errors += 1
        conn.commit()
    finally:
        conn.close()
    groups = []
    for (crc, size), paths in grouped.items():
        if len(paths) > 1:
            paths = sorted(paths)
            groups.append({"crc32": crc, "size": size, "count": len(paths),
                           "files": paths, "keep": paths[0], "candidates": paths[1:]})
    groups.sort(key=lambda item: (-item["count"], -item["size"]))
    return jsonify({"groups": groups, "group_count": len(groups),
                    "duplicate_files": sum(g["count"] - 1 for g in groups),
                    "errors": errors, "method": "CRC32+size",
                    "read_only": is_read_only_mode()})


@app.route('/api/duplicates/export.csv')
def export_duplicate_candidates_csv():
    """Exporta candidatas a eliminación sin modificar ningún archivo."""
    data = api_duplicates().get_json()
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

    duplicate_data = api_duplicates().get_json()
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

    conn = sqlite3.connect(DB_PATH)
    deleted, failures = [], []
    try:
        for filepath in selected:
            # Revalidar existencia justo antes del borrado.
            if not is_path_in_media(filepath) or not os.path.isfile(filepath):
                failures.append({"path": filepath, "reason": "file_not_found"})
                continue
            try:
                os.remove(filepath)
                conn.execute(
                    "UPDATE photos SET status = 'MISSING_DELETED', error = ?, last_checked = CURRENT_TIMESTAMP WHERE filepath = ?",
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


def get_verified_backup(filepath):
    """Devuelve (backup_path, crc32, None) solo si la copia existe y pasa todas las validaciones."""
    conn = sqlite3.connect(DB_PATH)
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
        corrupt, _ = (is_video_corrupt(backup_path) if extension in video_extensions
                      else is_image_corrupt(backup_path))
        if corrupt:
            return None, None, "backup_format_invalid"
    except OSError:
        return None, None, "backup_not_found"
    return backup_path, backup_crc, None


@app.route('/api/photo/restore', methods=['POST'])
def restore_photo_from_backup():
    """Restaura una fotografía explícitamente y conserva el original en cuarentena."""
    if is_read_only_mode():
        return jsonify({"result": "read_only_mode"}), 403
    data = request.get_json(silent=True) or {}
    filepath = data.get("path")
    if not filepath or not is_path_in_media(filepath):
        return jsonify({"result": "invalid_path"}), 400

    conn = sqlite3.connect(DB_PATH)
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
            os.makedirs(QUARANTINE_DIR, exist_ok=True)
            stem, extension = os.path.splitext(os.path.basename(filepath))
            quarantine_path = os.path.join(QUARANTINE_DIR, f"{stem}.before-restore{extension}")
            suffix = 1
            while os.path.exists(quarantine_path):
                quarantine_path = os.path.join(QUARANTINE_DIR, f"{stem}.before-restore-{suffix}{extension}")
                suffix += 1
            shutil.move(filepath, quarantine_path)
        try:
            os.replace(temp_path, filepath)
        except Exception:
            if quarantine_path and not os.path.exists(filepath) and os.path.exists(quarantine_path):
                shutil.move(quarantine_path, filepath)
            raise
        conn = sqlite3.connect(DB_PATH)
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



def update_backup_progress_global(progress):
    """Actualiza el estado compartido de la copia manual para la HMI."""
    global backup_status
    previous = backup_status.copy()
    backup_status = progress.copy()
    if progress.get("errors", 0) > previous.get("errors", 0):
        logger.warning("Error durante backup manual: %s", progress.get("current_file") or progress.get("step"))
    if progress.get("step") != previous.get("step"):
        logger.info("Backup manual: %s", progress.get("step"))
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


def run_manual_backup():
    """Ejecuta un backup independiente del escaneo y guarda su historial."""
    global backup_status
    started = datetime.now()
    with backup_lock:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("INSERT INTO backup_runs (start_time, status) VALUES (?, 'RUNNING')", (started,))
        run_id = cursor.lastrowid
        conn.commit()
        conn.close()
        emit_event(DB_PATH, "INFO", "backup", "Solicitud de copia de seguridad manual aceptada" if get_ui_language() == "es" else "Manual backup request accepted", task_id=run_id)
        backup_cancel_flag.clear()
        backup_status = {
            "is_running": True, "step": "Preparando copia de seguridad",
            "current_file": "", "processed": 0, "total": 0,
            "copied": 0, "skipped": 0, "errors": 0, "percent": 0
        }
    try:
        run_photo_backup(
            DB_PATH, MEDIA_DIR, get_config, init_db,
            update_backup_progress_global, backup_cancel_flag, force=True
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
        else:
            state = "COMPLETED"
        conn = sqlite3.connect(DB_PATH)
        conn.execute(
            "UPDATE backup_runs SET end_time = ?, status = ?, copied_count = ?, skipped_count = ?, error_count = ?, detail = ? WHERE id = ?",
            (finished, state, int(backup_status.get("copied", 0) or 0),
             int(backup_status.get("skipped", 0) or 0), errors, step, run_id)
        )
        conn.commit()
        conn.close()


@app.route('/api/status')
def api_status():
    status = current_status.copy()
    status["backup"] = backup_status.copy()
    return jsonify(status)

@app.route('/api/backup/start', methods=['POST'])
def api_start_backup():
    global backup_status
    # La copia de seguridad solo lee los originales y escribe en el destino;
    # el modo de solo lectura no debe impedirla.
    if get_config('backup_enabled') != 'true':
        return jsonify({"result": "backup_disabled"}), 409
    with backup_lock:
        if current_status.get("is_running") or backup_status.get("is_running"):
            return jsonify({"result": "already_running"}), 409
        backup_cancel_flag.clear()
        backup_status = {
            "is_running": True, "step": "Preparando copia de seguridad",
            "current_file": "", "processed": 0, "total": 0,
            "copied": 0, "skipped": 0, "errors": 0, "percent": 0
        }
        threading.Thread(target=run_manual_backup, daemon=True).start()
    return jsonify({"result": "started"})


@app.route('/api/backup/cancel', methods=['POST'])
def api_cancel_backup():
    if backup_status.get("is_running"):
        backup_cancel_flag.set()
        return jsonify({"result": "cancel_signaled"})
    return jsonify({"result": "not_running"})


@app.route('/api/scan/start', methods=['POST'])
def api_start_scan():
    if not current_status["is_running"] and not backup_status.get("is_running"):
        threading.Thread(target=scan_photos, daemon=True).start()
        return jsonify({"result": "started"})
    return jsonify({"result": "already_running"})

@app.route('/api/scan/cancel', methods=['POST'])
def api_cancel_scan():
    if current_status["is_running"]:
        cancel_scan_flag.set()
        backup_cancel_flag.set()
        return jsonify({"result": "cancel_signaled"})
    return jsonify({"result": "not_running"})

@app.route('/api/scans/<int:scan_id>/details')
def api_scan_details(scan_id):
    conn = sqlite3.connect(DB_PATH)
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
    for filepath, status, error in rows:
        backup_path, backup_crc, verification_error = get_verified_backup(filepath)
        details.append({
            "filepath": filepath,
            "status": status,
            "error": error,
            "restore_available": verification_error is None,
            "restore_unavailable_reason": verification_error
        })
    return jsonify(details)

@app.route('/api/scans/<int:scan_id>/export/csv')
def export_scan_csv(scan_id):
    conn = sqlite3.connect(DB_PATH)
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

def is_path_in_media(filepath):
    """Impide que las rutas recibidas por la API accedan fuera de la fototeca."""
    try:
        media_root = os.path.realpath(MEDIA_DIR)
        candidate = os.path.realpath(filepath)
        return os.path.commonpath([media_root, candidate]) == media_root
    except (OSError, ValueError):
        return False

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

    os.makedirs(QUARANTINE_DIR, exist_ok=True)
    filename = os.path.basename(filepath)
    stem, extension = os.path.splitext(filename)
    dest_path = os.path.join(QUARANTINE_DIR, filename)
    suffix = 1
    while os.path.exists(dest_path):
        dest_path = os.path.join(QUARANTINE_DIR, f"{stem}_{suffix}{extension}")
        suffix += 1

    try:
        shutil.move(filepath, dest_path)
        conn = sqlite3.connect(DB_PATH)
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
    conn = sqlite3.connect(DB_PATH)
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


@app.route('/api/events')
def api_events():
    """Return structured, persistent events for the Events viewer."""
    try:
        limit = int(request.args.get("limit", "100"))
    except (TypeError, ValueError):
        limit = 100
    priority = request.args.get("priority", "ALL").strip().upper()
    category = request.args.get("category", "ALL").strip().lower()
    search = request.args.get("q", "")
    try:
        ensure_events_table(DB_PATH)
        result = query_events(DB_PATH, limit=limit, priority=priority, category=category, search=search)
    except ValueError:
        return jsonify({"error": "invalid event filter"}), 400
    except sqlite3.Error:
        logger.exception("Could not query structured events")
        return jsonify({"error": "events_unavailable"}), 500
    return jsonify(result)


@app.route('/api/logs')
def api_logs():
    """Return a bounded tail of application logs for the dashboard."""
    try:
        limit = int(request.args.get("limit", "200"))
    except (TypeError, ValueError):
        limit = 200
    limit = min(500, max(1, limit))
    level = request.args.get("level", "ALL").strip().upper()
    allowed_levels = {"ALL", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
    if level not in allowed_levels:
        return jsonify({"error": "invalid log level"}), 400
    try:
        with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as log_file:
            lines = log_file.readlines()[-limit:]
    except OSError:
        lines = []
    if level != "ALL":
        lines = [line for line in lines if f" {level} " in line]
    return jsonify({"lines": lines, "count": len(lines)})


@app.route('/api/config', methods=['GET', 'POST'])
def handle_config():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    if request.method == 'POST':
        data = request.json or {}
        if is_read_only_mode():
            # En solo lectura no se cambian los ajustes que afectan a los originales,
            # pero sí se permite configurar las copias de seguridad (solo leen el origen).
            for key in ['backup_enabled', 'backup_after_scan', 'backup_destination_dir']:
                if key in data:
                    value = str(data[key])
                    if key in ('backup_enabled', 'backup_after_scan') and value not in ('true', 'false'):
                        conn.close()
                        return jsonify({"result": "error", "message": "Valor de configuración de backup no válido"}), 400
                    c.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", (key, value))
            conn.commit()
            conn.close()
            return jsonify({"result": "saved"})
        try:
            new_hours = int(data.get('scan_interval_hours', get_config('scan_interval_hours') or 24))
            if not 1 <= new_hours <= 8760:
                raise ValueError("El intervalo debe estar entre 1 y 8760 horas")
        except (TypeError, ValueError):
            conn.close()
            return jsonify({"result": "error", "message": "El intervalo debe ser un número entre 1 y 8760 horas"}), 400

        data['scan_interval_hours'] = new_hours
        for key in ['scan_interval_hours', 'webhook_url', 'exclude_folders', 'backup_enabled', 'backup_after_scan', 'backup_destination_dir']:
            if key in data:
                c.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", (key, str(data[key])))
        conn.commit()
        try:
            scheduler.reschedule_job('photo_scan_job', trigger='interval', hours=new_hours)
        except Exception as e:
            conn.close()
            return jsonify({"result": "error", "message": f"No se pudo actualizar la programación: {e}"}), 500
        conn.close()
        return jsonify({"result": "saved"})
    else:
        c.execute("SELECT key, value FROM config")
        cfg = dict(c.fetchall())
        conn.close()
        return jsonify(cfg)


@app.route('/')
def index():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT id, start_time, end_time, total_scanned, corrupt_count, missing_count, backup_count, duration_seconds, status FROM scans ORDER BY id DESC")
    scans = c.fetchall()
    conn.close()
    return render_template('index.html', scans=scans)


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)
