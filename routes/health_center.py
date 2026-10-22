"""Aggregate health summary for the backup and integrity dashboard."""


def verification_freshness(latest_verification, max_age_hours, now=None):
    """Return freshness metadata for a saved verification without starting work."""
    from datetime import datetime

    result = {"is_stale": False, "age_hours": None, "max_age_hours": max_age_hours}
    if not latest_verification:
        return result
    timestamp = latest_verification.get("end_time") or latest_verification.get("start_time")
    if not timestamp:
        result["is_stale"] = True
        return result
    try:
        verified_at = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
        current = now or (datetime.now(verified_at.tzinfo) if verified_at.tzinfo else datetime.now())
        result["age_hours"] = round(max(0.0, (current - verified_at).total_seconds() / 3600), 2)
        result["is_stale"] = result["age_hours"] > max_age_hours
    except (TypeError, ValueError, OverflowError):
        # Unparseable dates must never be treated as fresh.
        result["is_stale"] = True
    return result


def register_health_center_routes(app, core):
    connect_db = core.connect_db
    DB_PATH = core.DB_PATH
    jsonify = core.jsonify
    render_template = core.render_template
    get_config = core.get_config
    os = core.os

    @app.route("/health-center")
    def health_center_page():
        return render_template("health_center.html", active_page="health-center")

    @app.route("/api/health-center")
    def health_center_status():
        """Summarize persisted scan and backup evidence without starting checks or touching media files."""
        # The verification tables are created lazily by the verification subsystem.
        from backup_verification import ensure_verification_tables
        ensure_verification_tables(DB_PATH)

        destination_path = get_config("backup_destination_dir") or "/media/backup"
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
        destination_accessible = os.path.isdir(destination_path)

        # A successful but very old verification is not evidence of current backup health.
        # Configure the threshold in hours; default to one week and fall back safely.
        try:
            max_verification_age_hours = int(os.getenv("DATASENTINEL_MAX_VERIFICATION_AGE_HOURS", "168"))
            if not 1 <= max_verification_age_hours <= 8760:
                raise ValueError("verification age threshold out of range")
        except (TypeError, ValueError):
            max_verification_age_hours = 168
        freshness = verification_freshness(latest_verification, max_verification_age_hours)
        verification_age_hours = freshness["age_hours"]
        verification_is_stale = freshness["is_stale"]
        failed_backup = bool(latest_backup and str(latest_backup.get("status", "")).upper() in {"ERROR", "FAILED"})
        failed_verification = bool(
            latest_verification
            and str(latest_verification.get("status", "")).upper() in {"ERROR", "FAILED", "INTERRUPTED", "CANCELLED"}
        )
        if corrupt or missing or verification_issues or failed_backup or failed_verification:
            state = "critical"
        elif not latest_scan or not latest_verification or not manifest_count or not destination_accessible or backup_errors or verification_is_stale:
            state = "warning"
        else:
            state = "healthy"

        # Machine-readable diagnostic codes let the UI and future alert channels share
        # the same evidence without triggering any scans or touching media files.
        diagnostics = []
        def diagnose(code, severity, detail):
            diagnostics.append({"code": code, "severity": severity, "detail": detail})

        if corrupt or missing:
            diagnose("integrity_issues", "critical",
                     {"corrupt": corrupt, "missing": missing})
        if verification_issues:
            diagnose("verification_issues", "critical", {"count": verification_issues})
        if failed_backup or backup_errors:
            diagnose("backup_run_issues", "critical" if failed_backup else "warning",
                     {"status": (latest_backup or {}).get("status"),
                      "errors": backup_errors})
        if not destination_accessible:
            diagnose("destination_unavailable", "warning", {"path": destination_path})
        if not latest_scan:
            diagnose("no_integrity_scan", "warning", {})
        if not latest_backup:
            diagnose("no_backup_run", "warning", {})
        if not manifest_count:
            diagnose("empty_manifest", "warning", {})
        if not latest_verification:
            diagnose("no_backup_verification", "warning", {})
        elif verification_is_stale:
            diagnose("verification_overdue", "warning", {
                "age_hours": verification_age_hours,
                "max_age_hours": max_verification_age_hours,
            })

        return jsonify({
            "state": state,
            "diagnostics": diagnostics,
            "files": {
                "total": sum(int(value or 0) for value in photo_counts.values()),
                "ok": int(photo_counts.get("OK", 0)),
                "corrupt": corrupt,
                "missing": missing,
            },
            "backup": {
                "destination_path": destination_path,
                "manifest_files": int(manifest_count or 0),
                "destination_accessible": destination_accessible,
                "latest_run": latest_backup,
            },
            "verification": latest_verification,
            "verification_freshness": freshness,
            "latest_scan": latest_scan,
        })
