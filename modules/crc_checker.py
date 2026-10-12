"""Utilidades aisladas para calcular y almacenar CRC32 de archivos de la fototeca."""
from backup import calculate_crc32

def get_or_calculate_crc32(filepath, cached_crc, saved_mtime, saved_size, connection):
    """Reutiliza el CRC en caché o lo calcula y guarda si la metadata sigue coincidiendo."""
    crc = cached_crc or calculate_crc32(filepath)
    if crc and not cached_crc:
        connection.execute(
            "UPDATE photos SET crc32 = ? WHERE filepath = ? AND mtime = ? AND size = ?",
            (crc, filepath, saved_mtime, saved_size),
        )
    return crc
