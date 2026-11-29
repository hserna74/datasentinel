import os
import shutil
import tempfile
import zlib
import logging
from datetime import datetime

from database import connect_db
from operation_manifest import backup_cache_ttl_seconds, cache_is_valid, mark_file_state

logger = logging.getLogger(__name__)


def recent_integrity_crc(db_path, destination_path, max_age_seconds):
    """Return the destination's CRC from a still-valid integrity check, if present."""
    if not os.path.isfile(destination_path):
        return None
    try:
        if not cache_is_valid(
            db_path, "integrity", 0, destination_path, "",
            max_age_seconds=max_age_seconds,
        ):
            return None
        with connect_db(db_path) as conn:
            row = conn.execute(
                """SELECT source_crc
                   FROM operation_file_state
                   WHERE operation='integrity'
                     AND relation_id=0 AND filepath=? AND destination_path=''""",
                (destination_path,),
            ).fetchone()
        if not row or not row[0]:
            return None
        return str(row[0]).upper()
    except Exception:
        logger.debug("No se pudo reutilizar el CRC de integridad de %s", destination_path, exc_info=True)
        return None


def integrity_validity_seconds(get_config_func):
    """Convert the global integrity validity window to a bounded number of seconds."""
    try:
        hours = max(1, min(8760, int(get_config_func("integrity_validity_hours") or "8")))
    except (TypeError, ValueError):
        hours = 8
    return hours * 60 * 60


def calculate_crc32(filepath, chunk_size=1024 * 1024):
    """Calculate a file CRC32 incrementally, without loading it all into memory."""
    if not isinstance(chunk_size, int) or chunk_size <= 0:
        raise ValueError("chunk_size debe ser un entero positivo")
    checksum = 0
    try:
        with open(filepath, "rb") as stream:
            for chunk in iter(lambda: stream.read(chunk_size), b""):
                checksum = zlib.crc32(chunk, checksum)
        return "%08X" % (checksum & 0xFFFFFFFF)
    except OSError:
        return None


def _destination_for_source(src_path, media_root, destination_root):
    """Map a source strictly below media_root into destination_root.

    Rejecting paths outside the media root prevents stale or malformed database
    entries from writing outside the configured backup directory.
    """
    source_real = os.path.realpath(src_path)
    root_real = os.path.realpath(media_root)
    try:
        relative_path = os.path.relpath(source_real, root_real)
        if relative_path == os.pardir or relative_path.startswith(os.pardir + os.sep):
            raise ValueError("El archivo de origen está fuera de la fototeca configurada")
        if os.path.isabs(relative_path):
            raise ValueError("La ruta relativa del origen no es válida")
        destination_root_real = os.path.realpath(destination_root)
        destination_path = os.path.realpath(os.path.join(destination_root_real, relative_path))
        if os.path.commonpath([destination_root_real, destination_path]) != destination_root_real:
            raise ValueError("La ruta de destino sale del directorio de backup")
    except (OSError, ValueError) as exc:
        raise ValueError(f"Ruta de backup no segura para {src_path}: {exc}") from exc
    return relative_path, destination_path


