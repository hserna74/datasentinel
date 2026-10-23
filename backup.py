import os
import sqlite3
import shutil
import tempfile
import zlib
import logging
from database import connect_db
from operation_manifest import backup_cache_ttl_seconds, cache_is_valid, mark_file_state

logger = logging.getLogger(__name__)
from datetime import datetime


def recent_verified_destination_crc(db_path, destination_path, max_age_seconds):
    """Return a recently independently verified destination CRC, if still valid.

    The operation manifest validates the destination's current filesystem
    signature and verification age before its stored checksum is trusted.
    """
    if not os.path.isfile(destination_path):
        return None
    try:
        if not cache_is_valid(
            db_path, "backup_verification", 0, destination_path, "",
            max_age_seconds=max_age_seconds,
        ):
            return None
        with connect_db(db_path) as conn:
            row = conn.execute(
                """SELECT source_crc, destination_crc
                   FROM operation_file_state
                   WHERE operation='backup_verification'
                     AND relation_id=0 AND filepath=? AND destination_path=''""",
                (destination_path,),
            ).fetchone()
        if not row or not row[0] or not row[1]:
            return None
        expected_crc, actual_crc = str(row[0]).upper(), str(row[1]).upper()
        if expected_crc != actual_crc:
            return None
        return actual_crc
    except Exception:
        logger.debug("No se pudo reutilizar el CRC verificado de %s", destination_path, exc_info=True)
        return None


def integrity_validity_seconds(get_config_func):
    """Convert the global integrity validity window to a bounded number of seconds."""
    try:
        hours = max(1, min(8760, int(get_config_func("integrity_validity_hours") or "8")))
    except (TypeError, ValueError):
        hours = 8
    return hours * 60 * 60

def calculate_crc32(filepath, chunk_size=1024 * 1024):
    """Calcula el CRC32 de un archivo de manera eficiente por bloques."""
    prev = 0
    try:
        with open(filepath, "rb") as f:
            for chunk in iter(lambda: f.read(chunk_size), b""):
                prev = zlib.crc32(chunk, prev)
        return "%08X" % (prev & 0xFFFFFFFF)
    except Exception:
        return None

