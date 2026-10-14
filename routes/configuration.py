"""Rutas de configuración y página principal."""

def register_configuration_routes(app, core):
    connect_db = core.connect_db
    DB_PATH = core.DB_PATH
    request = core.request
    jsonify = core.jsonify
    is_read_only_mode = core.is_read_only_mode
    get_config = core.get_config
    scheduler = core.scheduler
    render_template = core.render_template


    @app.route('/duplicates')
    def duplicates_page():
        return render_template('duplicates.html', active_page='duplicates')

    @app.route('/statistics')
    def statistics_page():
        return render_template('statistics.html', active_page='statistics')

    @app.route('/logs')
    def logs_page():
        return render_template('logs.html', active_page='logs')

    @app.route('/backup')
    def backup_page():
        return render_template('backup.html', active_page='backup')

    @app.route('/settings')
    def settings_page():
        return render_template('settings.html', active_page='settings')

    @app.route('/api/config', methods=['GET', 'POST'])
    def handle_config():
        conn = connect_db(DB_PATH)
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
        conn = connect_db(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT id, start_time, end_time, total_scanned, corrupt_count, missing_count, backup_count, duration_seconds, status FROM scans ORDER BY id DESC")
        scans = c.fetchall()
        conn.close()
        return render_template('integrity.html', scans=scans, active_page='integrity')
