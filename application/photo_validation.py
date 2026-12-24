"""Backward-compatible imports; validators live in file_validation.py."""
from file_validation import is_image_corrupt, is_video_corrupt, is_audio_corrupt

__all__ = ["is_image_corrupt", "is_video_corrupt", "is_audio_corrupt"]
