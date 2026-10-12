"""Rutas de una funcionalidad extraídas de app.py durante la refactorización."""
import sys
_app_module = sys.modules.get("app") or sys.modules.get("__main__")
app = _app_module.app
import csv
import io
import os
import sqlite3
from flask import jsonify, Response, request
DB_PATH = _app_module.DB_PATH
is_path_in_media = _app_module.is_path_in_media
is_read_only_mode = _app_module.is_read_only_mode
from modules.crc_checker import get_or_calculate_crc32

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
                crc = get_or_calculate_crc32(filepath, cached_crc, saved_mtime, saved_size, conn)
                if not crc:
                    errors += 1
                    continue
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


