"""Rutas de una funcionalidad extraídas de app.py durante la refactorización."""
import sys
_app_module = sys.modules.get("app") or sys.modules.get("__main__")
app = _app_module.app
import csv
import io
import sqlite3
from datetime import datetime, timedelta
from flask import jsonify, Response, request
DB_PATH = _app_module.DB_PATH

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


