"""Generic filesystem-to-filesystem backup driven by database relations."""
import hashlib
import os
import shutil
import sqlite3
import tempfile
import logging
import time
import zipfile
import zlib
from datetime import datetime

from backup import calculate_crc32
from file_validation import AUDIO_EXTENSIONS, is_audio_corrupt, is_image_corrupt, is_video_corrupt
from pdf_validation import validate_pdf
from database import collect_sqlite_metrics, connect_db
from operation_manifest import (
    backup_cache_ttl_seconds, cache_is_valid,
    ensure_operation_file_state_table, mark_file_state,
)
from events import emit_event

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".tiff", ".tif", ".bmp",
    ".cr2", ".nef", ".arw", ".dng", ".orf", ".rw2", ".heic", ".heif"
}
VIDEO_EXTENSIONS = {
    ".mp4", ".mov", ".mkv", ".avi", ".m4v", ".mts", ".m2ts", ".webm", ".mpg", ".mpeg"
}
DOCUMENT_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"}


VERSIONS_DIR = ".datasentinel-versions"
ZIP_EXTENSIONS = {".zip", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"}
# copy2 preserves mtime; NFS/SMB/FAT may round it by up to two seconds.
MTIME_TOLERANCE_NS = 2_000_000_000


def _env_int(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _hash_file(path, chunk_size=1024 * 1024):
    """Return (CRC32, SHA-256) reading the file only once."""
    crc, sha = 0, hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(chunk_size), b""):
            crc = zlib.crc32(chunk, crc)
            sha.update(chunk)
    return "%08X" % (crc & 0xFFFFFFFF), sha.hexdigest()


def _signature(path):
    """(size, mtime_ns, ctime_ns) or None when the file does not exist."""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _ensure_index(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS backup_file_index (
        relation_id INTEGER NOT NULL, source_path TEXT NOT NULL, destination_path TEXT NOT NULL,
        source_size INTEGER, source_mtime_ns INTEGER, source_ctime_ns INTEGER,
        destination_size INTEGER, destination_mtime_ns INTEGER,
        sha256 TEXT NOT NULL, verified_at REAL NOT NULL,
        PRIMARY KEY (relation_id, source_path, destination_path))""")


def _load_index(db_path, relation_id):
    with connect_db(db_path) as conn:
        _ensure_index(conn)
        rows = conn.execute(
            """SELECT source_path, destination_path, source_size, source_mtime_ns, source_ctime_ns,
                      destination_size, destination_mtime_ns, sha256, verified_at
               FROM backup_file_index WHERE relation_id=?""", (relation_id,)).fetchall()
    return {(r[0], r[1]): {"source": tuple(r[2:5]), "destination": tuple(r[5:7]),
                           "sha256": r[7], "verified_at": r[8]} for r in rows}


def _save_index(db_path, relation_id, source_path, destination_path, source_signature, sha256):
    destination_signature = _signature(destination_path)
    with connect_db(db_path) as conn:
        _ensure_index(conn)
        conn.execute(
            "INSERT OR REPLACE INTO backup_file_index VALUES (?,?,?,?,?,?,?,?,?,?)",
            (relation_id, source_path, destination_path, *source_signature,
             destination_signature[0], destination_signature[1], sha256, time.time()))


def _mass_change(index, files, full_run):
    """Return (affected, known) when too many already-protected files changed or vanished."""
    percent = _env_int("DATASENTINEL_MASS_CHANGE_PERCENT", 20)
    known = {source: entry for (source, _), entry in index.items()}
    if percent <= 0 or not known:
        return None
    present = set(files)
    affected = 0
    for source, entry in known.items():
        if source in present:
            current = _signature(source)
            affected += bool(current and current[:2] != entry["source"][:2])
        elif full_run:
            affected += 1
    minimum = _env_int("DATASENTINEL_MASS_CHANGE_MIN_FILES", 20)
    if affected >= minimum and affected * 100 > len(known) * percent:
        return affected, len(known)
    return None


def _keep_version(destination_root, destination_path):
    """Preserve the current copy before it is replaced, then prune old versions."""
    relative = os.path.relpath(destination_path, os.path.realpath(destination_root))
    folder = _safe_destination_path(
        destination_root, os.path.join(destination_root, VERSIONS_DIR, relative))
    os.makedirs(folder, exist_ok=True)
    version = os.path.join(folder, datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    try:
        os.link(destination_path, version)  # safe: the copy is later replaced, never rewritten
    except OSError:
        shutil.copy2(destination_path, version)
    keep = max(1, _env_int("BACKUP_KEEP_VERSIONS", 5) or 5)
    for name in sorted(os.listdir(folder), reverse=True)[keep:]:
        os.remove(os.path.join(folder, name))


def ensure_filesystem_backup_table(db_path):
    """Create the source/destination relation table without disturbing existing data."""
    with connect_db(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS filesystem_backup_relations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                source_path TEXT NOT NULL,
                destination_path TEXT,
                source_read_only INTEGER NOT NULL DEFAULT 1,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(source_path, destination_path)
            )
        """)
        # Migrate older installations whose destination_path was NOT NULL.
        columns = {row[1]: row for row in conn.execute("PRAGMA table_info(filesystem_backup_relations)")}
        if columns.get("destination_path") and columns["destination_path"][3]:
            conn.execute("""
                CREATE TABLE filesystem_backup_relations_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    destination_path TEXT,
                    source_read_only INTEGER NOT NULL DEFAULT 1,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(source_path, destination_path)
                )
            """)
            conn.execute("""
                INSERT INTO filesystem_backup_relations_new
                    (id, name, source_path, destination_path, source_read_only, enabled, created_at)
                SELECT id, name, source_path, destination_path, source_read_only, enabled, created_at
                FROM filesystem_backup_relations
            """)
            conn.execute("DROP TABLE filesystem_backup_relations")
            conn.execute("ALTER TABLE filesystem_backup_relations_new RENAME TO filesystem_backup_relations")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_fs_backup_enabled ON filesystem_backup_relations(enabled)")
        # Dynamic monitoring belongs to the catalog/source, not to a backup destination.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS filesystem_catalog_settings (
                source_path TEXT PRIMARY KEY,
                dynamic_monitoring INTEGER NOT NULL DEFAULT 0,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            INSERT OR IGNORE INTO filesystem_catalog_settings (source_path, dynamic_monitoring)
            SELECT DISTINCT source_path, 0 FROM filesystem_backup_relations
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_catalog_settings_monitoring ON filesystem_catalog_settings(dynamic_monitoring)")


DEFAULT_FILE_TYPE_EXTENSIONS = {
    "Fotos": sorted(IMAGE_EXTENSIONS),
    "Vídeos": sorted(VIDEO_EXTENSIONS),
    "Otros": [".aac", ".flac", ".mp3", ".ogg", ".wav", ".pdf", ".doc", ".docx",
              ".odt", ".ods", ".odp", ".pptx", ".xlsx", ".txt", ".zip", ".7z"],
}


def ensure_file_type_table(db_path):
    """Persist editable extension groups, seeding defaults only on first use."""
    with connect_db(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS filesystem_file_types (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL UNIQUE,
                extensions TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        for category, extensions in DEFAULT_FILE_TYPE_EXTENSIONS.items():
            conn.execute(
                "INSERT OR IGNORE INTO filesystem_file_types (category, extensions) VALUES (?, ?)",
                (category, ",".join(extensions)),
            )


def list_file_type_extensions(db_path):
    ensure_file_type_table(db_path)
    with connect_db(db_path) as conn:
        rows = conn.execute("SELECT category, extensions FROM filesystem_file_types ORDER BY id").fetchall()
    result = {row[0]: [ext for ext in row[1].split(",") if ext] for row in rows}
    # Unknown extensions always fall back to Otros, even if not listed there.
    for category in ("Fotos", "Vídeos", "Otros"):
        result.setdefault(category, list(DEFAULT_FILE_TYPE_EXTENSIONS[category]))
    return result


def save_file_type_extensions(db_path, categories):
    """Save editable categories; normalize extensions and prevent cross-category ambiguity."""
    if not isinstance(categories, dict):
        raise ValueError("Se esperaba un listado de extensiones por categoría.")
    normalized = {}
    for category in ("Fotos", "Vídeos", "Otros"):
        raw = categories.get(category, [])
        if isinstance(raw, str):
            raw = raw.replace(";", ",").replace("\n", ",").split(",")
        if not isinstance(raw, (list, tuple)):
            raise ValueError("Formato de extensiones no válido para " + category)
        extensions = []
        for value in raw:
            ext = str(value or "").strip().lower()
            if not ext:
                continue
            if not ext.startswith("."):
                ext = "." + ext
            if not ext[1:] or any(ch in ext for ch in ("/", chr(92), "*", " ")):
                raise ValueError("Extensión no válida: " + ext)
            if ext not in extensions:
                extensions.append(ext)
        normalized[category] = extensions
    owners = {}
    for category, extensions in normalized.items():
        for ext in extensions:
            if ext in owners:
                raise ValueError(f"La extensión {ext} aparece en {owners[ext]} y {category}.")
            owners[ext] = category
    ensure_file_type_table(db_path)
    with connect_db(db_path) as conn:
        for category, extensions in normalized.items():
            conn.execute(
                """INSERT INTO filesystem_file_types (category, extensions, updated_at)
                   VALUES (?, ?, CURRENT_TIMESTAMP)
                   ON CONFLICT(category) DO UPDATE SET
                     extensions=excluded.extensions, updated_at=CURRENT_TIMESTAMP""",
                (category, ",".join(extensions)),
            )
    return normalized


def classify_file_type(path, db_path, configured=None):
    ext = os.path.splitext(path)[1].lower()
    if configured is None:
        configured = list_file_type_extensions(db_path)
    for category in ("Fotos", "Vídeos", "Otros"):
        if ext in configured.get(category, []):
            return category
    return "Otros"


def list_filesystem_backup_relations(db_path, enabled_only=False):
    ensure_filesystem_backup_table(db_path)
    query = """
        SELECT r.id, r.name, r.source_path, r.destination_path,
               r.source_read_only, r.enabled, COALESCE(s.dynamic_monitoring, 0)
        FROM filesystem_backup_relations AS r
        LEFT JOIN filesystem_catalog_settings AS s ON s.source_path = r.source_path
    """
    if enabled_only:
        query += " WHERE r.enabled = 1"
    query += " ORDER BY r.id"
    with connect_db(db_path) as conn:
        rows = conn.execute(query).fetchall()
    return [
        {"id": row[0], "name": row[1], "source_path": row[2], "destination_path": row[3],
         "source_read_only": bool(row[4]), "enabled": bool(row[5]), "dynamic_monitoring": bool(row[6])}
        for row in rows
    ]


def validate_relation(name, source_path, destination_path):
    name = str(name or "").strip()
    source = os.path.abspath(str(source_path or "").strip())
    destination_raw = str(destination_path or "").strip()
    destination = os.path.abspath(destination_raw) if destination_raw else None
    if not name or not str(source_path or "").strip():
        raise ValueError("El nombre y la ruta de origen son obligatorios.")
    if not destination:
        return name, source, None
    if source == destination:
        raise ValueError("El origen y el destino no pueden ser la misma ruta.")
    try:
        if os.path.commonpath([os.path.realpath(source), os.path.realpath(destination)]) in (
            os.path.realpath(source), os.path.realpath(destination)
        ):
            raise ValueError("El origen y el destino no pueden contenerse entre sí.")
    except ValueError as exc:
        if "contenerse" in str(exc):
            raise
        # Different filesystem roots (e.g. Windows paths) are not nested.
    return name, source, destination


def add_filesystem_backup_relation(db_path, name, source_path, destination_path,
                                   source_read_only=True, enabled=True, dynamic_monitoring=False):
    name, source, destination = validate_relation(name, source_path, destination_path)
    ensure_filesystem_backup_table(db_path)
    with connect_db(db_path) as conn:
        cursor = conn.execute(
            """INSERT INTO filesystem_backup_relations
               (name, source_path, destination_path, source_read_only, enabled)
               VALUES (?, ?, ?, ?, ?)""",
            (name, source, destination, int(bool(source_read_only)), int(bool(enabled)))
        )
        conn.execute(
            """INSERT OR IGNORE INTO filesystem_catalog_settings
               (source_path, dynamic_monitoring) VALUES (?, ?)""",
            (source, int(bool(dynamic_monitoring))),
        )
        if dynamic_monitoring:
            conn.execute(
                """UPDATE filesystem_catalog_settings
                   SET dynamic_monitoring=1, updated_at=CURRENT_TIMESTAMP
                   WHERE source_path=?""", (source,)
            )
        return cursor.lastrowid



def update_filesystem_backup_relation(db_path, relation_id, *, name, source_path,
                                       destination_path, source_read_only=True,
                                       enabled=True, dynamic_monitoring=None):
    """Update a relation and optionally its independent source-level setting."""
    name, source, destination = validate_relation(name, source_path, destination_path)
    ensure_filesystem_backup_table(db_path)
    with connect_db(db_path) as conn:
        previous = conn.execute("SELECT source_path FROM filesystem_backup_relations WHERE id=?",
                                (int(relation_id),)).fetchone()
        cursor = conn.execute(
            """UPDATE filesystem_backup_relations
               SET name=?, source_path=?, destination_path=?, source_read_only=?, enabled=?
               WHERE id=?""",
            (name, source, destination, int(bool(source_read_only)),
             int(bool(enabled)), int(relation_id)),
        )
        if cursor.rowcount:
            if dynamic_monitoring is None:
                conn.execute(
                    """INSERT OR IGNORE INTO filesystem_catalog_settings
                       (source_path, dynamic_monitoring) VALUES (?, 0)""", (source,)
                )
            else:
                conn.execute(
                    """INSERT INTO filesystem_catalog_settings
                       (source_path, dynamic_monitoring) VALUES (?, ?)
                       ON CONFLICT(source_path) DO UPDATE SET
                           dynamic_monitoring=excluded.dynamic_monitoring,
                           updated_at=CURRENT_TIMESTAMP""",
                    (source, int(bool(dynamic_monitoring))),
                )
            if previous and previous[0] != source:
                conn.execute(
                    """DELETE FROM filesystem_catalog_settings WHERE source_path=?
                       AND NOT EXISTS (SELECT 1 FROM filesystem_backup_relations WHERE source_path=?)""",
                    (previous[0], previous[0]),
                )
        return cursor.rowcount > 0


def delete_filesystem_backup_relation(db_path, relation_id):
    ensure_filesystem_backup_table(db_path)
    with connect_db(db_path) as conn:
        row = conn.execute("SELECT source_path FROM filesystem_backup_relations WHERE id = ?",
                           (relation_id,)).fetchone()
        cursor = conn.execute("DELETE FROM filesystem_backup_relations WHERE id = ?", (relation_id,))
        if row:
            conn.execute(
                """DELETE FROM filesystem_catalog_settings WHERE source_path=?
                   AND NOT EXISTS (SELECT 1 FROM filesystem_backup_relations WHERE source_path=?)""",
                (row[0], row[0]),
            )
        return cursor.rowcount > 0


def _semantic_validation(path, db_path=None, configured_extensions=None):
    """Choose optional semantic validation from the configured extension groups."""
    ext = os.path.splitext(path)[1].lower()
    category = classify_file_type(path, db_path, configured_extensions) if db_path else (
        "Fotos" if ext in IMAGE_EXTENSIONS else "Vídeos" if ext in VIDEO_EXTENSIONS else "Otros"
    )
    try:
        if ext in AUDIO_EXTENSIONS:
            corrupt, detail = is_audio_corrupt(path)
            if corrupt and detail and any(token in detail.lower() for token in ("no está instalado", "not installed")):
                return "UNVALIDATED", detail
            return ("INVALID" if corrupt else "VALIDATED", detail or "")
        if category == "Fotos":
            corrupt, detail = is_image_corrupt(path)
            if corrupt and detail and any(token in detail.lower() for token in
                                          ("no se encuentra exiftool", "no se encuentra ffprobe", "no está instalado")):
                return "UNVALIDATED", detail
            return ("INVALID" if corrupt else "VALIDATED", detail or "")
        if category == "Vídeos":
            corrupt, detail = is_video_corrupt(path)
            if corrupt and detail and any(token in detail.lower() for token in
                                          ("no se encuentra exiftool", "no se encuentra ffprobe", "no está instalado")):
                return "UNVALIDATED", detail
            return ("INVALID" if corrupt else "VALIDATED", detail or "")
        if ext == ".pdf":
            return validate_pdf(path)
        if ext in ZIP_EXTENSIONS:
            try:
                with zipfile.ZipFile(path) as archive:
                    broken = archive.testzip()
            except zipfile.BadZipFile as exc:
                return "INVALID", f"Contenedor ZIP dañado o cifrado: {exc}"
            return ("INVALID", "Entrada dañada: " + broken) if broken else ("VALIDATED", "")
        if ext in DOCUMENT_EXTENSIONS:
            return "UNVALIDATED", "No hay validador semántico instalado para este formato; se ha comprobado el CRC."
        return "UNVALIDATED", "Categoría Otros: comprobación CRC sin validador semántico disponible."
    except Exception as exc:
        logger.warning("No se pudo validar semánticamente %s: %s", path, exc)
        return "UNVALIDATED", str(exc)

def run_configured_filesystem_backups(db_path, progress_callback=None, cancel_event=None, relation_ids=None, selected_paths=None, excluded_paths=None, allow_mass_change=False):
    """Copy files and return timing, cache, CRC, and SQLite statement metrics."""
    started_at = time.perf_counter()
    metrics = {
        "files_discovered": 0,
        "files_processed": 0,
        "cache_hits": 0,
        "cache_misses": 0,
        "crc_calculations": 0,
        "bytes_hashed": 0,
    }
    with collect_sqlite_metrics(metrics):
        result = _run_configured_filesystem_backups_impl(
            db_path, progress_callback=progress_callback, cancel_event=cancel_event,
            relation_ids=relation_ids, selected_paths=selected_paths, excluded_paths=excluded_paths, _metrics=metrics, _started_at=started_at,
            allow_mass_change=allow_mass_change,
        )
    metrics["duration_seconds"] = round(time.perf_counter() - started_at, 4)
    result["metrics"] = dict(metrics)
    return result


def _run_configured_filesystem_backups_impl(
        db_path, progress_callback=None, cancel_event=None, relation_ids=None,
        selected_paths=None, excluded_paths=None, _metrics=None, _started_at=None,
        allow_mass_change=False):
    """Implementation for the public measured backup operation."""
    try:
        with connect_db(db_path) as config_conn:
            debug_row = config_conn.execute("SELECT value FROM config WHERE key='debug_mode'").fetchone()
        debug_enabled = bool(debug_row and str(debug_row[0]).lower() == 'true')
    except Exception:
        debug_enabled = False
    logger.debug("Backup debug mode enabled=%s", debug_enabled)
    relations = list_filesystem_backup_relations(db_path, enabled_only=True)
    if relation_ids is not None:
        selected_ids = {int(value) for value in relation_ids}
        relations = [relation for relation in relations if relation["id"] in selected_ids]
    from events import emit_event
    configured_extensions = list_file_type_extensions(db_path)
    totals = {"copied": 0, "skipped": 0, "errors": 0, "invalid": 0, "unvalidated": 0, "processed": 0, "conflicts": [],
              "copied_missing_destination": 0, "copied_invalid_destination": 0, "copied_updated_destination": 0,
              "skipped_existing_destination": 0, "reused_previous_result": 0, "crc_conflicts": 0}
    relation_stats = {
        relation["id"]: {"name": relation["name"], "total": 0, "processed": 0,
                         "copied": 0, "skipped": 0, "errors": 0, "invalid": 0,
                         "unvalidated": 0, "copied_missing_destination": 0,
                         "copied_invalid_destination": 0, "copied_updated_destination": 0, "skipped_existing_destination": 0,
                         "reused_previous_result": 0, "crc_conflicts": 0}
        for relation in relations
    }
    all_files = []
    indexes = {}
    excluded_folders = _configured_excluded_folders(db_path)
    excluded_extensions = _configured_excluded_extensions(db_path)
    for relation in relations:
        source = relation["source_path"]
        destination = relation["destination_path"]
        stats = relation_stats[relation["id"]]
        # A source-only catalog is valid for analysis, but never for backup creation.
        if not destination:
            continue
        if not os.path.isdir(source):
            detail = f"Relación «{relation['name']}»: el origen no está disponible: {source}"
            logger.warning(detail)
            totals["errors"] += 1
            stats["errors"] += 1
            emit_event(db_path, "ERROR", "backup", detail, details={"relation_id": relation["id"], "relation_name": relation["name"], "source_path": source, "destination_path": destination})
            continue
        if not os.path.isdir(destination):
            detail = f"Relación «{relation['name']}»: el destino no está montado o no está disponible: {destination}"
            logger.warning(detail)
            totals["errors"] += 1
            stats["errors"] += 1
            emit_event(db_path, "ERROR", "backup", detail, details={"relation_id": relation["id"], "relation_name": relation["name"], "source_path": source, "destination_path": destination})
            continue
        # Never let a recursive copy traverse into its own destination or back up its own backup.
        src_real, dst_real = os.path.realpath(source), os.path.realpath(destination)
        if os.path.commonpath([src_real, dst_real]) in (src_real, dst_real):
            detail = f"Relación «{relation['name']}»: origen y destino se contienen; se omite por seguridad."
            logger.error(detail)
            totals["errors"] += 1
            stats["errors"] += 1
            emit_event(db_path, "ERROR", "backup", detail, details={"relation_id": relation["id"], "relation_name": relation["name"], "source_path": source, "destination_path": destination})
            continue
        selected_entries = (selected_paths or {}).get(str(relation["id"]), (selected_paths or {}).get(relation["id"], []))
        excluded_entries = (excluded_paths or {}).get(str(relation["id"]), (excluded_paths or {}).get(relation["id"], []))
        for root, dirs, files in os.walk(source, followlinks=False):
            dirs[:] = sorted(
                d for d in dirs
                if d != VERSIONS_DIR and d not in excluded_folders and not os.path.islink(os.path.join(root, d))
            )
            for filename in sorted(files):
                src_path = os.path.join(root, filename)
                if os.path.islink(src_path) or not os.path.isfile(src_path):
                    continue
                if os.path.splitext(filename)[1].lower() in excluded_extensions:
                    continue
                rel_path = os.path.relpath(src_path, source).replace(os.sep, '/')
                if selected_paths and not _path_is_selected(rel_path, selected_entries, excluded_entries):
                    continue
                all_files.append((relation, src_path, os.path.join(destination, rel_path.replace('/', os.sep))))
                stats["total"] += 1
        indexes[relation["id"]] = _load_index(db_path, relation["id"])
        found = [item[1] for item in all_files if item[0]["id"] == relation["id"]]
        blocked = None if allow_mass_change else _mass_change(
            indexes[relation["id"]], found, not selected_paths)
        if blocked:
            detail = (f"Relación «{relation['name']}»: {blocked[0]} de {blocked[1]} ficheros protegidos han "
                      "cambiado o desaparecido. Posible ransomware: no se copia nada hasta que lo revises.")
            logger.error(detail)
            totals["errors"] += 1
            stats["errors"] += 1
            stats["total"] = 0
            all_files = [item for item in all_files if item[0]["id"] != relation["id"]]
            emit_event(db_path, "ERROR", "backup", detail, details={
                "relation_id": relation["id"], "relation_name": relation["name"], "mass_change": blocked[0]})
    total = len(all_files)
    _metrics["files_discovered"] = total
    backup_cache_ttl = backup_cache_ttl_seconds()
    current_relation = ""
    current_path = ""
    current_file_status = "PROCESSING"
    current_file_detail = ""
    def report(running, step, current_file=""):
        state = {"is_running": running, "step": step, "current_file": current_file,
                 "current_path": current_path,
                 "file_status": current_file_status,
                 "file_detail": current_file_detail,
                 "processed": totals["processed"], "total": total, "copied": totals["copied"],
                 "skipped": totals["skipped"], "errors": totals["errors"], "invalid": totals["invalid"],
                 "unvalidated": totals["unvalidated"],
                 "current_relation": current_relation,
                 "relation_stats": {str(k): dict(v) for k, v in relation_stats.items()},
                 "metrics": {**_metrics, "duration_seconds": round(time.perf_counter() - _started_at, 4)},
                 "percent": round(totals["processed"] * 100 / total) if total else 100}
        if progress_callback:
            progress_callback(state)
    report(True, "Preparando copia de seguridad")
    for relation, src_path, dest_path in all_files:
        stats = relation_stats[relation["id"]]
        current_relation = relation["name"]
        current_path = src_path
        current_file_status = "PROCESSING"
        current_file_detail = ""
        if cancel_event is not None and cancel_event.is_set():
            report(False, "Backup cancelado por el usuario", os.path.basename(src_path))
            # Preserve a compact audit trail even when cancellation interrupts the
            # loop before the normal end-of-catalog summaries are emitted.
            for summary_relation in relations:
                summary_stats = relation_stats[summary_relation["id"]]
                if summary_stats["processed"] or summary_stats["errors"]:
                    emit_event(
                        db_path, "WARNING", "backup",
                        f"Backup cancelado en «{summary_stats['name']}»: "
                        f"{summary_stats['processed']}/{summary_stats['total']} archivos procesados, "
                        f"{summary_stats['copied']} copiados, {summary_stats['skipped']} omitidos y "
                        f"{summary_stats['errors']} errores.",
                        details={"relation_id": summary_relation["id"], **summary_stats},
                    )
            totals["relation_stats"] = {str(k): dict(v) for k, v in relation_stats.items()}
            return totals
        logger.debug("Backup debug: evaluating source=%s destination=%s", src_path, dest_path)
        src_crc = None
        counted_cache = False
        try:
            destination = relation["destination_path"]
            dest_path = _safe_destination_path(destination, dest_path)
            previous = indexes[relation["id"]].get((src_path, dest_path))
            source_signature = _signature(src_path)
            if source_signature is None:
                raise IOError("El archivo de origen ya no se puede leer.")
            destination_signature = _signature(dest_path)
            # Fast path: nothing changed, so do not open, validate or write anything.
            # verified_at is not refreshed here, so the full re-check does expire.
            if (previous and destination_signature
                    and previous["source"] == source_signature
                    and previous["destination"] == destination_signature[:2]
                    and time.time() - previous["verified_at"] < backup_cache_ttl):
                counted_cache = True
                _metrics["cache_hits"] += 1
                current_file_status = "SKIPPED"
                current_file_detail = "Sin cambios desde la última copia verificada."
                for key in ("skipped", "skipped_existing_destination", "reused_previous_result"):
                    totals[key] += 1
                    stats[key] += 1
                continue
            counted_cache = True
            _metrics["cache_misses"] += 1
            _metrics["crc_calculations"] += 1
            _metrics["bytes_hashed"] += source_signature[0]
            src_crc, src_sha = _hash_file(src_path)
            validation, detail = _semantic_validation(src_path, db_path, configured_extensions)
            if validation == "INVALID":
                totals["invalid"] += 1
                raise IOError("El archivo no supera la validación de formato: " + detail)
            if validation == "UNVALIDATED":
                totals["unvalidated"] += 1
                stats["unvalidated"] += 1
                if classify_file_type(src_path, db_path, configured_extensions) in {"Fotos", "Vídeos"}:
                    raise IOError("El archivo de foto/vídeo no ha podido validarse con la utilidad externa: " + detail)
            if previous and previous["source"][:2] == source_signature[:2] and previous["sha256"] != src_sha:
                raise IOError("El contenido del origen cambió sin cambiar tamaño ni fecha (posible "
                              "corrupción o manipulación); se conserva la copia anterior.")
            dst_sha = None
            if destination_signature:
                _metrics["crc_calculations"] += 1
                _metrics["bytes_hashed"] += destination_signature[0]
                dst_sha = _hash_file(dest_path)[1]
            if dst_sha == src_sha:
                current_file_status = "SKIPPED"
                current_file_detail = "La copia de destino ya coincide con el origen (SHA-256)."
                for key in ("skipped", "skipped_existing_destination"):
                    totals[key] += 1
                    stats[key] += 1
            else:
                # An unchanged source with a different copy means the copy was damaged: repair it.
                damaged_copy = bool(previous and previous["sha256"] == src_sha)
                if (dst_sha and not damaged_copy
                        and source_signature[1] < destination_signature[1] - MTIME_TOLERANCE_NS):
                    totals["crc_conflicts"] += 1
                    stats["crc_conflicts"] += 1
                    current_file_status = "CONFLICT"
                    current_file_detail = "El origen es más antiguo que la copia; no se sobrescribe."
                    totals["conflicts"].append({
                        "relation_id": relation["id"], "relation_name": relation["name"],
                        "relative_path": os.path.relpath(src_path, relation["source_path"]),
                        "source_path": src_path, "destination_path": dest_path})
                    continue
                os.makedirs(os.path.dirname(dest_path), exist_ok=True)
                if dst_sha:
                    _keep_version(destination, dest_path)
                _metrics["crc_calculations"] += 1
                _metrics["bytes_hashed"] += source_signature[0]
                _copy_and_verify_backup_file(src_path, dest_path, src_sha,
                                             crc_calculator=lambda path: _hash_file(path)[1])
                reason = "copied_updated_destination" if dst_sha else "copied_missing_destination"
                for key in ("copied", reason):
                    totals[key] += 1
                    stats[key] += 1
                current_file_status = "COPIED"
                current_file_detail = "Copia realizada y SHA-256 verificado."
            _save_index(db_path, relation["id"], src_path, dest_path, source_signature, src_sha)
            with connect_db(db_path) as conn:
                conn.execute(
                    """INSERT OR REPLACE INTO backup_manifest
                       (filepath, backup_path, crc32, size, verified_at)
                       VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)""",
                    (src_path, dest_path, src_crc, source_signature[0]))
            mark_file_state(db_path, "backup", relation["id"], src_path, dest_path,
                            state="completed", source_crc=src_crc, destination_crc=src_crc, verified=True)
        except Exception as exc:
            if not counted_cache:
                _metrics["cache_misses"] += 1
            current_file_status = "ERROR"
            current_file_detail = str(exc)
            try:
                mark_file_state(db_path, "backup", relation["id"], src_path, dest_path,
                                state="error", source_crc=src_crc, detail=str(exc))
            except Exception:
                logger.debug("No se pudo guardar el estado de error de %s", src_path, exc_info=True)
            totals["errors"] += 1
            stats["errors"] += 1
            if "no supera la validación de formato" in str(exc):
                stats["invalid"] += 1
            detail = f"Relación «{relation['name']}» (ID {relation['id']}), archivo {src_path}: {exc}"
            logger.error(detail)
            emit_event(db_path, "ERROR", "backup", detail, details={
                "relation_id": relation["id"], "relation_name": relation["name"],
                "source_path": src_path, "destination_path": dest_path, "error": str(exc)
            })
        finally:
            totals["processed"] += 1
            stats["processed"] += 1
            _metrics["files_processed"] += 1
            report(True, "Copiando y verificando", os.path.basename(src_path))
    for relation in relations:
        stats = relation_stats[relation["id"]]
        message = (
            f"Relación «{stats['name']}»: {stats['processed']} archivos comprobados (de {stats['total']} detectados), "
            f"{stats['copied']} copiados, {stats['skipped']} ya estaban actualizados, "
            f"{stats['errors']} errores; "
            f"{stats['copied_missing_destination']} copiados por ausencia en destino, "
            f"{stats.get('copied_updated_destination', 0)} actualizados por CRC diferente, "
            f"{stats['copied_invalid_destination']} copiados por destino inválido, "
            f"{stats['skipped_existing_destination']} omitidos por existencia en destino, "
            f"{stats.get('reused_previous_result', 0)} resultados incrementales reutilizados, "
            f"{stats['crc_conflicts']} conflictos CRC32 pendientes de decisión."
        )
        # Pending CRC conflicts need operator attention even when no I/O error
        # occurred. Keep the per-relation summary at WARNING so dashboards and
        # notifications cannot present an unresolved backup as fully clean.
        emit_event(
            db_path,
            "WARNING" if stats["errors"] or stats["crc_conflicts"] else "INFO",
            "backup",
            message,
            details={"relation_id": relation["id"], "relation_name": stats["name"],
                     "source_path": relation["source_path"],
                     "destination_path": relation["destination_path"], **stats},
        )
    final_step = (
        "Backup finalizado con errores"
        if totals["errors"] else "Backup finalizado"
    )
    report(False, final_step)
    totals["relation_stats"] = {str(k): dict(v) for k, v in relation_stats.items()}
    return totals


def _configured_excluded_extensions(db_path):
    """Read globally excluded file extensions from Settings, normalized to lowercase."""
    try:
        with connect_db(db_path) as conn:
            row = conn.execute(
                "SELECT value FROM config WHERE key = 'exclude_file_extensions'"
            ).fetchone()
    except Exception:
        logger.warning("No se pudo leer la lista de extensiones excluidas", exc_info=True)
        return set()
    values = (row[0] if row and row[0] else "").replace(";", ",").split(",")
    extensions = set()
    for value in values:
        extension = value.strip().lower()
        if not extension:
            continue
        if not extension.startswith("."):
            extension = "." + extension
        if extension not in {".", ".."}:
            extensions.add(extension)
    return extensions



def audit_backup_integrity(db_path, relation_ids=None):
    """Audit configured backups without writing to source, destination, or manifests.

    Every eligible source file is checked against its destination using file size
    and CRC32. Destination-only files are reported as extras. No cache or manifest
    result is trusted, so this is a full on-demand audit rather than an incremental
    backup operation.
    """
    relations = list_filesystem_backup_relations(db_path, enabled_only=True)
    if relation_ids is not None:
        selected_ids = {int(value) for value in relation_ids}
        relations = [relation for relation in relations if relation["id"] in selected_ids]

    excluded_folders = _configured_excluded_folders(db_path)
    excluded_extensions = _configured_excluded_extensions(db_path)
    report = {
        "status": "OK",
        "catalogs_checked": 0,
        "files_checked": 0,
        "verified": 0,
        "missing": 0,
        "size_mismatch": 0,
        "checksum_mismatch": 0,
        "unreadable": 0,
        "extra_destination": 0,
        "catalog_errors": 0,
        "findings": [],
        "relations": [],
    }

    def finding(relation, relative_path, status, source_path=None, destination_path=None, detail=None):
        report["findings"].append({
            "relation_id": relation["id"],
            "relation_name": relation["name"],
            "relative_path": relative_path,
            "status": status,
            "source_path": source_path,
            "destination_path": destination_path,
            "detail": detail,
        })
        if status in report and isinstance(report[status], int):
            report[status] += 1
        if status != "verified":
            report["status"] = "WARNING"

    for relation in relations:
        source_root = relation["source_path"]
        destination_root = relation["destination_path"]
        if not destination_root:
            continue
        relation_result = {
            "relation_id": relation["id"], "name": relation["name"],
            "files_checked": 0, "verified": 0, "missing": 0,
            "size_mismatch": 0, "checksum_mismatch": 0,
            "unreadable": 0, "extra_destination": 0,
        }
        report["relations"].append(relation_result)
        if not os.path.isdir(source_root) or not os.path.isdir(destination_root):
            report["status"] = "WARNING"
            finding(
                relation, ".", "catalog_errors", source_root, destination_root,
                "El origen o el destino del catálogo no está disponible.",
            )
            continue

        source_relatives = set()
        destination_relatives = set()
        stored = {key[1]: entry["sha256"] for key, entry in _load_index(db_path, relation["id"]).items()}
        for root, dirs, files in os.walk(source_root):
            dirs[:] = sorted(
                name for name in dirs
                if name not in excluded_folders
                and not os.path.islink(os.path.join(root, name))
            )
            for filename in sorted(files):
                source_path = os.path.join(root, filename)
                if os.path.islink(source_path):
                    continue
                if os.path.splitext(filename)[1].lower() in excluded_extensions:
                    continue
                relative = os.path.relpath(source_path, source_root)
                source_relatives.add(relative)
                destination_path = os.path.join(destination_root, relative)
                report["files_checked"] += 1
                relation_result["files_checked"] += 1
                try:
                    destination_path = _safe_destination_path(destination_root, destination_path)
                except ValueError as exc:
                    finding(relation, relative, "unreadable", source_path, destination_path, str(exc))
                    relation_result["unreadable"] += 1
                    continue
                if not os.path.isfile(destination_path):
                    finding(relation, relative, "missing", source_path, destination_path,
                            "No existe el archivo correspondiente en el destino.")
                    relation_result["missing"] += 1
                    continue
                try:
                    expected = stored.get(destination_path)
                    if expected and _hash_file(destination_path)[1] != expected:
                        finding(relation, relative, "checksum_mismatch", source_path, destination_path,
                                "La copia ya no coincide con el SHA-256 guardado al crearla.")
                        relation_result["checksum_mismatch"] += 1
                        continue
                    source_size = os.path.getsize(source_path)
                    destination_size = os.path.getsize(destination_path)
                    if source_size != destination_size:
                        finding(relation, relative, "size_mismatch", source_path, destination_path,
                                f"Tamaños distintos: origen={source_size}, destino={destination_size}.")
                        relation_result["size_mismatch"] += 1
                        continue
                    source_crc = calculate_crc32(source_path)
                    destination_crc = calculate_crc32(destination_path)
                    if source_crc is None or destination_crc is None:
                        finding(relation, relative, "unreadable", source_path, destination_path,
                                "No se pudo calcular el CRC32 de uno de los archivos.")
                        relation_result["unreadable"] += 1
                    elif str(source_crc).lower() != str(destination_crc).lower():
                        finding(relation, relative, "checksum_mismatch", source_path, destination_path,
                                "Los CRC32 del origen y el destino no coinciden.")
                        relation_result["checksum_mismatch"] += 1
                    else:
                        report["verified"] += 1
                        relation_result["verified"] += 1
                except OSError as exc:
                    finding(relation, relative, "unreadable", source_path, destination_path,
                            f"No se pudo leer el archivo: {type(exc).__name__}")
                    relation_result["unreadable"] += 1

        for root, dirs, files in os.walk(destination_root):
            dirs[:] = sorted(
                name for name in dirs
                if name != VERSIONS_DIR and name not in excluded_folders
                and not os.path.islink(os.path.join(root, name))
            )
            for filename in sorted(files):
                destination_path = os.path.join(root, filename)
                if os.path.islink(destination_path):
                    continue
                if os.path.splitext(filename)[1].lower() in excluded_extensions:
                    continue
                relative = os.path.relpath(destination_path, destination_root)
                destination_relatives.add(relative)
                if relative not in source_relatives:
                    finding(relation, relative, "extra_destination", None, destination_path,
                            "El archivo existe en destino pero no en el origen.")
                    relation_result["extra_destination"] += 1

        report["catalogs_checked"] += 1

    summary = (
        "Auditoría de integridad de backups completada: "
        f"{report['files_checked']} archivos comprobados, {report['verified']} correctos, "
        f"{report['missing']} ausentes, {report['size_mismatch']} con tamaño distinto, "
        f"{report['checksum_mismatch']} con CRC32 distinto, {report['unreadable']} ilegibles, "
        f"{report['extra_destination']} adicionales en destino y {report['catalog_errors']} errores de catálogo."
    )
    emit_event(
        db_path, "INFO" if report["status"] == "OK" else "WARNING",
        "backup_audit", summary, details=report,
    )
    return report

def _configured_excluded_folders(db_path):
    """Read folder names excluded in Settings without changing the database."""
    try:
        with connect_db(db_path) as conn:
            row = conn.execute(
                "SELECT value FROM config WHERE key = 'exclude_folders'"
            ).fetchone()
    except Exception:
        logger.warning("No se pudo leer la lista de directorios excluidos", exc_info=True)
        return set()
    return {
        value.strip()
        for value in (row[0] if row and row[0] else "").split(",")
        if value.strip()
    }


def reconcile_catalog_file_registry(db_path, inventory_by_relation=None):
    """Register source files, reusing a caller's inventory when supplied.

    inventory_by_relation maps relation IDs to (filepath, stat_result) pairs.
    This avoids walking and stat-ing each catalog twice during reconciliation.
    """
    ensure_filesystem_backup_table(db_path)
    ensure_operation_file_state_table(db_path)
    excluded_folders = _configured_excluded_folders(db_path)
    excluded_extensions = _configured_excluded_extensions(db_path)
    relations = list_filesystem_backup_relations(db_path, enabled_only=True)
    discovered = inserted = 0
    new_files = []
    with connect_db(db_path) as conn:
        for relation in relations:
            source = relation["source_path"]
            if inventory_by_relation is not None:
                candidates = iter(inventory_by_relation.get(int(relation["id"]), []))
            else:
                if not os.path.isdir(source):
                    logger.warning(
                        "No se puede reconciliar el catálogo '%s': origen no accesible: %s",
                        relation["name"], source,
                    )
                    continue

                def walk_candidates(source_path=source):
                    for root, dirs, files in os.walk(source_path):
                        dirs[:] = sorted(
                            directory for directory in dirs
                            if directory not in excluded_folders
                            and not os.path.islink(os.path.join(root, directory))
                        )
                        for filename in sorted(files):
                            filepath = os.path.join(root, filename)
                            try:
                                stat = os.stat(filepath)
                            except OSError:
                                continue
                            yield filepath, stat

                candidates = walk_candidates()

            for filepath, stat in candidates:
                if os.path.splitext(filepath)[1].lower() in excluded_extensions:
                    continue
                discovered += 1
                mtime_ns = getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1_000_000_000))
                cursor = conn.execute(
                    """INSERT OR IGNORE INTO operation_file_state
                       (operation, relation_id, filepath, destination_path, state,
                        source_size, source_mtime_ns, detail)
                       VALUES ('integrity', ?, ?, '', 'pending', ?, ?, 'CRC pendiente de cálculo')""",
                    (relation["id"], filepath, stat.st_size, mtime_ns),
                )
                if cursor.rowcount > 0:
                    inserted += 1
                    new_files.append({
                        "relation_id": relation["id"], "catalog_name": relation["name"],
                        "filepath": filepath, "mtime": stat.st_mtime,
                        "size": stat.st_size, "mtime_ns": mtime_ns,
                    })
                else:
                    existing = conn.execute(
                        """SELECT source_size, source_mtime_ns FROM operation_file_state
                           WHERE operation='integrity' AND relation_id=?
                             AND filepath=? AND destination_path=''""",
                        (relation["id"], filepath),
                    ).fetchone()
                    if existing and (existing[0] != stat.st_size or existing[1] != mtime_ns):
                        conn.execute(
                            """UPDATE operation_file_state
                               SET source_size=?, source_mtime_ns=?, state='pending',
                                   source_crc=NULL, destination_crc=NULL,
                                   detail='Metadatos cambiados; CRC pendiente de refresco',
                                   verified_at=NULL, updated_at=CURRENT_TIMESTAMP
                               WHERE operation='integrity' AND relation_id=?
                                 AND filepath=? AND destination_path=''""",
                            (stat.st_size, mtime_ns, relation["id"], filepath),
                        )

    already_registered = max(0, discovered - inserted)
    summary = {
        "catalogs": [relation["name"] for relation in relations],
        "discovered": discovered,
        "already_registered": already_registered,
        "inserted": inserted,
    }
    message = (
        "Actualización del catálogo de ficheros completada: "
        f"{discovered} presentes en origen, {already_registered} ya registrados "
        f"y {inserted} nuevos añadidos a la base de datos."
    )
    logger.info(message)
    emit_event(db_path, "INFO", "catalog", message, details=summary)
    return {
        "discovered": discovered,
        "already_registered": already_registered,
        "inserted": inserted,
        "new_files": new_files,
    }


def _integrity_cache_ttl_seconds(db_path):
    """Use the configured integrity validity window, with a safe default."""
    try:
        with connect_db(db_path) as conn:
            row = conn.execute(
                "SELECT value FROM config WHERE key = 'integrity_validity_hours'"
            ).fetchone()
        hours = int(row[0]) if row and row[0] else 8
        hours = max(1, min(8760, hours))
    except Exception:
        hours = 8
    return hours * 60 * 60


def _find_duplicate_groups_from_cache(db_path, catalog_files, *, max_age_seconds):
    """Group current catalog files by their persisted CRC using SQLite's CRC index.

    A temporary list of paths from the current filesystem walk prevents old
    manifest entries (for files that were deleted or are no longer in the
    selected catalogs) from appearing as duplicates. The recorded size, mtime,
    and verification time must still match before a checksum can be used.
    """
    ensure_operation_file_state_table(db_path)
    current_rows = []
    for relation, filepath, _filename, _relative_path, _destination in catalog_files:
        try:
            stat = os.stat(filepath)
        except OSError:
            continue
        current_rows.append((
            relation["id"],
            filepath,
            relation["name"],
            stat.st_size,
            getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1_000_000_000)),
        ))

    if not current_rows:
        return []

    verified_after = time.time() - max(0, int(max_age_seconds))
    grouped = {}
    with connect_db(db_path) as conn:
        conn.execute("""
            CREATE TEMP TABLE current_duplicate_files (
                relation_id INTEGER NOT NULL,
                filepath TEXT NOT NULL,
                catalog_name TEXT NOT NULL,
                file_size INTEGER NOT NULL,
                file_mtime_ns INTEGER NOT NULL,
                PRIMARY KEY (relation_id, filepath)
            ) WITHOUT ROWID
        """)
        conn.executemany("""
            INSERT OR REPLACE INTO current_duplicate_files
                (relation_id, filepath, catalog_name, file_size, file_mtime_ns)
            VALUES (?, ?, ?, ?, ?)
        """, current_rows)

        rows = conn.execute("""
            WITH valid_files AS (
                SELECT
                    state.source_crc AS crc32,
                    current.file_size AS size,
                    current.catalog_name AS catalog,
                    current.filepath AS filepath
                FROM operation_file_state AS state
                    INDEXED BY idx_operation_file_state_crc_groups
                JOIN current_duplicate_files AS current
                  ON current.relation_id = state.relation_id
                 AND current.filepath = state.filepath
                 AND current.file_size = state.source_size
                 AND current.file_mtime_ns = state.source_mtime_ns
                WHERE state.operation = 'duplicates'
                  AND state.state = 'completed'
                  AND state.destination_path = ''
                  AND state.source_crc IS NOT NULL
                  AND LENGTH(TRIM(state.source_crc)) > 0
                  AND state.verified_at >= ?
            ),
            duplicate_groups AS (
                SELECT crc32, size
                FROM valid_files
                GROUP BY crc32, size
                HAVING COUNT(*) > 1
            )
            SELECT valid.crc32, valid.size, valid.catalog, valid.filepath
            FROM valid_files AS valid
            JOIN duplicate_groups AS duplicates
              ON duplicates.crc32 = valid.crc32
             AND duplicates.size = valid.size
            ORDER BY valid.crc32, valid.size, valid.filepath
        """, (verified_after,)).fetchall()

    for row in rows:
        key = (row[0], row[1])
        grouped.setdefault(key, []).append({
            "catalog": row[2],
            "path": row[3],
        })

    return [
        {"crc32": crc32, "size": size, "files": files}
        for (crc32, size), files in grouped.items()
    ]


