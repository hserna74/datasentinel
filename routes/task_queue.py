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

    @app.route("/api/tasks/cancel-all", methods=["POST"])
    def api_cancel_all_tasks():
        return jsonify(manager.cancel_all())

    @app.route("/api/tasks/<task_id>/cancel", methods=["POST"])
    def api_cancel_task(task_id):
        try:
            return jsonify({"result": "cancellation_requested",
                            "task": manager.cancel(task_id)})
        except TaskNotFound:
            return jsonify({"result": "not_found", "message": "No existe esa tarea."}), 404
