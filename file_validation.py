"""Centralized structural validation for image, video, and audio files.

Return convention for every public validator: (is_invalid, diagnostic_or_None).
A file that cannot be checked because a required external tool is missing is
reported as invalid here; callers may map that condition to UNVALIDATED.
"""
import os
import subprocess

from PIL import Image
from settings import get_ui_language

IMAGE_RAW_EXTENSIONS = {".cr2", ".nef", ".arw", ".dng", ".orf", ".rw2"}
HEIF_EXTENSIONS = {".heic", ".heif"}
VIDEO_EXTENSIONS = {
    ".mp4", ".mov", ".mkv", ".avi", ".m4v", ".mts", ".m2ts",
    ".3gp", ".webm", ".mpg", ".mpeg",
}
AUDIO_EXTENSIONS = {
    ".aac", ".aif", ".aiff", ".alac", ".amr", ".ape", ".au",
    ".flac", ".m4a", ".mka", ".mp2", ".mp3", ".oga", ".ogg",
    ".opus", ".wav", ".wma", ".weba",
}


def is_image_corrupt(filepath):
    """Validate image structure and attempt a full pixel decode."""
    ext = os.path.splitext(filepath)[1].lower()

    if ext in IMAGE_RAW_EXTENSIONS:
        try:
            result = subprocess.run(
                ["exiftool", "-m", "-Error", "-Warning", filepath],
                capture_output=True, text=True, timeout=120, check=False,
            )
            lines = (result.stdout + "\n" + result.stderr).splitlines()
            errors, warnings = [], []
            for line in lines:
                value = line.strip()
                if not value:
                    continue
                lower = value.lower()
                if "warning" in lower or "[minor]" in lower:
                    warnings.append(value)
                elif "error" in lower or "fatal" in lower:
                    if "no error" not in lower and "0 error" not in lower:
                        errors.append(value)
            if errors:
                return True, "; ".join(errors)
            if result.returncode != 0 and not warnings:
                return True, (result.stderr or result.stdout or
                              f"ExifTool terminó con código {result.returncode}").strip()
            if warnings:
                print(f"Aviso ExifTool ignorado para {os.path.basename(filepath)}: "
                      + "; ".join(warnings))
            return False, None
        except subprocess.TimeoutExpired:
            return True, "Tiempo de espera agotado al validar el archivo RAW con ExifTool"
        except FileNotFoundError:
            return True, "No se encuentra ExifTool; no se puede validar este archivo RAW"
        except Exception as exc:
            return True, f"Error validando RAW: {exc}"

    try:
        if ext in HEIF_EXTENSIONS:
            from pillow_heif import register_heif_opener
            register_heif_opener()
        with Image.open(filepath) as image:
            image.verify()
        with Image.open(filepath) as image:
            image.load()
        return False, None
    except Exception as exc:
        if ext in HEIF_EXTENSIONS:
            prefix = (
                "Error al decodificar HEIC/HEIF con pillow-heif"
                if get_ui_language() == "es"
                else "HEIC/HEIF decoding failed with pillow-heif"
            )
            return True, f"{prefix}: {exc}"
        return True, str(exc)


def _ffprobe(filepath, entries):
    """Read container/stream metadata with ffprobe."""
    return subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", entries,
         "-of", "default=noprint_wrappers=1:nokey=1", filepath],
        capture_output=True, text=True, timeout=120, check=False,
    )


def is_video_corrupt(filepath):
    """Check that ffprobe can parse video metadata (does not decode every frame)."""
    try:
        result = _ffprobe(filepath, "format=duration:stream=codec_type")
        if result.returncode != 0 or not result.stdout.strip():
            return True, (result.stderr or "ffprobe no pudo leer la estructura del vídeo").strip()
        return False, None
    except subprocess.TimeoutExpired:
        return True, "Tiempo de espera agotado al validar el vídeo con ffprobe"
    except FileNotFoundError:
        return True, "ffprobe no está instalado; no se puede validar este vídeo"
    except Exception as exc:
        return True, f"Error validando vídeo: {exc}"


def is_audio_corrupt(filepath):
    """Validate audio metadata and decode the complete audio stream with FFmpeg."""
    try:
        probe = _ffprobe(filepath, "format=duration:stream=codec_type,codec_name")
        if probe.returncode != 0 or not probe.stdout.strip():
            return True, (probe.stderr or "ffprobe no pudo leer la estructura del audio").strip()

        # Unlike a metadata-only check, this decodes the complete stream. Output
        # is discarded; decoder errors are captured and reported to the caller.
        decoded = subprocess.run(
            ["ffmpeg", "-v", "error", "-xerror", "-i", filepath,
             "-map", "0:a:0", "-f", "null", "-"],
            capture_output=True, text=True, timeout=600, check=False,
        )
        if decoded.returncode != 0:
            return True, (decoded.stderr or "FFmpeg no pudo decodificar el audio completo").strip()
        return False, None
    except subprocess.TimeoutExpired:
        return True, "Tiempo de espera agotado al validar/decodificar el audio con FFmpeg"
    except FileNotFoundError as exc:
        tool = "ffprobe" if "ffprobe" in str(exc) else "ffmpeg"
        return True, f"{tool} no está instalado; no se puede validar este audio"
    except Exception as exc:
        return True, f"Error validando audio: {exc}"
