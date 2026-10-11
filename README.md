# Synology Photo Checker

Flask application for checking photo-library integrity and managing verified backups on Synology NAS.

## Language

Set `APP_LANGUAGE` to `es` or `en`. If the variable is absent or invalid, the interface defaults to English. Restart/recreate the container after changing the environment.

## Integrity and backup behaviour

- Image validation is performed during scans.
- Backups are written to a temporary file in the destination directory, verified with CRC32, then atomically replaced. A failed copy therefore does not overwrite the previous good backup.
- Exact duplicate detection is on demand and groups files by CRC32 and size; it does not perform perceptual/visual matching.
- CRC32 is a fast integrity/duplicate signal, not a cryptographic proof against deliberate collisions.
- The health endpoint is available at `/api/health`; exact duplicate results are available at `/api/duplicates`.
- Restoring a file from backup is an explicit action. The current file is moved into the quarantine folder, the backup is CRC-verified, and the action is recorded in SQLite.

## Data persistence

Keep the `./data:/data` volume mounted. Database schema changes are applied additively so existing history is preserved.

## Tests

Run `python -m unittest discover -s tests -v`.