def _path_is_selected(relative_path, selected_entries, excluded_entries):
    """Apply explicit file/folder selection; the most specific node wins."""
    rel = relative_path.replace(os.sep, '/').strip('/')
    best_depth, selected = -1, False
    for entries, state in ((selected_entries, True), (excluded_entries, False)):
        for entry in entries:
            base = entry.get("path", "").strip("/")
            is_catalog_root = base == "" and entry.get("type") == "directory"
            matches = is_catalog_root or (
                bool(base) and (
                    rel == base
                    or (entry.get("type") == "directory" and rel.startswith(base + "/"))
                )
            )
            if matches:
                depth = 0 if is_catalog_root else base.count("/") + 1
                if depth > best_depth or (depth == best_depth and not state):
                    best_depth, selected = depth, state
    return selected


def run_catalog_operation(db_path, operation, relation_ids, cancel_event=None, progress_callback=None, selected_paths=None, excluded_paths=None):
    """Run a selected operation against currently configured logical catalogs."""
    from collections import defaultdict

    if operation not in {"backup", "backup_verification", "crc", "duplicates", "integrity"}:
        raise ValueError("Operación de catálogo no válida.")
    selected_ids = {int(value) for value in relation_ids}
    relations = list_filesystem_backup_relations(db_path, enabled_only=True)
    relations = [r for r in relations if r["id"] in selected_ids]
    if len(relations) != len(selected_ids):
        raise ValueError("Uno o varios catálogos ya no existen o están desactivados.")
    if not relations:
        raise ValueError("Selecciona al menos un catálogo.")
    if operation in {"backup", "backup_verification"}:
        without_destination = [r["name"] for r in relations if not r.get("destination_path")]
        if without_destination:
            raise ValueError("Estas operaciones requieren destino: " + ", ".join(without_destination))
    selected_paths = selected_paths or {}
    excluded_paths = excluded_paths or {}
    if operation == "backup":
        return run_configured_filesystem_backups(
            db_path, progress_callback=progress_callback, cancel_event=cancel_event,
            relation_ids=selected_ids, selected_paths=selected_paths, excluded_paths=excluded_paths,
        )
    result = {"operation": operation, "catalogs": [r["name"] for r in relations],
              "processed": 0, "errors": 0, "issues": [], "groups": []}
    if operation == "duplicates":
        result.update(method="sqlite_cached_crc32_size", preview_policy="images_only")

    grouped = defaultdict(list)
    excluded_folders = _configured_excluded_folders(db_path)
    excluded_extensions = _configured_excluded_extensions(db_path)
    # La integridad recorre los catálogos seleccionados directamente. No hace falta
    # reconciliar antes el registro del catálogo: eso provoca un escaneo adicional
    # y mezcla una tarea de catálogo (filesystem_backup) con la comprobación de
    # integridad. Los archivos nuevos se registran cuando mark_file_state guarda
    catalog_files = []
    files_discovered = 0
    registered_crc_paths = {}
    if operation == "crc":
        # Manual CRC refresh must not discover or register files. Only paths
        # already present in the catalog registry are eligible for this task.
        with connect_db(db_path) as conn:
            for row in conn.execute(
                """SELECT relation_id, filepath FROM operation_file_state
                   WHERE operation='integrity' AND destination_path=''"""
            ).fetchall():
                registered_crc_paths.setdefault(int(row[0]), set()).add(row[1])
    if progress_callback:
        progress_callback({
            "progress": 0,
            "message": "Preparando catálogo: iniciando recorrido de ficheros.",
            "catalog_total": 0,
            "pending_total": 0,
        })
    for relation in relations:
        source = relation["source_path"]
        if not os.path.isdir(source):
            result["errors"] += 1
            result["issues"].append({"catalog": relation["name"], "path": source,
                                     "error": "No existe el directorio de origen."})
            continue
        destination = relation.get("destination_path")
        if progress_callback:
            progress_callback({
                "progress": 0,
                "message": f"Preparando catálogo {relation['name']}: localizando ficheros.",
                "catalog_total": files_discovered,
                "pending_total": 0,
            })
        selected_entries = selected_paths.get(str(relation["id"]), selected_paths.get(relation["id"], []))
        excluded_entries = excluded_paths.get(str(relation["id"]), excluded_paths.get(relation["id"], []))
        for root, dirs, files in os.walk(source, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in excluded_folders and not os.path.islink(os.path.join(root, d)))
            for filename in sorted(files):
                if os.path.splitext(filename)[1].lower() in excluded_extensions:
                    continue
                src = os.path.join(root, filename)
                if operation == "crc" and src not in registered_crc_paths.get(relation["id"], set()):
                    continue
                rel = os.path.relpath(src, source).replace(os.sep, '/')
                if selected_paths and not _path_is_selected(rel, selected_entries, excluded_entries):
                    continue
                if os.path.islink(src) or not os.path.isfile(src):
                    continue
                dst = os.path.join(destination, rel) if destination else None
                catalog_files.append((relation, src, filename, rel, dst))
                files_discovered += 1
                # Large libraries can spend appreciable time just enumerating their
                # files. Report periodic heartbeats so the task is visibly alive
                if progress_callback and files_discovered % 500 == 0:
                    progress_callback({
                        "progress": 0,
                        "message": (
                            f"Preparando catálogo {relation['name']}: "
                            f"{files_discovered} ficheros localizados."
                        ),
                        "catalog_total": files_discovered,
                        "pending_total": 0,
                    })

    catalog_total = len(catalog_files)
    integrity_ttl = _integrity_cache_ttl_seconds(db_path) if operation in {"integrity", "duplicates", "crc"} else None
    files_to_process = []
    for item in catalog_files:
        relation, src, filename, rel, dst = item
        needs_check = True
        if operation in {"integrity", "crc"}:
            needs_check = not cache_is_valid(
                db_path, "integrity", relation["id"], src, "",
                max_age_seconds=integrity_ttl,
            )
            if operation == "integrity" and os.path.splitext(src)[1].lower() == ".pdf":
                needs_check = True
        if needs_check:
            files_to_process.append(item)

    total = len(files_to_process)
    result["catalog_total"] = catalog_total
    result["pending_total"] = total
    logger.info("Operación %s: catálogo=%s archivos; requieren comprobación=%s.",
                operation, catalog_total, total)
    if progress_callback:
        progress_callback({
            "progress": 0 if total else 100,
            "message": f"Catálogo: {catalog_total} archivos; requieren comprobación: {total}",
            "catalog_total": catalog_total,
            "pending_total": total,
        })

    processed = 0
    for relation, src, filename, rel, dst in files_to_process:
        if cancel_event is not None and cancel_event.is_set():
            result["cancelled"] = True
            return result
        try:
            size = os.path.getsize(src)
            src_crc = None
            cached_operation_result = False
            # Reuse persisted CRCs whenever the source's size/mtime signature
            # and cache TTL are still valid. Exact-duplicate detection can also
            # reuse the CRC created by a recent integrity scan, avoiding a full
            # read of every file on its first run after an integrity check.
            cache_duplicate_crc = False
            if operation in {"integrity", "backup_verification", "duplicates", "crc"}:
                try:
                    cache_operation = "integrity" if operation == "crc" else operation
                    cached_operation_result = cache_is_valid(
                        db_path, cache_operation, relation["id"], src,
                        dst if operation == "backup_verification" else "",
                        max_age_seconds=integrity_ttl if operation in {"integrity", "duplicates", "crc"} else None,
                    )
                    # A prior integrity result predates the PDF structural check.
                    # Until validator-versioning is persisted, always revalidate PDFs
                    # so an old CRC-only cache entry cannot bypass the new check.
                    if operation == "integrity" and os.path.splitext(src)[1].lower() == ".pdf":
                        cached_operation_result = False
                    if cached_operation_result:
                        with connect_db(db_path) as conn:
                            cached_row = conn.execute(
                                """SELECT source_crc, destination_crc
                                   FROM operation_file_state
                                   WHERE operation=? AND relation_id=? AND filepath=?
                                     AND destination_path=?""",
                                (cache_operation, relation["id"], src,
                                 dst if operation == "backup_verification" else ""),
                            ).fetchone()
                        src_crc = cached_row[0] if cached_row else None
                        # A metadata cache hit without a stored CRC is not reusable.
                        if not src_crc:
                            cached_operation_result = False
                        if operation == "backup_verification" and (
                            not cached_row or str(cached_row[1] or "").upper() != str(src_crc or "").upper()
                        ):
                            cached_operation_result = False
                    if operation == "duplicates" and not cached_operation_result:
                        # Integrity CRCs use their own operation key and a
                        # configurable, shorter TTL. Reuse one only if the
                        # source signature is still current and the result is fresh.
                        if cache_is_valid(
                            db_path, "integrity", relation["id"], src, "",
                            max_age_seconds=integrity_ttl,
                        ):
                            with connect_db(db_path) as conn:
                                integrity_row = conn.execute(
                                    """SELECT source_crc FROM operation_file_state
                                       WHERE operation='integrity' AND relation_id=?
                                         AND filepath=? AND destination_path=''""",
                                    (relation["id"], src),
                                ).fetchone()
                            if integrity_row and integrity_row[0]:
                                src_crc = integrity_row[0]
                                cached_operation_result = True
                                cache_duplicate_crc = True
                except Exception:
                    cached_operation_result = False
            if not cached_operation_result:
                src_crc = calculate_crc32(src)
                if operation == "duplicates":
                    cache_duplicate_crc = True
            if not src_crc:
                raise IOError("No se pudo calcular CRC32.")
            if operation == "duplicates" and cache_duplicate_crc:
                # Seed/refresh the duplicate-operation cache after obtaining a
                # trustworthy CRC, so subsequent duplicate scans need only stat
                # files and read the cached checksums from SQLite.
                try:
                    mark_file_state(
                        db_path, "duplicates", relation["id"], src, "",
                        state="completed", source_crc=src_crc, verified=True,
                    )
                except Exception:
                    logger.debug("No se pudo guardar el CRC reutilizable de %s", src, exc_info=True)
            result["processed"] += 1
            if operation == "integrity":
                # CRC refresh persists the current source CRC in the integrity manifest.
                # Other file types retain their current integrity behaviour.
                if os.path.splitext(src)[1].lower() == ".pdf":
                    validation, detail = _semantic_validation(src, db_path)
                    if validation == "INVALID":
                        result["errors"] += 1
                        result["issues"].append({
                            "catalog": relation["name"], "path": rel,
                            "issue": "invalid_pdf", "error": detail,
                        })
                        mark_file_state(
                            db_path, "integrity", relation["id"], src, "",
                            state="invalid", source_crc=src_crc, detail=detail,
                        )
                    elif validation == "UNVALIDATED":
                        result["issues"].append({
                            "catalog": relation["name"], "path": rel,
                            "issue": "unvalidated_pdf", "error": detail,
                        })
                        mark_file_state(
                            db_path, "integrity", relation["id"], src, "",
                            state="unvalidated", source_crc=src_crc, detail=detail,
                        )
                    else:
                        mark_file_state(
                            db_path, "integrity", relation["id"], src, "",
                            state="completed", source_crc=src_crc, verified=True,
                        )
                else:
                    mark_file_state(
                        db_path, "integrity", relation["id"], src, "",
                        state="completed", source_crc=src_crc, verified=True,
                    )
            elif operation == "crc":
                # Refresh the source CRC cache incrementally; valid cached CRCs are
                # reused, while missing/expired/changed entries are recalculated.
                mark_file_state(
                    db_path, "integrity", relation["id"], src, "",
                    state="completed", source_crc=src_crc, verified=True,
                )
                if destination:
                    if not os.path.isfile(dst):
                        result["issues"].append({"catalog": relation["name"], "path": rel,
                                                 "issue": "missing_destination"})
                    else:
                        dst_crc = calculate_crc32(dst)
                        if dst_crc != src_crc:
                            result["issues"].append({"catalog": relation["name"], "path": rel,
                                                     "issue": "crc_mismatch", "source_crc": src_crc,
                                                     "destination_crc": dst_crc})
                else:
                    grouped[(src_crc, size)].append({"catalog": relation["name"], "path": src})
            elif operation == "backup_verification":
                if not os.path.isfile(dst):
                    result["issues"].append({"catalog": relation["name"], "path": rel,
                                             "issue": "missing_backup"})
                else:
                    if cached_operation_result:
                        dst_crc = src_crc
                    else:
                        dst_crc = calculate_crc32(dst)
                    if dst_crc != src_crc:
                        result["issues"].append({"catalog": relation["name"], "path": rel,
                                                 "issue": "crc_mismatch", "source_crc": src_crc,
                                                 "destination_crc": dst_crc})
                        mark_file_state(
                            db_path, "backup_verification", relation["id"], src, dst,
                            state="error", source_crc=src_crc, destination_crc=dst_crc,
                            detail="CRC32 distinto entre origen y destino",
                        )
                    else:
                        mark_file_state(
                            db_path, "backup_verification", relation["id"], src, dst,
                            state="completed", source_crc=src_crc, destination_crc=dst_crc,
                            verified=True,
                        )
        except (OSError, IOError) as exc:
            result["errors"] += 1
            result["issues"].append({"catalog": relation["name"], "path": rel, "error": str(exc)})
        processed += 1
        if progress_callback:
            percent = round(processed / max(1, total) * 100)
            progress_callback({
                "progress": min(99, percent) if total else 100,
                "message": (
                    f"Refrescando CRCs de catálogo: {relation['name']} "
                    f"({processed}/{total} pendientes; catálogo: {catalog_total})"
                    if operation == "crc" else
                    f"{relation['name']}: {filename} ({processed}/{total} pendientes; "
                    f"catálogo: {catalog_total})"
                ),
                "catalog_total": catalog_total,
                "pending_total": total,
            })
    if operation == "duplicates":
        # CRC groups are calculated in SQLite through the checksum index; only
        # valid checksums for paths present in this run's catalog walk are used.
        result["groups"] = _find_duplicate_groups_from_cache(
            db_path, catalog_files, max_age_seconds=integrity_ttl
        )
        result["duplicate_files"] = sum(
            max(0, len(group["files"]) - 1) for group in result["groups"]
        )
        result["group_count"] = len(result["groups"])
    elif operation == "crc":
        result["groups"] = [
            {"crc32": crc, "size": size, "files": items}
            for (crc, size), items in grouped.items()
        ]
    result["issue_count"] = len(result["issues"])
    if operation in {"integrity", "crc"}:
        summary = (
            f"Integridad finalizada para {', '.join(result['catalogs'])}: "
            f"{result['processed']} archivos procesados de {catalog_total}; "
            f"{result['errors']} errores."
        )
        logger.info(summary)
        emit_event(db_path, "WARNING" if result["errors"] else "INFO", "integrity", summary, details={
            "catalogs": result["catalogs"],
            "catalog_total": catalog_total,
            "pending_total": total,
            "processed": result["processed"],
            "errors": result["errors"],
            "issue_count": result["issue_count"],
            "cancelled": bool(result.get("cancelled")),
        })
    return result


