"""Persistent, photo-only perceptual hashes and indexed similarity lookup.

Eight 8-bit bands guarantee that every 64-bit pHash within Hamming distance <= 7
shares at least one band with the query. The final Hamming check removes false
positives introduced by the band index.
"""
import os

from database import connect_db

ALGORITHM = "phash64-v1"
HASH_BITS = 64
BAND_BITS = 8
BAND_COUNT = HASH_BITS // BAND_BITS
DEFAULT_MAX_DISTANCE = 7
VIDEO_EXTENSIONS = {".3g2", ".3gp", ".asf", ".avi", ".divx", ".f4v", ".flv", ".m2ts", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".mts", ".ogv", ".rm", ".rmvb", ".ts", ".vob", ".webm", ".wmv"}


def normalize_extensions(extensions):
    normalized = set()
    for value in extensions or ():
        ext = str(value or "").strip().lower()
        if ext and not ext.startswith("."):
            ext = "." + ext
        if ext:
            normalized.add(ext)
    return normalized


def is_configured_photo(path, photo_extensions, excluded_extensions=()):
    """Only extensions configured in Fotos are eligible; exclusions always win."""
    extension = os.path.splitext(os.fspath(path))[1].lower()
    return (
        extension in normalize_extensions(photo_extensions)
        and extension not in normalize_extensions(excluded_extensions)
        and extension not in VIDEO_EXTENSIONS
    )