def run_photo_backup(db_path, media_dir, get_config_func, init_db_func,
                     progress_callback=None, cancel_event=None, force=False,
                     task_id=None):
    """Copy healthy files, verify CRCs and allow cancellation between files.

    A queue task ID is mandatory so every real backup can be correlated with the
    task history. Integrity scans and verification must never invoke this routine
    implicitly.
    """
    if not task_id:
        raise ValueError("La copia de seguridad requiere una tarea explícita en la cola.")

    def report(is_running, step, current_file="", processed=0, total=0,
               copied=0, skipped=0, errors=0):
        status = {
            "is_running": is_running,
            "step": step,
            "current_file": current_file,
            "processed": processed,
            "total": total,
            "copied": copied,
            "skipped": skipped,
            "errors": errors,
            "percent": round(processed * 100 / total) if total else (100 if not is_running else 0),
        }
        if progress_callback:
            progress_callback(status)

    enabled = get_config_func("backup_enabled")
    if not force and enabled != "true":
        report(False, "Backup deshabilitado")
        return

    dest_dir = get_config_func("backup_destination_dir") or "/media/backup"
    media_root = os.path.realpath(media_dir)
    destination_root = os.path.realpath(dest_dir)
    try:
        if os.path.commonpath([media_root, destination_root]) == media_root:
            message = "El destino de backup no puede estar dentro de la fototeca original"
            report(False, f"Backup omitido: {message}")
            return
    except ValueError:
        # Different filesystem drives cannot share a common path (notably Windows).
        pass
    if not os.path.isdir(dest_dir):
        message = f"El destino '{dest_dir}' no existe o no es un directorio en el contenedor"
        logger.warning("No se puede iniciar la copia de seguridad: %s.", message)
        report(False, f"Backup omitido: {message}")
        return

    init_db_func()
    with connect_db(db_path) as conn:
        healthy_photos = [
            row[0] for row in conn.execute(
                "SELECT filepath FROM files WHERE status = 'OK'"
            ).fetchall()
        ]

    copied_count = 0
    skipped_count = 0
    error_count = 0
    processed_count = 0
    total_count = len(healthy_photos)
    backup_cache_ttl = backup_cache_ttl_seconds()

    logger.info(
        "Iniciando copia de seguridad y verificación CRC de las fotos. Total: %s. task_id=%s",
        total_count, task_id,
    )
    report(True, "Preparando copia de seguridad", total=total_count)

    cancelled = False
    for src_path in healthy_photos:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break

        filename = os.path.basename(src_path or "")
        dest_path = None
        try:
            if not src_path or not os.path.isfile(src_path):
                logger.info("Se omite archivo de origen inexistente: %s", src_path)
                continue

            rel_path, dest_path = _destination_for_source(
                src_path, media_root, destination_root
            )
            dest_folder = os.path.dirname(dest_path)
            os.makedirs(dest_folder, exist_ok=True)

            try:
                cache_hit = cache_is_valid(
                    db_path, "backup", 0, src_path, dest_path,
                    max_age_seconds=backup_cache_ttl,
                )
            except Exception:
                logger.debug(
                    "No se pudo reutilizar el estado incremental de %s",
                    src_path, exc_info=True,
                )
                cache_hit = False
            if cache_hit:
                skipped_count += 1
                continue

            should_copy = not os.path.isfile(dest_path)
            src_crc = None
            if not should_copy:
                src_crc = calculate_crc32(src_path)
                dest_crc = recent_integrity_crc(
                    db_path, dest_path, integrity_validity_seconds(get_config_func)
                )
                if dest_crc is None:
                    dest_crc = calculate_crc32(dest_path)
                if not src_crc or not dest_crc or src_crc != dest_crc:
                    should_copy = True

            verified_crc = None
            if not should_copy:
                skipped_count += 1
                verified_crc = src_crc
            else:
                report(
                    True, "Copiando y verificando", filename, processed_count,
                    total_count, copied_count, skipped_count, error_count,
                )
                fd, temp_path = tempfile.mkstemp(
                    prefix=".photo-checker-", suffix=".tmp", dir=dest_folder
                )
                os.close(fd)
                try:
                    shutil.copy2(src_path, temp_path)
                    if not src_crc:
                        src_crc = calculate_crc32(src_path)
                    temp_crc = calculate_crc32(temp_path)
                    if not src_crc or not temp_crc or src_crc != temp_crc:
                        raise IOError(f"Falló la verificación CRC32 de la copia: {src_path}")

                    try:
                        keep_versions = max(0, int(os.getenv("BACKUP_KEEP_VERSIONS", "0")))
                    except (TypeError, ValueError):
                        keep_versions = 0
                    if keep_versions and os.path.isfile(dest_path):
                        versions_dir = os.path.join(
                            destination_root, ".versions", rel_path + ".versions"
                        )
                        os.makedirs(versions_dir, exist_ok=True)
                        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
                        shutil.copy2(dest_path, os.path.join(versions_dir, stamp))
                        versions = sorted(
                            (
                                os.path.join(versions_dir, name)
                                for name in os.listdir(versions_dir)
                                if os.path.isfile(os.path.join(versions_dir, name))
                            ),
                            key=os.path.getmtime,
                            reverse=True,
                        )
                        for old_version in versions[keep_versions:]:
                            try:
                                os.remove(old_version)
                            except OSError:
                                logger.warning("No se pudo podar la versión antigua %s", old_version,
                                               exc_info=True)

                    # Atomic replacement keeps the previous backup intact until the
                    # copied temporary file has passed its CRC check.
                    os.replace(temp_path, dest_path)
                    copied_count += 1
                    verified_crc = src_crc
                finally:
                    try:
                        if os.path.exists(temp_path):
                            os.remove(temp_path)
                    except OSError:
                        logger.warning("No se pudo eliminar el temporal %s", temp_path, exc_info=True)

            if verified_crc:
                with connect_db(db_path) as manifest_conn:
                    manifest_conn.execute(
                        """INSERT OR REPLACE INTO backup_manifest
                           (filepath, backup_path, crc32, size, verified_at)
                           VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)""",
                        (src_path, dest_path, verified_crc, os.path.getsize(src_path)),
                    )
                mark_file_state(
                    db_path, "backup", 0, src_path, dest_path,
                    state="completed", source_crc=verified_crc,
                    destination_crc=verified_crc, verified=True,
                )
        except Exception as exc:
            if dest_path is not None:
                try:
                    mark_file_state(
                        db_path, "backup", 0, src_path, dest_path,
                        state="error", detail=str(exc),
                    )
                except Exception:
                    logger.debug(
                        "No se pudo guardar el estado de error de %s",
                        src_path, exc_info=True,
                    )
            error_count += 1
            logger.error("Error al copiar/verificar %s: %s", src_path, exc, exc_info=True)
        finally:
            processed_count += 1
            if processed_count % 100 == 0 or processed_count == total_count:
                percentage = processed_count * 100 / total_count if total_count else 100
                logger.info(
                    "Progreso de copia de seguridad: %s/%s archivos (%.1f%%). task_id=%s",
                    processed_count, total_count, percentage, task_id,
                )
            report(
                True, "Copiando y verificando", filename, processed_count,
                total_count, copied_count, skipped_count, error_count,
            )

    if cancel_event is not None and cancel_event.is_set():
        cancelled = True
    final_step = "Backup cancelado por el usuario" if cancelled else "Backup finalizado"
    if cancelled:
        logger.warning(
            "Copia de seguridad cancelada: copiadas=%s, idénticas=%s, errores=%s.",
            copied_count, skipped_count, error_count,
        )
    else:
        logger.info(
            "Copia de seguridad finalizada: copiadas=%s, idénticas=%s, errores=%s.",
            copied_count, skipped_count, error_count,
        )
    report(
        False, final_step, "", processed_count, total_count,
        copied_count, skipped_count, error_count,
    )
