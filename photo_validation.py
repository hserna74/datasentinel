"""Image and video integrity validation helpers."""
import os
import subprocess
from PIL import Image

def is_image_corrupt(filepath):
    """Comprueba la integridad de una imagen sin tratar avisos menores como corrupción."""
    ext = os.path.splitext(filepath)[1].lower()

    # Formatos RAW: ExifTool puede emitir avisos menores (por ejemplo, arrays
    # grandes o MakerNotes). Esos avisos no implican que la foto esté corrupta.
    if ext in ('.cr2', '.nef', '.arw', '.dng', '.orf', '.rw2'):
        try:
            res = subprocess.run(
                ['exiftool', '-m', '-Error', '-Warning', filepath],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            lines = (res.stdout + "\n" + res.stderr).splitlines()
            meaningful_errors = []
            meaningful_warnings = []

            for line in lines:
                stripped = line.strip()
                if not stripped:
                    continue
                lower = stripped.lower()
                # ExifTool suele etiquetar estos mensajes como Warning y/o Minor.
                if 'warning' in lower or '[minor]' in lower:
                    meaningful_warnings.append(stripped)
                    continue
                if 'error' in lower or 'fatal' in lower:
                    # Evita interpretar textos como "No errors" como un fallo.
                    if 'no error' not in lower and '0 error' not in lower:
                        meaningful_errors.append(stripped)

            if meaningful_errors:
                return True, '; '.join(meaningful_errors)

            # Un código distinto de cero sin errores/avisos identificables suele
            # indicar que ExifTool no pudo procesar el archivo o no está disponible.
            if res.returncode != 0 and not meaningful_warnings:
                detail = (res.stderr or res.stdout).strip()
                if not detail:
                    detail = f"ExifTool terminó con código {res.returncode}"
                return True, detail

            # Los avisos menores se conservan como diagnóstico en consola, pero
            # no marcan la fotografía como corrupta.
            if meaningful_warnings:
                print(f"Aviso ExifTool ignorado para {os.path.basename(filepath)}: "
                      + '; '.join(meaningful_warnings))
            return False, None
        except subprocess.TimeoutExpired:
            return True, "Tiempo de espera agotado al validar el archivo RAW con ExifTool"
        except FileNotFoundError:
            return True, "No se encuentra ExifTool; instálalo para validar archivos RAW"
        except Exception as e:
            return True, f"Error validando RAW: {str(e)}"

    # HEIC/HEIF: usar pillow-heif, que registra su decodificador en Pillow.
    elif ext in ('.heic', '.heif'):
        from heif_support import is_heif_corrupt
        return is_heif_corrupt(filepath)

    # JPEG, PNG, WEBP, TIFF y BMP.
    try:
        with Image.open(filepath) as img:
            img.verify()
        with Image.open(filepath) as img:
            img.load()
        return False, None
    except Exception as e:
        return True, str(e)

def is_video_corrupt(filepath):
    """Valida estructura y metadatos de vídeo con ffprobe, sin decodificar todos los fotogramas."""
    try:
        result = subprocess.run(
            ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'default=noprint_wrappers=1:nokey=1', filepath],
            capture_output=True, text=True, timeout=120, check=False
        )
        if result.returncode != 0 or not result.stdout.strip():
            detail = (result.stderr or "ffprobe no pudo leer la estructura del vídeo").strip()
            return True, detail
        return False, None
    except subprocess.TimeoutExpired:
        return True, "Tiempo de espera agotado al validar el vídeo con ffprobe"
    except FileNotFoundError:
        return True, "ffprobe no está instalado; no se puede validar este vídeo"
    except Exception as e:
        return True, f"Error validando vídeo: {str(e)}"
