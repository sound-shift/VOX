"""Video session for ADR — preview + synced audio bed."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.audio.media_io import extract_audio_from_video


@dataclass
class VideoSession:
    video_path: Optional[Path] = None
    extracted_audio_path: Optional[Path] = None
    duration_sec: float = 0.0

    def load(self, video_path: Path, audio_dir: Path, sample_rate: int = 48000):
        """Extract the picture's audio into *audio_dir* (unique file: older takes may still be mapped)."""
        from app.audio.audiofile import new_take_path

        self.video_path = video_path.resolve()
        self.extracted_audio_path = new_take_path(audio_dir, prefix="picture_lock")
        data, sr = extract_audio_from_video(self.video_path, self.extracted_audio_path, sample_rate)
        self.duration_sec = len(data) / sr if len(data) else 0.0
        return data, sr

    def clear(self) -> None:
        self.video_path = None
        self.extracted_audio_path = None
        self.duration_sec = 0.0


__all__ = ["VideoSession"]
