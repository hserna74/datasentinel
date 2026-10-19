"""Aggregate read-only health summary for the backup and integrity dashboard."""


def register_health_center_routes(app, core):
    connect_db = core.connect_db
    DB_PATH = core.DB_PATH
    jsonify = core.jsonify
    render_template = core.render_template
    os = core.os

    @app.route("/health-center")
    def health_center_page():
        return render_template("health_center.html", active_page="health-center")

    @app.route("/api/health-center")
    def health_center_status():
        """Summarize persisted scan and backup evidence without starting work or changing files."""
        with connect_db(DB_PATH) as conn:
            photo_counts = {
                row[0]: row[1]
                for row in conn.execute(
                    "SELECT UPPER(COALESCE(status, 'UNKNOWN')), COUNT(*) FROM photos GROUP BY UPPER(COALESCE(status, 'UNKNOWN'))"
                ).fetchall()
            }
            latest_scan_row = conn.execute("""
                SELECT id, start_time, end_time, total_scanned, corrupt_count,
                       missing_count, status
                FROM scans ORDER BY id DESC LIMIT 1
            """).fetchone()
            latest_backup_row = conn.execute("""
                SELECT id, start_time, end_time, status, copied_count,
                       skipped_count, error_count, detail
                FROM backup_runs ORDER BY id DESC LIMIT 1
            """).fetchone()
            manifest_count = conn.execute(
                "SELECT COUNT(*) FROM backup_manifest"
            ).fetchone()[0]
            latest_verification_row = conn.execute("""
                SELECT id, start_time, end_time, status, total_count, verified_count,
                       missing_count, mismatch_count, error_count, detail
                FROM backup_verification_runs ORDER BY id DESC LIMIT 1
            """).fetchone()

        scan_fields = ["id", "start_time", "end_time", "total_scanned",
                       "corrupt_count", "missing_count", "status"]
        backup_fields = ["id", "start_time", "end_time", "status", "copied_count",
                         "skipped_count", "error_count", "detail"]
        verification_fields = ["id", "start_time", "end_time", "status", "total_count",
                               "verified_count", "missing_count", "mismatch_count",
                               "error_count", "detail"]
        latest_scan = dict(zip(scan_fields, latest_scan_row)) if latest_scan_row else None
        latest_backup = dict(zip(backup_fields, latest_backup_row)) if latest_backup_row else None
        latest_verification = (
            dict(zip(verification_fields, latest_verification_row))
            if latest_verification_row else None
        )

        corrupt = int(photo_counts.get("CORRUPT", 0))
        missing = int(photo_counts.get("MISSING", 0))
        backup_errors = int((latest_backup or {}).get("error_count") or 0)
        verification_issues = 0
        if latest_verification:
            verification_issues = sum(
                int(latest_verification.get(key) or 0)
                for key in ("missing_count", "mismatch_count", "error_count")
            )
        destination = os.path.isdir("/media/backup")
        if corrupt or missing or verification_issues:
            state = "critical"
        elif not latest_verification or not manifest_count or not destination or backup_errors:
            state = "warning"
        else:
            state = "healthy"

        return jsonify({
            "state": state,
            "files": {
                "total": sum(int(value or 0) for value in photo_counts.values()),
                "ok": int(photo_counts.get("OK", 0)),
                "corrupt": corrupt,
                "missing": missing,
            },
            "backup": {
                "manifest_files": int(manifest_count or 0),
                "destination_accessible": destination,
                "latest_run": latest_backup,
            },
            "verification": latest_verification,
            "latest_scan": latest_scan,
        })
