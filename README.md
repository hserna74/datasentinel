# DataSentinel 🛡️

**Media Integrity and Availability Toolkit**

## 💡 Why DataSentinel?

DataSentinel started with a personal need.

I have a collection of more than 25,000 photos and over 1,000 personal videos. Over time, I occasionally discovered that some files had become corrupted or had gone missing. The biggest concern was not just finding these problems, but discovering them too late, when recovering the original files could be difficult or even impossible.

I wanted a way to monitor my collection, regularly verify file integrity, check backups, and receive notifications when something went wrong. My goal was simple: **detect problems early, while there is still enough time and enough recovery options to fix them.**

That is why I built DataSentinel: to make data integrity checks and backup verification part of a proactive routine rather than something you only think about after discovering data loss.

What began as a tool to protect my personal photo and video collection is evolving into a broader toolkit for file integrity verification, backup monitoring, and data availability across Docker-compatible environments.

**Because finding a problem early can make the difference between recovering your data and losing it for good.**



DataSentinel is a Docker-based toolkit for media integrity verification, backup monitoring, and data availability management. It helps users identify potentially corrupted or missing media files, verify backup copies, manage recovery operations, and monitor data integrity through a web interface available in English and Spanish.

Designed for Docker environments, including Synology NAS, DataSentinel aims to support a broader range of data integrity and backup verification workflows beyond photo libraries.

**Your data. Verified. Always within reach.**

## 🌟 Key Features

### MediaFile Integrity Verification

- Validates supported image formats, including JPEG, PNG, WebP, TIFF, BMP, and HEIC/HEIF.
- Supports selected RAW image formats, depending on the installed validation utilities.
- Detects potentially corrupted or unreadable files.
- Records file metadata, including modification time (`mtime`) and file size, to support efficient scanning.

### Efficient Scanning and History

- Uses SQLite to store application data and scan history.
- Records scan activity and operation results.
- Helps reduce unnecessary reprocessing when the scanning workflow determines that files have not changed.
- Provides historical information for monitoring and troubleshooting.

### Backup Integrity Verification

- Verifies backup files using CRC32 checksums and file metadata.
- Identifies missing files and potential discrepancies between source and backup locations.
- Records backup operations, progress, and results.
- Supports quarantine management for applicable files and operations.

**Note:** CRC32 can help detect accidental corruption, but it is not a cryptographically secure mechanism for detecting malicious tampering.

### Backup Restoration

- Supports restoration from backups that have passed the application's verification checks.
- Helps reduce the risk of restoring damaged or unverified copies.
- Provides recovery-related information where supported by the installed version.

Always maintain an independent backup before performing restoration or recovery operations. See [Recovery drill](docs/RECOVERY_DRILL.md) for the bounded, isolated recovery test available from the health center.

### Duplicate Detection

- Identifies potential duplicate files using CRC32 checksums and file sizes.
- Provides duplicate reports in CSV format.
- Requires explicit confirmation before deleting duplicates, where deletion is supported.

Files with matching CRC32 checksums and sizes should be reviewed before deletion. These values alone do not guarantee that files are identical.

### Statistics and Reporting

Depending on the installed version and available history, the web interface can provide:

- Scan and backup history.
- Corrupted and missing file counts.
- Backup verification results and errors.
- Operation durations and recovery activity.
- Historical statistics and date filters.
- CSV exports for supported reports.

### Web Interface and Monitoring

Depending on the installed version, the interface may provide:

- Scan progress and execution status.
- Event and log viewing.
- Diagnostic information and supported image previews.
- Backup verification results.
- Quarantine management.
- Configurable scanning and backup settings.
- Incident report exports.

### Language Support

- English interface.
- Spanish interface.

### Docker Compatibility

- Designed for Docker-compatible environments.
- Suitable for deployment through Synology Container Manager.
- Supports persistent application data through mounted volumes.
- Allows source directories to be mounted read-only where appropriate.
- Provides configurable container settings according to the installed version.

## 🚀 Getting Started

### Requirements

