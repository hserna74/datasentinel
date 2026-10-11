import os
import sqlite3
import shutil
import zlib

def calculate_crc32(filepath, chunk_size=65536):
    """Calcula el CRC32 de un archivo de manera eficiente por bloques."""
    prev = 0
    try:
        with open(filepath, "rb") as f:
            for chunk in iter(lambda: f.read(chunk_size), b""):
                prev = zlib.crc32(chunk, prev)
        return "%08X" % (prev & 0xFFFFFFFF)
    except Exception:
        return None

def run_photo_backup(db_path, media_dir, get_config_func, init_db_func):
    """Realiza la copia de seguridad de las fotos sanas al volumen de destino.
    Solo copia si el archivo no existe en el destino o si su CRC32 difiere (modificación de contenido/metadatos).
    """
    enabled = get_config_func('backup_enabled')
    if enabled != 'true':
        return

    dest_dir = get_config_func('backup_destination_dir') or '/media/backup'
    if not os.path.exists(dest_dir):
        print(f"Backup omitido: La ruta de destino '{dest_dir}' no existe en el contenedor.")
        return

    init_db_func()
    conn = sqlite3.connect(db_path)
    c = conn.cursor()
    # Seleccionar únicamente archivos marcados estrictamente como 'OK' tras la comprobación
    c.execute("SELECT filepath FROM photos WHERE status = 'OK'")
    healthy_photos = [row[0] for row in c.fetchall()]
    conn.close()

    media_root = os.path.realpath(media_dir)
    copied_count = 0
    skipped_count = 0
    error_count = 0

    print("Iniciando proceso de copia de seguridad (validación por CRC y existencia)...")

    for src_path in healthy_photos:
        if not os.path.isfile(src_path):
            continue
        
        try:
            rel_path = os.path.relpath(src_path, media_root)
            dest_path = os.path.join(dest_dir, rel_path)
            
            dest_folder = os.path.dirname(dest_path)
            os.makedirs(dest_folder, exist_ok=True)

            should_copy = False
            src_crc = None
            
            if not os.path.exists(dest_path):
                should_copy = True
            else:
                src_crc = calculate_crc32(src_path)
                dest_crc = calculate_crc32(dest_path)
                
                # Si los CRC son diferentes, significa que el archivo ha sufrido modificaciones o metadatos nuevos
                if not src_crc or not dest_crc or src_crc != dest_crc:
                    should_copy = True

            if not should_copy:
                skipped_count += 1
                continue

            # Copiar el archivo manteniendo metadatos
            shutil.copy2(src_path, dest_path)
            
            # Validación post-copia mediante CRC
            dest_crc_after = calculate_crc32(dest_path)
            if not src_crc:
                src_crc = calculate_crc32(src_path)
            
            if src_crc and dest_crc_after and src_crc == dest_crc_after:
                copied_count += 1
            else:
                error_count += 1
                print(f"Error de integridad en backup para: {src_path}")
                
        except Exception as e:
            error_count += 1
            print(f"Excepción al respaldar {src_path}: {e}")

    print(f"Backup finalizado. Copiados (nuevos o modificados): {copied_count}, Omitidos (idénticos): {skipped_count}, Errores: {error_count}")



