"""Rutas de eventos estructurados y consulta eficiente de logs."""

def _read_log_tail(path, limit, *, chunk_size=8192, max_bytes=1_048_576):
    """Read only the end of a log file, with a bounded memory footprint."""
    limit = max(1, int(limit))
    chunk_size = max(1, int(chunk_size))
    max_bytes = max(chunk_size, int(max_bytes))
    chunks = []
    bytes_read = 0

    with open(path, "rb") as log_file:
        log_file.seek(0, 2)
        position = log_file.tell()
        newline_count = 0
        while position > 0 and bytes_read < max_bytes:
            amount = min(chunk_size, position, max_bytes - bytes_read)
            position -= amount
            log_file.seek(position)
            chunk = log_file.read(amount)
            chunks.append(chunk)
            bytes_read += len(chunk)
            newline_count += chunk.count(b"\n")
            if newline_count >= limit + 1:
                break

    content = b"".join(reversed(chunks))
    lines = content.decode("utf-8", errors="replace").splitlines(keepends=True)
    return lines[-limit:]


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
            # Read a larger bounded candidate window before filtering. Otherwise
            # a noisy DEBUG stream can hide older ERROR entries from the result.
            lines = _read_log_tail(LOG_PATH, 5000)
        except OSError:
            lines = []

        severity = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
        if level not in {"ALL", "DEBUG"}:
            threshold = severity[level]
            lines = [
                line for line in lines
                if (matched := next(
                    (name for name in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
                     if f" {name} " in line),
                    None,
                )) and severity[matched] >= threshold
            ]
        lines = lines[-limit:]
        return jsonify({"lines": lines, "count": len(lines)})
