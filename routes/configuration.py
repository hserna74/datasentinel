"""Rutas de configuración y página principal."""

def register_configuration_routes(app, core):
    connect_db = core.connect_db
    DB_PATH = core.DB_PATH
    request = core.request
    jsonify = core.jsonify
    is_read_only_mode = core.is_read_only_mode
    get_config = core.get_config
    render_template = core.render_template
    task_manager = core.task_manager
    send_email_notification = core.send_email_notification
    get_ui_language = core.get_ui_language
    set_debug_mode = getattr(core, 'set_debug_mode', lambda enabled: None)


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

    @app.route('/api/notifications/test-email', methods=['POST'])
    def test_email_notification():
        """Send an explicit test message using the SMTP environment configuration."""
        language = get_ui_language()
        subject = "DataSentinel — prueba de correo" if language == "es" else "DataSentinel — email test"
        body = (
            "Este es un mensaje de prueba de DataSentinel. La configuración SMTP funciona."
            if language == "es"
            else "This is a test message from DataSentinel. SMTP configuration is working."
        )
        if send_email_notification(subject, body, force=True):
            return jsonify({
                "result": "sent",
                "message": "Correo de prueba enviado." if language == "es" else "Test email sent.",
            })
        return jsonify({
            "result": "error",
            "message": (
                "No se pudo enviar el correo. Comprueba EMAIL_NOTIFICATIONS y la configuración SMTP en Docker, y revisa los registros."
                if language == "es"
                else "Email could not be sent. Check EMAIL_NOTIFICATIONS and the SMTP Docker settings, then review the logs."
            ),
        }), 503


    @app.route('/api/config', methods=['GET', 'POST'])
    def handle_config():
        conn = connect_db(DB_PATH)
        c = conn.cursor()
        if request.method == 'POST':
            data = request.json or {}
            if 'catalog_reconcile_interval_minutes' in data:
                try:
                    interval_minutes = int(data['catalog_reconcile_interval_minutes'])
                    if not 1 <= interval_minutes <= 525600:
                        raise ValueError()
                except (TypeError, ValueError):
                    conn.close()
                    return jsonify({"result": "error", "message": "La periodicidad de refresco del catálogo debe estar entre 1 y 525600 minutos."}), 400
            if 'crc_refresh_max_per_hour' in data:
                try:
                    crc_refresh_max_per_hour = int(data['crc_refresh_max_per_hour'])
                    if not 1 <= crc_refresh_max_per_hour <= 10000:
                        raise ValueError()
                except (TypeError, ValueError):
                    conn.close()
                    return jsonify({"result": "error", "message": "El límite de regeneración de CRC debe estar entre 1 y 10000 archivos por hora."}), 400
            if is_read_only_mode():
                # En solo lectura no se cambian los ajustes que afectan a los originales,
                # pero sí se permite configurar las copias de seguridad (solo leen el origen).
                for key in ['backup_enabled', 'backup_after_scan', 'backup_destination_dir', 'integrity_validity_hours', 'catalog_reconcile_interval_minutes', 'crc_refresh_max_per_hour', 'exclude_file_extensions', 'debug_mode']:
                    if key in data:
                        value = str(data[key])
                        if key in ('backup_enabled', 'backup_after_scan') and value not in ('true', 'false'):
                            conn.close()
                            return jsonify({"result": "error", "message": "Valor de configuración de backup no válido"}), 400
                        if key == 'integrity_validity_hours':
                            try:
                                hours = int(value)
                                if not 1 <= hours <= 8760:
                                    raise ValueError()
                            except (TypeError, ValueError):
                                conn.close()
                                return jsonify({"result": "error", "message": "El periodo de validez debe estar entre 1 y 8760 horas."}), 400
                        c.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", (key, value))
                debug_value = str(data.get('debug_mode', '')).lower() if 'debug_mode' in data else None
                if debug_value is not None and debug_value not in ('true', 'false'):
                    conn.close()
                    return jsonify({"result": "error", "message": "Valor de modo debug no válido"}), 400
                conn.commit()
                conn.close()
                if debug_value is not None:
                    set_debug_mode(debug_value == 'true')
                if 'catalog_reconcile_interval_minutes' in data:
                    scheduler = getattr(core, 'scheduler', None)
                    if scheduler is not None:
                        scheduler.reschedule_job(
                            'periodic_catalog_reconciliation',
                            trigger='interval',
                            minutes=interval_minutes,
                        )
                return jsonify({"result": "saved"})
            for key in ['webhook_url', 'exclude_folders', 'exclude_file_extensions', 'backup_enabled', 'backup_after_scan', 'backup_destination_dir', 'integrity_validity_hours', 'catalog_reconcile_interval_minutes', 'crc_refresh_max_per_hour', 'debug_mode']:
                if key in data:
                    value = str(data[key])
                    if key == 'integrity_validity_hours':
                        try:
                            hours = int(value)
                            if not 1 <= hours <= 8760:
                                raise ValueError()
                        except (TypeError, ValueError):
                            conn.close()
                            return jsonify({"result": "error", "message": "El periodo de validez debe estar entre 1 y 8760 horas."}), 400
                    c.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", (key, value))
            if 'debug_mode' in data:
                debug_value = str(data['debug_mode']).lower()
                if debug_value not in ('true', 'false'):
                    conn.close()
                    return jsonify({"result": "error", "message": "Valor de modo debug no válido"}), 400
                c.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('debug_mode', ?)", (debug_value,))
            # Legacy interval settings are no longer accepted; weekly schedules live in /scheduler.
            c.execute("DELETE FROM config WHERE key IN ('scan_interval_hours', 'backup_verify_interval_hours')")
            if 'catalog_reconcile_interval_minutes' in data:
                c.execute("DELETE FROM config WHERE key = 'catalog_reconcile_interval_hours'")
            conn.commit()
            conn.close()
            if 'debug_mode' in data:
                set_debug_mode(debug_value == 'true')
            if 'catalog_reconcile_interval_minutes' in data:
                scheduler = getattr(core, 'scheduler', None)
                if scheduler is not None:
                    scheduler.reschedule_job(
                        'periodic_catalog_reconciliation',
                        trigger='interval',
                        minutes=interval_minutes,
                    )
            return jsonify({"result": "saved"})
        else:
            c.execute("SELECT key, value FROM config")
            cfg = dict(c.fetchall())
            if 'catalog_reconcile_interval_minutes' not in cfg:
                try:
                    cfg['catalog_reconcile_interval_minutes'] = str(
                        max(1, min(525600, int(cfg.get('catalog_reconcile_interval_hours') or 1) * 60))
                    )
                except (TypeError, ValueError):
                    cfg['catalog_reconcile_interval_minutes'] = '60'
            cfg.setdefault('crc_refresh_max_per_hour', '100')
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


    @app.route('/api/filesystem-backups', methods=['GET', 'POST'])
    def filesystem_backups_api():
        from filesystem_backup import (
            add_filesystem_backup_relation, list_filesystem_backup_relations,
            ensure_filesystem_backup_table,
        )
        ensure_filesystem_backup_table(DB_PATH)
        if request.method == 'GET':
            return jsonify({"relations": list_filesystem_backup_relations(DB_PATH)})
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({"result": "error", "message": "El cuerpo de la solicitud debe ser un objeto JSON."}), 400
        if not isinstance(data.get('dynamic_monitoring', False), bool):
            return jsonify({"result": "error", "message": "dynamic_monitoring debe ser booleano."}), 400
        for key in ('source_read_only', 'enabled'):
            if key in data and not isinstance(data[key], bool):
                return jsonify({"result": "error", "message": f"{key} debe ser booleano."}), 400
        try:
            relation_id = add_filesystem_backup_relation(
                DB_PATH,
                data.get('name'),
                data.get('source_path'),
                data.get('destination_path'),
                source_read_only=data.get('source_read_only', True),
                enabled=data.get('enabled', True),
                dynamic_monitoring=data.get('dynamic_monitoring', False),
            )
            saved_relation = next(item for item in list_filesystem_backup_relations(DB_PATH)
                                  if int(item["id"]) == relation_id)
            watcher = getattr(core, 'dynamic_catalog_watcher', None)
            refresh_ok = watcher.refresh(core._configured_source_roots()) if watcher else False
            watching = bool(saved_relation["dynamic_monitoring"] and saved_relation["enabled"] and refresh_ok)
            return jsonify({"result": "saved", "id": relation_id,
                            "dynamic_monitoring": saved_relation["dynamic_monitoring"],
                            "catalog_enabled": saved_relation["enabled"],
                            "watching": watching}), 201
        except ValueError as exc:
            return jsonify({"result": "error", "message": str(exc)}), 400
        except Exception as exc:
            # UNIQUE(source,destination) conflicts are reported as validation errors.
            if "UNIQUE constraint failed" in str(exc):
                return jsonify({"result": "error", "message": "Ya existe esa relación origen/destino."}), 409
            logger = __import__('logging').getLogger(__name__)
            logger.exception("No se pudo guardar la relación de backup")
            return jsonify({"result": "error", "message": "No se pudo guardar la relación."}), 500

    @app.route('/api/filesystem-backups/<int:relation_id>', methods=['PUT'])
    def update_filesystem_backup_api(relation_id):
        from filesystem_backup import list_filesystem_backup_relations, update_filesystem_backup_relation
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({"result": "error", "message": "El cuerpo de la solicitud debe ser un objeto JSON."}), 400
        if not isinstance(data.get('dynamic_monitoring'), bool):
            return jsonify({"result": "error", "message": "dynamic_monitoring debe ser booleano."}), 400
        relation = next((item for item in list_filesystem_backup_relations(DB_PATH)
                         if int(item["id"]) == relation_id), None)
        if relation is None:
            return jsonify({"result": "not_found"}), 404
        try:
            update_filesystem_backup_relation(
                DB_PATH, relation_id, name=relation["name"],
                source_path=relation["source_path"],
                destination_path=relation.get("destination_path"),
                source_read_only=relation.get("source_read_only", True),
                enabled=relation.get("enabled", True),
                dynamic_monitoring=data["dynamic_monitoring"],
            )
            watcher = getattr(core, 'dynamic_catalog_watcher', None)
            refresh_ok = watcher.refresh(core._configured_source_roots()) if watcher else False
            watching = bool(data["dynamic_monitoring"] and relation["enabled"] and refresh_ok)
            return jsonify({"result": "saved", "id": relation_id,
                            "dynamic_monitoring": data["dynamic_monitoring"],
                            "catalog_enabled": relation["enabled"],
                            "watching": watching})
        except (ValueError, OSError) as exc:
            return jsonify({"result": "error", "message": str(exc)}), 400
    @app.route('/api/filesystem-backups/<int:relation_id>', methods=['DELETE'])
    def delete_filesystem_backup_api(relation_id):
        from filesystem_backup import delete_filesystem_backup_relation
        if delete_filesystem_backup_relation(DB_PATH, relation_id):
            watcher = getattr(core, 'dynamic_catalog_watcher', None)
            if watcher:
                watcher.refresh(core._configured_source_roots())
            return jsonify({"result": "deleted"})
        return jsonify({"result": "not_found"}), 404


    @app.route('/api/catalog-operations/catalogs')
    def catalog_operation_catalogs():
        from filesystem_backup import ensure_filesystem_backup_table, list_filesystem_backup_relations
        operation = (request.args.get('operation') or '').strip()
        if operation not in ('backup', 'backup_verification', 'crc', 'duplicates', 'integrity'):
            return jsonify({"result": "error", "message": "Operación no válida."}), 400
        ensure_filesystem_backup_table(DB_PATH)
        relations = list_filesystem_backup_relations(DB_PATH, enabled_only=True)
        if operation in ('backup', 'backup_verification'):
            relations = [item for item in relations if item.get('destination_path')]
        return jsonify({"operation": operation, "catalogs": [
            {"id": item["id"], "name": item["name"], "has_destination": bool(item.get("destination_path"))}
            for item in relations
        ]})

    @app.route('/api/catalog-operations/tree')
    def catalog_operation_tree():
        import os
        from filesystem_backup import _configured_excluded_extensions, _configured_excluded_folders, ensure_filesystem_backup_table, list_filesystem_backup_relations
        operation = (request.args.get('operation') or '').strip()
        catalog_id = request.args.get('catalog_id', type=int)
        parent_path = (request.args.get('parent_path') or '').replace('\\\\', '/').strip('/')
        if operation not in ('backup', 'backup_verification', 'crc', 'duplicates', 'integrity') or catalog_id is None:
            return jsonify({"result": "error", "message": "Parámetros no válidos."}), 400
        if parent_path and any(part in ('.', '..') for part in parent_path.split('/')):
            return jsonify({"result": "error", "message": "Ruta de carpeta no válida."}), 400
        ensure_filesystem_backup_table(DB_PATH)
        relation = next((item for item in list_filesystem_backup_relations(DB_PATH, enabled_only=True) if item["id"] == catalog_id), None)
        if not relation:
            return jsonify({"result": "error", "message": "El catálogo ya no existe o está desactivado."}), 404
        if operation in ('backup', 'backup_verification') and not relation.get('destination_path'):
            return jsonify({"result": "error", "message": "La operación requiere un destino configurado."}), 400
        source = os.path.abspath(relation["source_path"])
        if not os.path.isdir(source):
            return jsonify({"result": "error", "message": "No se puede acceder al origen del catálogo."}), 400
        excluded_folders = _configured_excluded_folders(DB_PATH)
        excluded_extensions = _configured_excluded_extensions(DB_PATH)
        parent_abs = os.path.abspath(os.path.join(source, *parent_path.split('/'))) if parent_path else source
        if os.path.commonpath([source, parent_abs]) != source:
            return jsonify({"result": "error", "message": "La ruta solicitada queda fuera del catálogo."}), 400
        # The periodic reconciler populates this registry; the UI reads SQLite only.
        with connect_db(DB_PATH) as conn:
            rows = conn.execute(
                """SELECT filepath FROM operation_file_state
                   WHERE operation='integrity' AND relation_id=? AND destination_path=''""",
                (catalog_id,),
            ).fetchall()
        nodes_by_path = {}
        for row in rows:
            filepath = os.path.abspath(row[0])
            try:
                if os.path.commonpath([source, filepath]) != source:
                    continue
            except ValueError:
                continue
            relative = os.path.relpath(filepath, source).replace(os.sep, '/')
            if os.path.splitext(relative)[1].lower() in excluded_extensions:
                continue
            parent = os.path.dirname(relative).replace(os.sep, '/')
            if parent == parent_path:
                name = os.path.basename(relative)
                if name and name not in excluded_folders:
                    nodes_by_path[relative] = {"path": relative, "name": name, "type": "file"}
            elif parent_path and parent.startswith(parent_path + '/'):
                dirname = parent[len(parent_path)+1:].split('/', 1)[0]
                child_path = parent_path + '/' + dirname
                if dirname and dirname not in excluded_folders:
                    nodes_by_path[child_path] = {"path": child_path, "name": dirname, "type": "directory"}
            elif not parent_path and parent:
                dirname = parent.split('/', 1)[0]
                if dirname and dirname not in excluded_folders:
                    nodes_by_path[dirname] = {"path": dirname, "name": dirname, "type": "directory"}
        nodes = sorted(nodes_by_path.values(), key=lambda node: (node["type"] != "directory", node["name"].lower()))
        return jsonify({"catalog_id": catalog_id, "catalog_name": relation["name"], "parent_path": parent_path, "nodes": nodes})

    @app.route('/api/catalog-operations/enqueue', methods=['POST'])
    def enqueue_catalog_operation():
        from filesystem_backup import ensure_filesystem_backup_table, list_filesystem_backup_relations
        data = request.get_json(silent=True) or {}
        operation = str(data.get('operation') or '').strip()
        raw_ids = data.get('catalog_ids')
        if operation not in ('backup', 'backup_verification', 'crc', 'duplicates', 'integrity'):
            return jsonify({"result": "error", "message": "Operación no válida."}), 400
        if not isinstance(raw_ids, list) or not raw_ids:
            return jsonify({"result": "error", "message": "Selecciona al menos un catálogo."}), 400
        try:
            catalog_ids = list(dict.fromkeys(int(value) for value in raw_ids))
        except (TypeError, ValueError):
            return jsonify({"result": "error", "message": "Selección de catálogos no válida."}), 400
        ensure_filesystem_backup_table(DB_PATH)
        relations = list_filesystem_backup_relations(DB_PATH, enabled_only=True)
        by_id = {item["id"]: item for item in relations}
        if any(catalog_id not in by_id for catalog_id in catalog_ids):
            return jsonify({"result": "error", "message": "Un catálogo seleccionado ya no existe o está desactivado. Vuelve a seleccionar."}), 409
        selected = [by_id[catalog_id] for catalog_id in catalog_ids]
        if operation in ('backup', 'backup_verification') and any(not item.get('destination_path') for item in selected):
            return jsonify({"result": "error", "message": "La operación requiere destino en todos los catálogos seleccionados."}), 400
        raw_selected = data.get('selected_paths', {})
        raw_excluded = data.get('excluded_paths', {})
        if not isinstance(raw_selected, dict) or not isinstance(raw_excluded, dict):
            return jsonify({"result": "error", "message": "La selección de ficheros no es válida."}), 400
        def validate_path_map(raw_map):
            cleaned = {}
            for key, entries in raw_map.items():
                try:
                    catalog_id = int(key)
                except (TypeError, ValueError):
                    raise ValueError("Identificador de catálogo no válido.")
                if catalog_id not in catalog_ids or not isinstance(entries, list):
                    raise ValueError("La selección de rutas no corresponde a los catálogos elegidos.")
                clean_entries = []
                for entry in entries:
                    if not isinstance(entry, dict) or entry.get('type') not in ('file', 'directory') or not isinstance(entry.get('path'), str):
                        raise ValueError("Entrada de ruta no válida.")
                    path = entry['path'].replace(chr(92), '/')
                    parts = path.split('/')
                    is_catalog_root = path == '' and entry['type'] == 'directory'
                    if (not is_catalog_root and (
                            not path or path.startswith('/')
                            or any(part in ('', '.', '..') for part in parts)
                            or ':' in parts[0]
                    )):
                        raise ValueError("La selección contiene una ruta no válida.")
                    clean_entries.append({"path": path, "type": entry['type']})
                cleaned[str(catalog_id)] = clean_entries
            return cleaned
        try:
            selected_paths = validate_path_map(raw_selected)
            excluded_paths = validate_path_map(raw_excluded)
        except ValueError as exc:
            return jsonify({"result": "error", "message": str(exc)}), 400
        if any(str(catalog_id) not in selected_paths or not selected_paths[str(catalog_id)] for catalog_id in catalog_ids):
            return jsonify({"result": "error", "message": "Selecciona al menos una carpeta o fichero por catálogo."}), 400
        labels = [item["name"] for item in selected]
        titles = {
            "backup": "Backup de catálogos",
            "backup_verification": "Verificación de backups por catálogo",
            "crc": "Comprobación CRC de catálogos",
            "duplicates": "Búsqueda de duplicados en catálogos",
            "integrity": "Comprobación de integridad por catálogo",
        }
        try:
            if operation == "crc":
                # CRC refresh is a single global task per catalog, never one task
                # per file. The worker reuses valid CRCs and recalculates stale ones.
                tasks = [
                    task_manager.submit(
                        "catalog_operation",
                        f"Refrescando CRCs de catálogo: {item['name']}",
                        catalog_name=item["name"],
                        payload={"operation": "crc", "catalog_ids": [item["id"]],
                                 "catalog_names": [item["name"]],
                                 "selected_paths": {str(item["id"]): selected_paths[str(item["id"])]},
                                 "excluded_paths": {str(item["id"]): excluded_paths.get(str(item["id"]), [])}},
                    )
                    for item in selected
                ]
                return jsonify({"result": "queued", "task": tasks[0], "tasks": tasks}), 202
            if operation == "backup":
                task = task_manager.submit(
                    "backup", titles[operation],
                    catalog_name=", ".join(labels),
                    payload={"selected_paths": selected_paths, "excluded_paths": excluded_paths},
                )
            elif operation == "backup_verification":
                task = task_manager.submit(
                    "backup_verification", titles[operation],
                    catalog_name=", ".join(labels),
                    payload={"selected_paths": selected_paths, "excluded_paths": excluded_paths},
                )
            else:
                task = task_manager.submit(
                    "catalog_operation", titles[operation],
                    catalog_name=", ".join(labels),
                    payload={"operation": operation, "catalog_ids": catalog_ids, "catalog_names": labels,
                             "selected_paths": selected_paths, "excluded_paths": excluded_paths},
                )
            return jsonify({"result": "queued", "task": task}), 202
        except ValueError as exc:
            return jsonify({"result": "error", "message": str(exc)}), 400

    @app.route('/api/filesystem-file-types', methods=['GET', 'POST'])
    def filesystem_file_types_api():
        from filesystem_backup import list_file_type_extensions, save_file_type_extensions
        if request.method == 'GET':
            return jsonify({"categories": list_file_type_extensions(DB_PATH)})
        data = request.get_json(silent=True) or {}
        try:
            categories = save_file_type_extensions(DB_PATH, data.get('categories', {}))
            return jsonify({"result": "saved", "categories": categories})
        except ValueError as exc:
            return jsonify({"result": "error", "message": str(exc)}), 400
