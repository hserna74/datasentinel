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


## Registro de actividad y notificaciones por correo

La aplicación mantiene un registro rotativo en /data/logs/photo_checker.log (hasta cuatro archivos de aproximadamente 1 MB cada uno). Puede consultarse desde la sección Registro de actividad del panel web. La API /api/logs limita la respuesta a 500 líneas como máximo.

El correo está desactivado por defecto. Para habilitarlo, configura estas variables en docker-compose.yml y recrea el contenedor:

| Variable | Descripción |
|---|---|
| EMAIL_NOTIFICATIONS | true para activar los correos; por defecto false. |
| EMAIL_ONLY_ON_ISSUES | true (por defecto) envía solo si hay archivos corruptos/desaparecidos o errores de backup. Usa false para recibir todos los resúmenes. |
| SMTP_HOST | Servidor SMTP, por ejemplo smtp.gmail.com. |
| SMTP_PORT | Puerto SMTP: normalmente 587 con STARTTLS o 465 con SSL implícito. |
| SMTP_USE_TLS | Usa STARTTLS en puertos distintos de 465; por defecto true. |
| SMTP_USERNAME | Usuario SMTP, normalmente la dirección de correo completa. |
| SMTP_PASSWORD | Contraseña SMTP o contraseña de aplicación. No se muestra en los logs. |
| SMTP_FROM | Remitente; si se deja vacío se usa SMTP_USERNAME. |
| SMTP_TO | Destinatarios separados por comas. |

Ejemplo para Gmail: SMTP_HOST=smtp.gmail.com, puerto 587, STARTTLS activado y una contraseña de aplicación (no la contraseña habitual de la cuenta). Si el envío falla, el error queda registrado y no interrumpe el análisis ni la copia de seguridad.

Los logs pueden incluir nombres y rutas de archivos para facilitar el diagnóstico. Expón la interfaz web solo a usuarios de confianza.
## License and permitted use

Synology Photo Checker is available free of charge for **non-commercial use only**, under the custom license in [`LICENSE`](LICENSE).

You may use, modify, and share the project for non-commercial purposes under that license. **Commercial use requires prior written permission** from the copyright holder. This includes selling or commercially redistributing the software, incorporating it into a paid product, or offering it as part of a paid hosting or managed service. Uses by or on behalf of a business may also require permission; consult the license for the definition and examples.

Third-party dependencies remain subject to their own licenses. The non-commercial restriction in this project's license does not override those terms.