def _safe_destination_path(destination_root, destination_path):
    """Reject destination paths that traverse symlink components below the root.

    A symlinked destination subdirectory could otherwise redirect a backup write
    outside the configured destination even when the source walk itself is safe.
    The configured root may itself be a symlink; it is resolved once and treated
    as the trusted boundary.
    """
    root_real = os.path.realpath(destination_root)
    root_absolute = os.path.abspath(destination_root)
    destination_absolute = os.path.abspath(destination_path)
    try:
        relative = os.path.relpath(destination_absolute, root_absolute)
        if relative == os.pardir or relative.startswith(os.pardir + os.sep) or os.path.isabs(relative):
            raise ValueError("La ruta de destino está fuera del directorio de backup.")
        candidate = os.path.join(root_real, relative)
        if os.path.commonpath([root_real, os.path.abspath(candidate)]) != root_real:
            raise ValueError("La ruta de destino está fuera del directorio de backup.")
    except ValueError as exc:
        raise ValueError(f"Ruta de destino no segura: {exc}") from exc

    current = root_real
    for component in relative.split(os.sep):
        if component in ("", "."):
            continue
        current = os.path.join(current, component)
        if os.path.islink(current):
            raise ValueError(
                "La ruta de destino atraviesa un enlace simbólico; se omite por seguridad."
            )
    return candidate


