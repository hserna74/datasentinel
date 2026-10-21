"""Optional SMTP notifications. Disabled unless explicitly enabled by environment."""
import logging
import os
import smtplib
import ssl
from email.message import EmailMessage

logger = logging.getLogger(__name__)


def build_backup_email_summary(run_id, state, copied, skipped, errors, conflicts, detail, language="en"):
    """Build a localized backup email summary and flag runs needing attention."""
    state = str(state or "UNKNOWN").upper()
    copied = int(copied or 0)
    skipped = int(skipped or 0)
    errors = int(errors or 0)
    conflicts = int(conflicts or 0)
    cancelled = state == "CANCELLED"
    has_issues = bool(errors or conflicts or cancelled or state == "ERROR")
    if str(language).lower().startswith("es"):
        subject = f"DataSentinel — resultado de copia #{run_id}: {state}"
        body = (
            f"Copia de seguridad #{run_id}: {state}\\n"
            f"Archivos copiados: {copied}\\n"
            f"Archivos omitidos: {skipped}\\n"
            f"Errores: {errors}\\n"
            f"Conflictos CRC32 pendientes: {conflicts}\\n"
            f"Resultado: {detail}"
        )
    else:
        subject = f"DataSentinel — backup result #{run_id}: {state}"
        body = (
            f"Backup #{run_id}: {state}\\n"
            f"Files copied: {copied}\\n"
            f"Files skipped: {skipped}\\n"
            f"Errors: {errors}\\n"
            f"Pending CRC32 conflicts: {conflicts}\\n"
            f"Result: {detail}"
        )
    return subject, body, has_issues


def _enabled(name, default=False):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def send_email_notification(subject, body, has_issues=False, force=False):
    """Send a notification if configured; never raise into a scan/backup job.

    ``force`` bypasses the issue-only filter for an explicit SMTP test, but never
    overrides the master EMAIL_NOTIFICATIONS switch.
    """
    if not _enabled("EMAIL_NOTIFICATIONS", False):
        return False
    if not force and _enabled("EMAIL_ONLY_ON_ISSUES", True) and not has_issues:
        return False

    host = os.environ.get("SMTP_HOST", "").strip()
    recipients = [value.strip() for value in os.environ.get("SMTP_TO", "").split(",") if value.strip()]
    sender = os.environ.get("SMTP_FROM", "").strip() or os.environ.get("SMTP_USERNAME", "").strip()
    try:
        port = int(os.environ.get("SMTP_PORT", "587"))
    except ValueError:
        logger.error("SMTP notification skipped: SMTP_PORT must be a number")
        return False

    if not host or not recipients or not sender:
        logger.warning("SMTP notification skipped: SMTP_HOST, SMTP_FROM/SMTP_USERNAME and SMTP_TO are required")
        return False

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    message.set_content(body)

    username = os.environ.get("SMTP_USERNAME", "").strip()
    password = os.environ.get("SMTP_PASSWORD", "")
    use_tls = _enabled("SMTP_USE_TLS", True)
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=20, context=ssl.create_default_context()) as server:
                if username:
                    server.login(username, password)
                server.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=20) as server:
                server.ehlo()
                if use_tls:
                    server.starttls(context=ssl.create_default_context())
                    server.ehlo()
                if username:
                    server.login(username, password)
                server.send_message(message)
        logger.info("SMTP notification sent to %d recipient(s)", len(recipients))
        return True
    except Exception as exc:
        # Log only the exception class, never SMTP payloads or credential values.
        logger.error("SMTP notification failed (%s); scan and backup processing will continue", type(exc).__name__)
        return False
