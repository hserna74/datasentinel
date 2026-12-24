"""Backward-compatible HEIF validator shim; implementation lives in file_validation."""
from file_validation import Image, is_image_corrupt


def is_heif_corrupt(filepath):
    return is_image_corrupt(filepath)
