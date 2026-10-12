"""Rutas de una funcionalidad extraídas de app.py durante la refactorización."""
import sys
_app_module = sys.modules.get("app") or sys.modules.get("__main__")
app = _app_module.app
import sqlite3
from flask import jsonify, request
DB_PATH = _app_module.DB_PATH
get_config = _app_module.get_config
scheduler = _app_module.scheduler
is_read_only_mode = _app_module.is_read_only_mode

@app.route('/api/config', methods=['GET', 'POST'])
def handle_config():
    if request.method == 'POST' and is_read_only_mode():
        return jsonify({"result": "read_only_mode", "message": "Configuración deshabilitada en modo de solo lectura"}), 403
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


