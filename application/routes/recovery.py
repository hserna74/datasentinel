"""HTTP endpoint for the on-demand, isolated backup recovery drill."""


def register_recovery_routes(app, core):
    jsonify = core.jsonify
    request = core.request
    DB_PATH = core.DB_PATH
    from backup_recovery import run_recovery_drill

    @app.route("/api/backup/recovery-test", methods=["POST"])
    def backup_recovery_test():
        """Copy a small manifest sample into a temporary sandbox and verify recovery."""
        payload = request.get_json(silent=True) or {}
        try:
            max_files = int(payload.get("max_files", 10))
            if not 1 <= max_files <= 25:
                raise ValueError("max_files must be between 1 and 25")
            result = run_recovery_drill(DB_PATH, max_files=max_files)
        except ValueError as exc:
            return jsonify({"result": "invalid_request", "message": str(exc)}), 400
        except Exception:
            core.logger.exception("Backup recovery drill failed")
            return jsonify({
                "result": "error",
                "message": "No se pudo completar la prueba de recuperación. Consulta los registros.",
            }), 500
        return jsonify(result), (200 if result["result"] in ("completed", "no_manifest_entries") else 207)
