# Synology Photo Checker

Flask application for checking photo-library integrity and managing verified backups on Synology NAS.

## Language

Set `APP_LANGUAGE` to `es` or `en`. If the variable is absent or invalid, the interface defaults to English. Restart/recreate the container after changing the environment.

## Integrity and backup behaviour

- Image validation is performed during scans. Videos are checked structurally with `ffprobe` (metadata/container validation, not a full frame-by-frame decode).
- Backups are written to a temporary file in the destination directory, verified with CRC32, then atomically replaced. A failed copy therefore does not overwrite the previous good backup.
- Optional version retention is configured with `BACKUP_KEEP_VERSIONS` (default `0`, disabled). When enabled, prior destination files are preserved under `.versions/` before being replaced.
- Exact duplicate detection is on demand and groups files by CRC32 and size; it does not perform perceptual/visual matching.
- CRC32 is a fast integrity/duplicate signal, not a cryptographic proof against deliberate collisions.
- The health endpoint is available at `/api/health`; exact duplicate results are available at `/api/duplicates`; backup run history is available at `/api/backups/history?limit=10` (limit 1–100).
- Restoring a file from backup is an explicit action. The current file is moved into the quarantine folder, the backup is checked against a persisted CRC manifest created by a successful backup run, and the action is recorded in SQLite. Existing backup files become eligible for verified restoration after the application records them in a successful backup run.

## Read-only mode

Set `READ_ONLY_MODE: "true"` in Docker Compose to disable backup writes, quarantine, restoration and configuration changes. Scanning still updates the application database so the health report remains useful. Set it to `false` to enable normal operations.

## Data persistence

Keep the `./data:/data` volume mounted. Database schema changes are applied additively so existing history is preserved.

## Tests

Run `python -m unittest discover -s tests -v`.

## License and permitted use

Synology Photo Checker is available free of charge for **non-commercial use only**, under the custom license in [`LICENSE`](LICENSE).

You may use, modify, and share the project for non-commercial purposes under that license. **Commercial use requires prior written permission** from the copyright holder. This includes selling or commercially redistributing the software, incorporating it into a paid product, or offering it as part of a paid hosting or managed service. Uses by or on behalf of a business may also require permission; consult the license for the definition and examples.

Third-party dependencies remain subject to their own licenses. The non-commercial restriction in this project's license does not override those terms.