def run_photo_backup(db_path, media_dir, get_config_func, init_db_func, progress_callback=None, cancel_event=None, force=False, task_id=None):
    """Copia fotos sanas, verifica integridad y permite cancelar entre archivos.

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
            "percent": round(processed * 100 / total) if total else (100 if not is_running else 0)
        }
        if progress_callback:
            progress_callback(status)

    enabled = get_config_func('backup_enabled')
    if not force and enabled != 'true':
        report(False, "Backup deshabilitado")
        return
    dest_dir = get_config_func('backup_destination_dir') or '/media/backup'
    media_root_check = os.path.realpath(media_dir)
    destination_real = os.path.realpath(dest_dir)
    try:
        if os.path.commonpath([media_root_check, destination_real]) == media_root_check:
            message = "El destino de backup no puede estar dentro de la fototeca original"
            report(False, f"Backup omitido: {message}")
            return
    except ValueError:
        pass
    if not os.path.exists(dest_dir):
        message = f"El destino '{dest_dir}' no existe en el contenedor"
        logger.warning("No se puede iniciar la copia de seguridad: %s.", message)
        report(False, f"Backup omitido: {message}")
        return

    init_db_func()
    conn = connect_db(db_path)
    c = conn.cursor()
    # Seleccionar únicamente archivos marcados estrictamente como 'OK' tras la comprobación
    c.execute("SELECT filepath FROM photos WHERE status = 'OK'")
    healthy_photos = [row[0] for row in c.fetchall()]
    conn.close()
    
    media_root = os.path.realpath(media_dir)
    copied_count = 0
    skipped_count = 0
    error_count = 0
    processed_count = 0
    total_count = len(healthy_photos)
    backup_cache_ttl = backup_cache_ttl_seconds()

    logger.info("Iniciando copia de seguridad y verificación CRC de las fotos. Total: %s. task_id=%s", total_count, task_id or "SIN_TAREA")
    report(True, "Preparando copia de seguridad", total=total_count)

    cancelled = False
    for src_path in healthy_photos:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        filename = os.path.basename(src_path)
        if not os.path.isfile(src_path):
            processed_count += 1
            report(True, "Omitiendo archivo que ya no existe", filename, processed_count,
                   total_count, copied_count, skipped_count, error_count)
            continue

        try:
            rel_path = os.path.relpath(src_path, media_root)
            dest_path = os.path.join(dest_dir, rel_path)
            dest_folder = os.path.dirname(dest_path)
            os.makedirs(dest_folder, exist_ok=True)

            # Reuse a recent completed backup result only when source and destination
            # metadata still match. Cache expiry forces a fresh CRC comparison.
            try:
                cache_hit = cache_is_valid(
                    db_path, "backup", 0, src_path, dest_path,
                    max_age_seconds=backup_cache_ttl,
                )
            except Exception:
                logger.debug("No se pudo reutilizar el estado incremental de %s",
                             src_path, exc_info=True)
                cache_hit = False
            if cache_hit:
                skipped_count += 1
                continue

            should_copy = False
            src_crc = None
            report(True, "Comprobando archivo", filename, processed_count,
                   total_count, copied_count, skipped_count, error_count)

            if not os.path.exists(dest_path):
                should_copy = True
            else:
                src_crc = calculate_crc32(src_path)
                # Reuse a recent independent destination verification within the
                # global integrity-validity window, but only if its filesystem
                # signature still matches the operation manifest.
                dest_crc = recent_verified_destination_crc(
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
                report(True, "Copiando y verificando", filename, processed_count,
                       total_count, copied_count, skipped_count, error_count)

                # Escribe en un temporal del mismo directorio para que os.replace
                # sea atómico y una interrupción no destruya la copia anterior.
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

                    # Retención opcional de versiones anteriores cuando el original
                    # ha cambiado. Por defecto está desactivada (0 versiones).
                    try:
                        keep_versions = max(0, int(os.getenv("BACKUP_KEEP_VERSIONS", "0")))
                    except ValueError:
                        keep_versions = 0
                    if keep_versions and os.path.isfile(dest_path):
                        versions_dir = os.path.join(dest_dir, ".versions", rel_path + ".versions")
                        os.makedirs(versions_dir, exist_ok=True)
                        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
                        shutil.copy2(dest_path, os.path.join(versions_dir, stamp))
                        versions = sorted(
                            (os.path.join(versions_dir, name) for name in os.listdir(versions_dir)
                             if os.path.isfile(os.path.join(versions_dir, name))),
                            key=os.path.getmtime, reverse=True
                        )
                        for old_version in versions[keep_versions:]:
                            try:
                                os.remove(old_version)
                            except OSError as prune_error:
                                print(f"No se pudo eliminar versión antigua {old_version}: {prune_error}")

                    os.replace(temp_path, dest_path)
                    copied_count += 1
                    verified_crc = src_crc
                finally:
                    try:
                        if os.path.exists(temp_path):
                            os.remove(temp_path)
                    except OSError:
                        pass

            if verified_crc:
                # Keep SQLite write transactions short: file I/O and CRC verification
                # have already completed before this connection is opened.
                with connect_db(db_path) as manifest_conn:
                    manifest_conn.execute(
                        "INSERT OR REPLACE INTO backup_manifest (filepath, backup_path, crc32, size, verified_at) VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)",
                        (src_path, dest_path, verified_crc, os.path.getsize(src_path))
                    )
                mark_file_state(
                    db_path, "backup", 0, src_path, dest_path,
                    state="completed", source_crc=verified_crc,
                    destination_crc=verified_crc, verified=True,
                )
        except Exception as e:
            try:
                mark_file_state(
                    db_path, "backup", 0, src_path, dest_path,
                    state="error", detail=str(e),
                )
            except Exception:
                logger.debug("No se pudo guardar el estado de error de %s", src_path, exc_info=True)
            error_count += 1
            logger.error("Error al copiar/verificar %s: %s", src_path, e)
        finally:
            processed_count += 1
            if processed_count % 100 == 0 or processed_count == total_count:
                logger.info("Progreso de copia de seguridad: %s/%s archivos (%.1f%%). task_id=%s", processed_count, total_count, processed_count * 100 / total_count if total_count else 100, task_id or "SIN_TAREA")
            report(True, "Copiando y verificando", filename, processed_count,
                   total_count, copied_count, skipped_count, error_count)

    if cancel_event is not None and cancel_event.is_set():
        cancelled = True
    final_step = "Backup cancelado por el usuario" if cancelled else "Backup finalizado"
    if cancelled:
        logger.warning("Copia de seguridad cancelada: copiadas=%s, idénticas=%s, errores=%s.", copied_count, skipped_count, error_count)
    else:
        logger.info("Copia de seguridad finalizada: copiadas=%s, idénticas=%s, errores=%s.", copied_count, skipped_count, error_count)
    report(False, final_step, "", processed_count, total_count,
           copied_count, skipped_count, error_count)



