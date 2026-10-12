"""Rutas de una funcionalidad extraídas de app.py durante la refactorización."""
import sys
_app_module = sys.modules.get("app") or sys.modules.get("__main__")
app = _app_module.app
from flask import jsonify, request
from logging_setup import LOG_PATH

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


