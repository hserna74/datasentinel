import os
import sqlite3
import threading
import time
import csv
import io
import shutil
import subprocess
import requests
from datetime import datetime
from flask import Flask, render_template, jsonify, Response, send_file, request
from PIL import Image
from apscheduler.schedulers.background import BackgroundScheduler
from backup import run_photo_backup


app = Flask(__name__)

def get_ui_language():
    """Return the UI language configured through APP_LANGUAGE (es or en)."""
    language = os.getenv("APP_LANGUAGE", "es").strip().lower().split("-", 1)[0]
    return language if language in ("es", "en") else "es"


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
                  last_checked TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
    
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

    # Tabla para la configuración global
    c.execute('''CREATE TABLE IF NOT EXISTS config 
                 (key TEXT PRIMARY KEY, value TEXT)''')

    # Valores por defecto de configuración
    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('scan_interval_hours', '24')")
    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('webhook_url', '')")
    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('exclude_folders', '@eaDir,#recycle,@tmp,_cuarentena')")

    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('backup_enabled', 'false')")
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

def is_image_corrupt(filepath):
    """Comprueba la integridad de una imagen sin tratar avisos menores como corrupción."""
    ext = os.path.splitext(filepath)[1].lower()

    # Formatos RAW: ExifTool puede emitir avisos menores (por ejemplo, arrays
    # grandes o MakerNotes). Esos avisos no implican que la foto esté corrupta.
    if ext in ('.cr2', '.nef', '.arw', '.dng', '.orf', '.rw2'):
        try:
            res = subprocess.run(
                ['exiftool', '-m', '-Error', '-Warning', filepath],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            lines = (res.stdout + "\n" + res.stderr).splitlines()
            meaningful_errors = []
            meaningful_warnings = []

            for line in lines:
                stripped = line.strip()
                if not stripped:
                    continue
                lower = stripped.lower()
                # ExifTool suele etiquetar estos mensajes como Warning y/o Minor.
                if 'warning' in lower or '[minor]' in lower:
                    meaningful_warnings.append(stripped)
                    continue
                if 'error' in lower or 'fatal' in lower:
                    # Evita interpretar textos como "No errors" como un fallo.
                    if 'no error' not in lower and '0 error' not in lower:
                        meaningful_errors.append(stripped)

            if meaningful_errors:
                return True, '; '.join(meaningful_errors)

            # Un código distinto de cero sin errores/avisos identificables suele
            # indicar que ExifTool no pudo procesar el archivo o no está disponible.
            if res.returncode != 0 and not meaningful_warnings:
                detail = (res.stderr or res.stdout).strip()
                if not detail:
                    detail = f"ExifTool terminó con código {res.returncode}"
                return True, detail

            # Los avisos menores se conservan como diagnóstico en consola, pero
            # no marcan la fotografía como corrupta.
            if meaningful_warnings:
                print(f"Aviso ExifTool ignorado para {os.path.basename(filepath)}: "
                      + '; '.join(meaningful_warnings))
            return False, None
        except subprocess.TimeoutExpired:
            return True, "Tiempo de espera agotado al validar el archivo RAW con ExifTool"
        except FileNotFoundError:
            return True, "No se encuentra ExifTool; instálalo para validar archivos RAW"
        except Exception as e:
            return True, f"Error validando RAW: {str(e)}"

    # HEIC/HEIF: primero Pillow; si no dispone de códec compatible, intenta pyheif.
    elif ext in ('.heic', '.heif'):
        try:
            with Image.open(filepath) as img:
                img.verify()
            with Image.open(filepath) as img:
                img.load()
            return False, None
        except Exception as pillow_error:
            try:
                import pyheif
                pyheif.read(filepath)
                return False, None
            except Exception as heif_error:
                return True, f"Error procesando HEIC/HEIF (Pillow: {pillow_error}; pyheif: {heif_error})"

    # JPEG, PNG, WEBP, TIFF y BMP.
    try:
        with Image.open(filepath) as img:
            img.verify()
        with Image.open(filepath) as img:
            img.load()
        return False, None
    except Exception as e:
        return True, str(e)

def send_webhook_notification(scan_id, corrupt_count, missing_count):
    webhook_url = get_config('webhook_url')
    if not webhook_url:
        return

    payload = {
        "text": f"⚠️ **Verificador de Fotos Synology - Ejecución #{scan_id}**\n"
                f"- Fotos corruptas: {corrupt_count}\n"
                f"- Fotos desaparecidas: {missing_count}\n"
                f"Accede a la interfaz web para revisar los detalles o moverlas a cuarentena."
    }
    try:
        requests.post(webhook_url, json=payload, timeout=10)
    except Exception as e:
        print(f"Error enviando notificación por webhook: {e}")

def scan_photos():
    global current_status, backup_status
    if current_status["is_running"]:
        return

    init_db()
    cancel_scan_flag.clear()
    start_time = datetime.now()
    
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("INSERT INTO scans (start_time, total_scanned, corrupt_count, missing_count, status) VALUES (?, 0, 0, 0, 'EN_PROCESO')", (start_time,))
    scan_id = c.lastrowid
    conn.commit()

    current_status = {
        "is_running": True,
        "step": "Buscando archivos...",
        "current_file": "",
        "scanned": 0,
        "total_estimated": 0,
        "start_time": start_time.strftime('%H:%M:%S')
    }

    exclude_list = [f.strip() for f in get_config('exclude_folders').split(',') if f.strip()]
    valid_extensions = ('.jpg', '.jpeg', '.png', '.webp', '.tiff', '.bmp', '.cr2', '.nef', '.arw', '.dng', '.heic', '.heif')
    files_to_scan = []

    for root, dirs, files in os.walk(MEDIA_DIR):
        if cancel_scan_flag.is_set():
            break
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
        
        if row and row[0] == current_mtime and row[1] == current_size and row[2] != 'MISSING':
            if row[2] == 'CORRUPT':
                corrupt_in_this_scan += 1
            c.execute("UPDATE photos SET last_scan_id = ? WHERE filepath = ?", (scan_id, full_path))
        else:
            corrupt, error = is_image_corrupt(full_path)
            status = "CORRUPT" if corrupt else "OK"
            if corrupt:
                corrupt_in_this_scan += 1
            
            c.execute('''INSERT OR REPLACE INTO photos 
                         (filepath, status, error, mtime, size, last_scan_id, last_checked) 
                         VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)''',
                      (full_path, status, error or "OK", current_mtime, current_size, scan_id))
        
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
        if db_path not in existing_paths and not os.path.exists(db_path):
            c.execute("UPDATE photos SET status = 'MISSING', error = 'Archivo no encontrado en disco; requiere confirmación manual', last_scan_id = ?, last_checked = CURRENT_TIMESTAMP WHERE filepath = ?",
                      (scan_id, db_path))

    # Cuenta todos los desaparecidos aún pendientes, no solo los nuevos.
    c.execute("SELECT COUNT(*) FROM photos WHERE status = 'MISSING'")
    missing_count = c.fetchone()[0]

    # Actualizar estado finalizado del escaneo
    c.execute('''UPDATE scans 
                 SET end_time = ?, total_scanned = ?, corrupt_count = ?, missing_count = ?, status = 'COMPLETADO' 
                 WHERE id = ?''', (end_time, scanned_count, corrupt_in_this_scan, missing_count, scan_id))
    conn.commit()
    conn.close() # Cierre limpio y único de la conexión de base de datos

    if corrupt_in_this_scan > 0 or missing_count > 0:
        send_webhook_notification(scan_id, corrupt_in_this_scan, missing_count)

    # ---> LLAMADA AL MÓDULO EXTERNO DE BACKUP <---
    def update_backup_progress(progress):
        global backup_status
        backup_status = progress.copy()

    try:
        run_photo_backup(DB_PATH, MEDIA_DIR, get_config, init_db, update_backup_progress)
    except Exception as e:
        print(f"Error inesperado durante el backup de la ejecución #{scan_id}: {e}")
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
        history_conn = sqlite3.connect(DB_PATH)
        history_conn.execute(
            "UPDATE scans SET end_time = ?, backup_count = ?, duration_seconds = ? WHERE id = ?",
            (end_time, backup_count, duration_seconds, scan_id)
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

# Inicializar Base de Datos y limpiar estados colgados anteriores
init_db()
cleanup_orphaned_scans()

# Programador
scheduler = BackgroundScheduler(daemon=True)
interval = int(get_config('scan_interval_hours') or '24')
scheduler.add_job(scan_photos, 'interval', hours=interval, id='photo_scan_job')
scheduler.start()

# ENDPOINTS API Y FUNCIONALIDADES
@app.route('/api/status')
def api_status():
    status = current_status.copy()
    status["backup"] = backup_status.copy()
    return jsonify(status)

@app.route('/api/scan/start', methods=['POST'])
def api_start_scan():
    if not current_status["is_running"]:
        threading.Thread(target=scan_photos, daemon=True).start()
        return jsonify({"result": "started"})
    return jsonify({"result": "already_running"})

@app.route('/api/scan/cancel', methods=['POST'])
def api_cancel_scan():
    if current_status["is_running"]:
        cancel_scan_flag.set()
        return jsonify({"result": "cancel_signaled"})
    return jsonify({"result": "not_running"})

@app.route('/api/scans/<int:scan_id>/details')
def api_scan_details(scan_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT filepath, status, error FROM photos WHERE last_scan_id = ? AND status IN ('CORRUPT', 'MISSING')", (scan_id,))
    rows = c.fetchall()
    conn.close()
    
    details = [{"filepath": r[0], "status": r[1], "error": r[2]} for r in rows]
    return jsonify(details)

@app.route('/api/scans/<int:scan_id>/export/csv')
def export_scan_csv(scan_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT filepath, status, error, last_checked FROM photos WHERE last_scan_id = ? AND status IN ('CORRUPT', 'MISSING')", (scan_id,))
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
    conn.commit()
    conn.close()
    if not changed:
        return jsonify({"result": "not_pending"}), 404
    return jsonify({"result": "success", "status": new_status})

@app.route('/api/config', methods=['GET', 'POST'])
def handle_config():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    if request.method == 'POST':
        data = request.json or {}
        try:
            new_hours = int(data.get('scan_interval_hours', get_config('scan_interval_hours') or 24))
            if not 1 <= new_hours <= 8760:
                raise ValueError("El intervalo debe estar entre 1 y 8760 horas")
        except (TypeError, ValueError):
            conn.close()
            return jsonify({"result": "error", "message": "El intervalo debe ser un número entre 1 y 8760 horas"}), 400

        data['scan_interval_hours'] = new_hours
        
        # ---> AQUÍ ES DONDE DEBES AÑADIR/ACTUALIZAR LAS CLAVES DE CONFIGURACIÓN DEL BACKUP <---
        for key in ['scan_interval_hours', 'webhook_url', 'exclude_folders', 'backup_enabled', 'backup_destination_dir']:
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