- Docker Engine with Docker Compose support, or Synology Container Manager.
- Access to the directories you want to scan and the locations used for backups.
- Sufficient storage for application data, scan history, and backup operations.
- A published DataSentinel image tag that has been tested in your environment.

### Docker Compose

Create a file named `docker-compose.yml`:

```yaml
services:
  datasentinel:
    image: hserna74/datasentinel:1.0
    container_name: datasentinel

    environment:
      APP_LANGUAGE: en
      READ_ONLY_MODE: "false"
      DATASENTINEL_BACKUP_CACHE_TTL_SECONDS: "604800"

    volumes:
      # Source photo or data directory.
      - /volume1/photo:/media/photos:ro

      # Backup directory.
      - /volume1/photo-backups:/media/backup

      # Persistent application data and SQLite database.
      - /volume1/docker/datasentinel/data:/data

    ports:
      - "8085:5000"

    restart: unless-stopped
```

Replace the example host paths with the actual directories on your system.

**Important:** Confirm that the image tag, container paths, environment variables, and port mapping match the application version you deploy. These values are based on the previous configuration and must be validated against the DataSentinel image before use.

### Start DataSentinel

From the directory containing `docker-compose.yml`, run:

```bash
docker compose pull
docker compose up -d
```

Check the container status:

```bash
docker compose ps
```

View the application logs:

```bash
docker compose logs --tail=100 datasentinel
```

If the application starts successfully and the configured port is correct, open the following address in your browser:

```text
http://YOUR_SERVER_IP:8085
```

Replace `YOUR_SERVER_IP` with the IP address or hostname of your Docker host.

### Read-Only Access

The example mounts the source directory using `:ro`:

```yaml
- /volume1/photo:/media/photos:ro
```

This prevents the container from writing to that mounted source directory.

The Docker mount setting and the application's `READ_ONLY_MODE` setting are separate controls. Review both before enabling operations that modify, delete, restore, or move files.

### Persistent Data

The example stores application data under:

```text
/volume1/docker/datasentinel/data
```

This host directory is mounted into the container at `/data`. Confirm that the application stores its database and other persistent files at the expected location.

Back up application data regularly and test recovery procedures before relying on them.

## ⚙️ Configuration

Configuration options depend on the installed release.

| Setting | Purpose |
|---|---|
| `APP_LANGUAGE` | Selects the interface language when supported. |
| `READ_ONLY_MODE` | Controls the application's read-only behavior when implemented by the installed version. |
| `DATASENTINEL_BACKUP_CACHE_TTL_SECONDS` | Maximum age for reusing incremental backup results when source and destination size and modification time match. Defaults to `604800` (7 days); set to `0` to force full CRC checks on every backup run. Expiry triggers fresh CRC checks the next time a backup runs. |
| `volumes` | Defines access to source data, backup locations, and persistent application data. |
| `ports` | Maps the host port to the application's container port. |
| `restart` | Configures the container restart policy. |

The incremental backup cache avoids rereading file contents while the source and destination file size and modification timestamp remain unchanged. The cache expires after the configured window, and the next backup run performs fresh CRC checks. Because metadata alone cannot detect a change that deliberately preserves both size and timestamp, set `DATASENTINEL_BACKUP_CACHE_TTL_SECONDS: "0"` when full content checks on every run are required.

Do not assume that an environment variable is supported merely because it appears in an example. Confirm its implementation before relying on it.

## 📧 Optional Email Notifications

DataSentinel supports optional SMTP email summaries for integrity scans and backup runs. Email delivery is disabled by default and is configured through Docker environment variables:

| Variable | Purpose | Example |
|---|---|---|
| `EMAIL_NOTIFICATIONS` | Master switch for email delivery | `"true"` |
| `EMAIL_ONLY_ON_ISSUES` | Send only when corrupt or missing files are reported | `"true"` |
| `SMTP_HOST` | SMTP server hostname | `smtp.example.com` |
| `SMTP_PORT` | SMTP port; port 465 uses implicit TLS | `587` |
| `SMTP_USE_TLS` | Use STARTTLS for ports other than 465 | `"true"` |
| `SMTP_USERNAME` | Optional SMTP login name | `alerts@example.com` |
| `SMTP_PASSWORD` | SMTP password or app password | Set through your deployment secret mechanism |
| `SMTP_FROM` | Sender address (defaults to `SMTP_USERNAME`) | `alerts@example.com` |
| `SMTP_TO` | Comma-separated recipient addresses | `owner@example.com` |