def ensure_visual_hash_tables(db_path):
    with connect_db(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS visual_hashes (
                filepath TEXT PRIMARY KEY,
                mtime_ns INTEGER NOT NULL,
                size INTEGER NOT NULL,
                algorithm TEXT NOT NULL,
                phash TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS visual_hash_bands (
                filepath TEXT NOT NULL,
                algorithm TEXT NOT NULL,
                band_index INTEGER NOT NULL,
                band_value INTEGER NOT NULL,
                PRIMARY KEY (filepath, algorithm, band_index)
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_visual_hash_bands_lookup
            ON visual_hash_bands (algorithm, band_index, band_value)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_visual_hashes_algorithm
            ON visual_hashes (algorithm, filepath)
        """)


def _bands(phash):
    value = int(str(phash), 16)
    return tuple((value >> (index * BAND_BITS)) & 0xff for index in range(BAND_COUNT))


def hamming_distance(left, right):
    value = int(str(left), 16) ^ int(str(right), 16)
    return bin(value).count("1")


def _has_complete_band_index(conn, absolute_path, phash):
    """A cached fingerprint is usable only when all eight search-index bands match it."""
    try:
        expected = [(index, band) for index, band in enumerate(_bands(phash))]
    except (TypeError, ValueError):
        return False
    rows = conn.execute(
        """SELECT band_index, band_value FROM visual_hash_bands
           WHERE filepath = ? AND algorithm = ? ORDER BY band_index""",
        (absolute_path, ALGORITHM),
    ).fetchall()
    return [(row[0], row[1]) for row in rows] == expected


def _replace_band_index(conn, absolute_path, phash):
    """Rebuild the searchable band index from an existing valid perceptual hash."""
    bands = _bands(phash)
    conn.execute(
        "DELETE FROM visual_hash_bands WHERE filepath = ? AND algorithm = ?",
        (absolute_path, ALGORITHM),
    )
    conn.executemany(
        """INSERT INTO visual_hash_bands
           (filepath, algorithm, band_index, band_value) VALUES (?, ?, ?, ?)""",
        [(absolute_path, ALGORITHM, index, band)
         for index, band in enumerate(bands)],
    )


def get_cached_phash(db_path, path, photo_extensions, excluded_extensions=()):
    """Return a current fingerprint only if its full similarity index is present."""
    if not is_configured_photo(path, photo_extensions, excluded_extensions):
        return None
    try:
        stat = os.stat(path)
    except OSError:
        return None
    ensure_visual_hash_tables(db_path)
    absolute_path = os.path.abspath(path)
    with connect_db(db_path) as conn:
        row = conn.execute(
            "SELECT mtime_ns, size, algorithm, phash FROM visual_hashes WHERE filepath = ?",
            (absolute_path,),
        ).fetchone()
        if (row and row[0] == stat.st_mtime_ns and row[1] == stat.st_size
                and row[2] == ALGORITHM and _has_complete_band_index(conn, absolute_path, row[3])):
            return row[3]
    return None

def calculate_phash(path, photo_extensions, excluded_extensions=()):
    """Calculate a 64-bit pHash only for configured, non-excluded photo extensions."""
    if not is_configured_photo(path, photo_extensions, excluded_extensions):
        return None
    try:
        extension = os.path.splitext(path)[1].lower()
        if extension in (".heic", ".heif"):
            import heif_support  # noqa: F401
        import imagehash
        from PIL import Image
        with Image.open(path) as image:
            return format(int(str(imagehash.phash(image)), 16), "016x")
    except Exception:
        # Unsupported/corrupt image files are omitted from similarity results.
        return None


def get_or_create_phash(db_path, path, photo_extensions, excluded_extensions=()):
    """Reuse an unchanged fingerprint; recompute when size, mtime, or algorithm changes."""
    if not is_configured_photo(path, photo_extensions, excluded_extensions):
        return None
    try:
        stat = os.stat(path)
    except OSError:
        return None
    ensure_visual_hash_tables(db_path)
    absolute_path = os.path.abspath(path)
    with connect_db(db_path) as conn:
        row = conn.execute(
            "SELECT mtime_ns, size, algorithm, phash FROM visual_hashes WHERE filepath = ?",
            (absolute_path,),
        ).fetchone()
        if row and row[0] == stat.st_mtime_ns and row[1] == stat.st_size and row[2] == ALGORITHM:
            try:
                if _has_complete_band_index(conn, absolute_path, row[3]):
                    return row[3]
                # The hash exists, but its search map is absent or incomplete.
                # Repair the index without decoding the original image again.
                _replace_band_index(conn, absolute_path, row[3])
                return row[3]
            except (TypeError, ValueError):
                # Malformed cached hash: fall through and recalculate it.
                pass
    phash = calculate_phash(path, photo_extensions, excluded_extensions)
    if phash is None:
        return None
    with connect_db(db_path) as conn:
        conn.execute(
            """INSERT INTO visual_hashes (filepath, mtime_ns, size, algorithm, phash, updated_at)
               VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(filepath) DO UPDATE SET
                 mtime_ns=excluded.mtime_ns, size=excluded.size,
                 algorithm=excluded.algorithm, phash=excluded.phash,
                 updated_at=CURRENT_TIMESTAMP""",
            (absolute_path, stat.st_mtime_ns, stat.st_size, ALGORITHM, phash),
        )
        _replace_band_index(conn, absolute_path, phash)
    return phash


def find_similar_photos(db_path, query_path, photo_extensions, excluded_extensions=(),
                        max_distance=DEFAULT_MAX_DISTANCE):
    """Return indexed candidates with exact Hamming distance at or below threshold."""
    # Eight 8-bit bands guarantee recall only for Hamming distances up to 7.
    if max_distance < 0 or max_distance > DEFAULT_MAX_DISTANCE:
        raise ValueError("max_distance must be between 0 and 7")
    query_hash = get_or_create_phash(
        db_path, query_path, photo_extensions, excluded_extensions
    )
    if query_hash is None:
        return []
    query_path = os.path.abspath(query_path)
    bands = _bands(query_hash)
    ensure_visual_hash_tables(db_path)
    with connect_db(db_path) as conn:
        candidates = conn.execute(
            """SELECT DISTINCT b.filepath
               FROM visual_hash_bands b
               JOIN visual_hashes h ON h.filepath = b.filepath AND h.algorithm = b.algorithm
               WHERE b.algorithm = ? AND (""" +
               " OR ".join("(b.band_index = ? AND b.band_value = ?)" for _ in bands) + ")",
            (ALGORITHM, *[item for index, band in enumerate(bands) for item in (index, band)]),
        ).fetchall()
        results = []
        for (path,) in candidates:
            if path == query_path:
                continue
            if not is_configured_photo(path, photo_extensions, excluded_extensions):
                continue
            try:
                stat = os.stat(path)
            except OSError:
                continue
            row = conn.execute(
                "SELECT mtime_ns, size, algorithm, phash FROM visual_hashes WHERE filepath = ?",
                (path,),
            ).fetchone()
            if not row or row[0] != stat.st_mtime_ns or row[1] != stat.st_size or row[2] != ALGORITHM:
                continue
            distance = hamming_distance(query_hash, row[3])
            if distance <= max_distance:
                results.append({"filepath": path, "distance": distance,
                                "similarity": round((1 - distance / HASH_BITS) * 100, 2)})
    return sorted(results, key=lambda item: (item["distance"], item["filepath"]))
