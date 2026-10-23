"""Rutas de eventos estructurados y consulta de logs."""

def register_observability_routes(app, core):
    sqlite3 = core.sqlite3
    logger = core.logger
    DB_PATH = core.DB_PATH
    ensure_events_table = core.ensure_events_table
    query_events = core.query_events
    request = core.request
    jsonify = core.jsonify
    LOG_PATH = core.LOG_PATH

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
        level = request.args.get("level", "INFO").strip().upper()
        allowed_levels = {"ALL", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if level not in allowed_levels:
            return jsonify({"error": "invalid log level"}), 400
        try:
            with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as log_file:
                # Keep the endpoint bounded even when the log file has grown large.
                lines = log_file.readlines()[-limit:]
        except OSError:
            lines = []

        # Treat the selected level as a minimum severity threshold. DEBUG and
        # ALL preserve the full diagnostic view for backwards compatibility.
        severity = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
        if level not in {"ALL", "DEBUG"}:
            threshold = severity[level]
            filtered = []
            for line in lines:
                matched_level = next(
                    (name for name in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
                     if f" {name} " in line),
                    None,
                )
                if matched_level and severity[matched_level] >= threshold:
                    filtered.append(line)
            lines = filtered

        lines = lines[-limit:]
        return jsonify({"lines": lines, "count": len(lines)})