def _copy_and_verify_backup_file(source_path, destination_path, expected_crc, crc_calculator=None):
    """Copy to a sibling temporary file, verify it, then atomically replace the destination."""
    fd, temp_path = tempfile.mkstemp(
        prefix=".datasentinel-", suffix=".tmp", dir=os.path.dirname(destination_path)
    )
    os.close(fd)
    try:
        shutil.copy2(source_path, temp_path)
        copied_crc = (crc_calculator or calculate_crc32)(temp_path)
        if copied_crc is None or copied_crc != expected_crc:
            raise IOError("El CRC32 de la copia no coincide con el origen.")
        os.replace(temp_path, destination_path)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


def resolve_backup_conflict(db_path, relation_id, relative_path, overwrite):
    """Resolve one previously detected CRC conflict after revalidating both files."""
    from events import emit_event
    relation = next((item for item in list_filesystem_backup_relations(db_path, enabled_only=True)
                     if item["id"] == int(relation_id)), None)
    if not relation or not relation.get("destination_path"):
        raise ValueError("El catálogo ya no existe, está desactivado o no tiene destino.")
    relative_path = os.path.normpath(str(relative_path or ""))
    if not relative_path or os.path.isabs(relative_path) or relative_path == os.pardir or relative_path.startswith(os.pardir + os.sep):
        raise ValueError("Ruta relativa no válida.")
    source_path = os.path.realpath(os.path.join(relation["source_path"], relative_path))
    destination_path = os.path.realpath(os.path.join(relation["destination_path"], relative_path))
    if os.path.commonpath([os.path.realpath(relation["source_path"]), source_path]) != os.path.realpath(relation["source_path"]):
        raise ValueError("La ruta de origen está fuera del catálogo.")
    if os.path.commonpath([os.path.realpath(relation["destination_path"]), destination_path]) != os.path.realpath(relation["destination_path"]):
        raise ValueError("La ruta de destino está fuera del backup.")
    if not os.path.isfile(source_path) or not os.path.isfile(destination_path):
        raise ValueError("Uno de los ficheros del conflicto ya no existe.")
    configured = list_file_type_extensions(db_path)
    source_crc = calculate_crc32(source_path)
    destination_crc = calculate_crc32(destination_path)
    if not source_crc or not destination_crc or source_crc == destination_crc:
        raise ValueError("El conflicto ha cambiado desde que se mostró; vuelve a ejecutar el backup.")
    source_validation, source_detail = _semantic_validation(source_path, db_path, configured)
    destination_validation, destination_detail = _semantic_validation(destination_path, db_path, configured)
    if source_validation != "VALIDATED" or destination_validation != "VALIDATED":
        raise ValueError("Ambos ficheros deben seguir siendo válidos para resolver este conflicto.")
    details = {"relation_id": relation["id"], "relation_name": relation["name"],
               "relative_path": relative_path, "source_path": source_path,
               "destination_path": destination_path, "source_crc": source_crc,
               "destination_crc": destination_crc, "decision": "overwrite" if overwrite else "keep_destination"}
    if not overwrite:
        emit_event(db_path, "INFO", "backup",
                   f"Conflicto de backup conservado sin cambios por decisión del usuario: {relative_path}",
                   details=details)
        return {"decision": "kept", "relative_path": relative_path}
    _keep_version(relation["destination_path"], destination_path)
    _copy_and_verify_backup_file(source_path, destination_path, source_crc)
    # The temporary copy was CRC-verified before atomic replacement; do not reread
    # the final destination, which would duplicate expensive I/O.
    verified_crc = source_crc
    with connect_db(db_path) as conn:
        conn.execute(
            """INSERT OR REPLACE INTO backup_manifest
               (filepath, backup_path, crc32, size, verified_at)
               VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)""",
            (source_path, destination_path, source_crc, os.path.getsize(source_path))
        )
    emit_event(db_path, "WARNING", "backup",
               f"Fichero de backup sobrescrito tras confirmación del usuario: {relative_path}",
               details={**details, "verified_crc": verified_crc})
    return {"decision": "overwritten", "relative_path": relative_path, "crc32": verified_crc}