Add these variables to the service's `environment` section in `docker-compose.yml`, then recreate the container so the new values take effect. Do not commit real SMTP credentials to source control.

On the Settings page, use **Send test email** to check delivery. The test button bypasses the issue-only filter but does not bypass the master `EMAIL_NOTIFICATIONS` switch. A failed delivery returns a generic message; consult the application logs for diagnostic details. SMTP failures do not stop integrity scans or backups.

Current behavior:
- Integrity scans send a summary when a scan finishes.
- Backup runs send a summary unless the run is skipped.
- The independent, read-only backup-verification operation records its findings in the application and does not currently send its own SMTP summary.

`EMAIL_ONLY_ON_ISSUES` controls whether routine email summaries are restricted to runs with detected issues, according to the notification helper's classification. Configure and test notifications in a non-critical environment before relying on them for operational alerts.

Never commit real email credentials, API keys, or passwords to a public repository.

## 🔐 Security and Data Protection

- Keep independent backups of important files.
- Test new releases before deploying them against primary data.
- Use read-only mounts for original data when write access is unnecessary.
- Limit container access to the directories required by the application.
- Avoid exposing the web interface directly to the public internet without appropriate access controls.
- Review file permissions and container privileges.
- Store secrets outside version-controlled files.
- Verify recovery procedures before depending on them in a real incident.

DataSentinel should complement, not replace, an independent backup strategy and other security controls.

## 🗺️ Roadmap

Potential future improvements under consideration include:

- [ ] Optional email summaries for independent backup-verification runs.
- [ ] Expanded file integrity validation for additional data types.
- [ ] Further improvements to backup monitoring and reporting.

The application already supports configurable file-extension exclusions, warnings when backup verification is stale, and optional SMTP notifications for integrity scans and backup runs. Remaining roadmap items are proposals, not promises of availability. See the [User Guide](docs/USER_GUIDE.md) for practical operating instructions. The planned stabilization work is tracked in [Plan de estabilización P0–P2](docs/PLAN_ESTABILIZACION_P0_P2.md).

## 🐛 Troubleshooting

### The container does not start

Check the container status and logs:

```bash
docker compose ps
docker compose logs --tail=200 datasentinel
```

Verify that the image exists, the tag is correct, and the host directories are accessible.

### Files cannot be accessed

Check the volume mappings and filesystem permissions. Confirm that the container paths match the locations expected by the application.

Remember that a read-only mount prevents writes to that mounted directory.

### The web interface is unavailable

Verify that the container is running, the application has completed startup, and the configured host port maps to the correct container port.

### Backup verification fails

Review the application logs, file permissions, available disk space, and backup paths. Do not assume a backup is recoverable until its integrity and restoration procedure have been checked.

## 📜 License

**Free for personal, non-commercial use, subject to the applicable license terms.**

Copyright © 2026 hserna74.

Commercial use requires prior written permission from the copyright holder, as specified by the project's license.

Redistribution and modification are governed by the terms in the `LICENSE` file. Read that file before redistributing or modifying the software.

The software is provided "AS IS", without warranties to the maximum extent permitted by applicable law.

## 🔗 Project Links

- **Docker Hub repository:** https://hub.docker.com/r/hserna74/datasentinel


The Docker Hub link is the intended location for the DataSentinel image. Confirm that the repository and relevant image tags exist before announcing them as available.

---

**DataSentinel — Data Integrity and Availability Toolkit**

*Your data. Verified. Always within reach.*


## Backup verification freshness

Set `DATASENTINEL_MAX_VERIFICATION_AGE_HOURS` in the container environment to an integer from `1` to `8760`. The default is `168` hours (seven days). If the latest independent verification exceeds this age, Backup Health reports a warning and recommends running another verification. This does not start tasks or send email automatically.
