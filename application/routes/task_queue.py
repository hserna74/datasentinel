"""API and HMI routes for the persistent central task queue."""

def register_task_queue_routes(app, core):
    manager = core.task_manager
    request = core.request
    jsonify = core.jsonify
    render_template = core.render_template
    TaskNotFound = core.TaskNotFound

    @app.route("/tasks")
    def task_queue_page():
        return render_template("tasks.html", active_page="tasks")

    @app.route("/api/tasks")
    def api_tasks():
        try:
            limit = int(request.args.get("limit", "200"))
        except (TypeError, ValueError):
            return jsonify({"error": "invalid_limit"}), 400
        active = manager.list_tasks(active_only=True, limit=limit)
        history = [task for task in manager.list_tasks(active_only=False, limit=limit)
                   if task["status"] not in ("pending", "running")]
        return jsonify({"active": active, "history": history})

    @app.route("/api/tasks/<task_id>/detail")
    def api_task_detail(task_id):
        try:
            task = manager.get(task_id)
        except TaskNotFound:
            return jsonify({"result": "not_found", "message": "No existe esa tarea."}), 404

        detail = {
            "task": task,
            "files": manager.list_file_results(task_id),
            "executions": [],
        }
        # Some catalogue operations return structured per-file issues in result_json.
        # Surface those in the same task detail without writing a second history.
        result = task.get("result") or {}
        result_issues = result.get("issues", []) if isinstance(result, dict) else []
        for issue in result_issues:
            if not isinstance(issue, dict):
                continue
            filepath = issue.get("filepath") or issue.get("path")
            if not filepath:
                continue
            catalog_name = issue.get("catalog") or issue.get("catalog_name") or ""
            issue_row = {
                "filepath": str(filepath),
                "catalog_name": catalog_name,
                "status": issue.get("status") or ("ERROR" if issue.get("error") else "ISSUE"),
                "detail": issue.get("detail") or issue.get("error") or "",
                "updated_at": task.get("finished_at") or task.get("started_at"),
            }
            existing = next((row for row in detail["files"]
                             if row.get("filepath") == str(filepath)
                             and (row.get("catalog_name") or "") == catalog_name), None)
            if existing is None:
                detail["files"].append(issue_row)
            else:
                existing.update(issue_row)
        refs = manager.list_execution_refs(task_id)
        with core.connect_db(core.DB_PATH) as conn:
            # This endpoint serializes SQLite rows with dict(row); request named columns.
            conn.row_factory = core.sqlite3.Row
            for ref in refs:
                item = {"type": ref["ref_type"], "id": ref["ref_id"], "files": []}
                if ref["ref_type"] == "scan":
                    row = conn.execute(
                        "SELECT start_time, end_time, status, total_scanned, corrupt_count, missing_count, duration_seconds FROM scans WHERE id=?",
                        (int(ref["ref_id"]),),
                    ).fetchone()
                    if row:
                        item["summary"] = dict(row)
                    rows = conn.execute(
                        "SELECT filepath, status, error, last_checked FROM scan_issues WHERE scan_id=? ORDER BY filepath COLLATE NOCASE",
                        (int(ref["ref_id"]),),
                    ).fetchall()
                    item["files"] = [dict(row) for row in rows]
                elif ref["ref_type"] == "backup":
                    row = conn.execute(
                        "SELECT start_time, end_time, status, copied_count, skipped_count, error_count, detail FROM backup_runs WHERE id=?",
                        (int(ref["ref_id"]),),
                    ).fetchone()
                    if row:
                        item["summary"] = dict(row)
                elif ref["ref_type"] == "backup_verification":
                    row = conn.execute(
                        "SELECT start_time, end_time, status, total_count, verified_count, missing_count, mismatch_count, error_count, detail FROM backup_verification_runs WHERE id=?",
                        (int(ref["ref_id"]),),
                    ).fetchone()
                    if row:
                        item["summary"] = dict(row)
                    rows = conn.execute(
                        "SELECT filepath, backup_path, status, expected_crc32, actual_crc32, detail, checked_at FROM backup_verification_issues WHERE run_id=? ORDER BY filepath COLLATE NOCASE",
                        (int(ref["ref_id"]),),
                    ).fetchall()
                    item["files"] = [dict(row) for row in rows]
                detail["executions"].append(item)
        return jsonify(detail)

    @app.route("/api/tasks/cancel-all", methods=["POST"])
    def api_cancel_all_tasks():
        return jsonify(manager.cancel_all())

    @app.route("/api/tasks/history", methods=["DELETE"])
    def api_clear_task_history():
        deleted = manager.clear_history()
        return jsonify({"result": "cleared", "deleted": deleted})

    @app.route("/api/tasks/<task_id>/cancel", methods=["POST"])
    def api_cancel_task(task_id):
        try:
            return jsonify({"result": "cancellation_requested",
                            "task": manager.cancel(task_id)})
        except TaskNotFound:
            return jsonify({"result": "not_found", "message": "No existe esa tarea."}), 404
