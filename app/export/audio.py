"""Audio export: loudness-normalized WAV (24-bit) / FLAC / MP3."""
from __future__ import annotations

import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

import numpy as np
import soundfile as sf

from app.dsp import loudness
from third_party.ffmpeg.finder import find_ffmpeg


class ExportError(RuntimeError):
    pass


@dataclass
class ExportResult:
    path: Path
    format: str
    report: loudness.LoudnessReport


class AudioExporter:
    def __init__(self, ffmpeg_dir: Optional[Path] = None) -> None:
        self.ffmpeg_dir = ffmpeg_dir
        self.ffmpeg_path = find_ffmpeg(ffmpeg_dir)

    def export(
        self,
        signal: Sequence[float] | np.ndarray,
        sr: int,
        target: Path,
        fmt: str,
        mp3_bitrate: int = 192,
        target_lufs: float = loudness.TARGET_LUFS,
        true_peak_limit: float = loudness.TRUE_PEAK_LIMIT,
    ) -> ExportResult:
        target = Path(target).resolve()
        fmt = fmt.lower()
        if fmt not in {"wav", "flac", "mp3"}:
            raise ExportError(f"Unsupported format: {fmt}")
        if fmt == "mp3":
            self._check_mp3(mp3_bitrate)
        normalized, report = loudness.normalize(signal, sr, target_lufs, true_peak_limit)
        if fmt == "wav":
            sf.write(target.as_posix(), normalized, sr, subtype="PCM_24", format="WAV")
        elif fmt == "flac":
            sf.write(target.as_posix(), normalized, sr, subtype="PCM_24", format="FLAC")
        else:
            self._export_mp3(normalized, sr, target, mp3_bitrate)
        return ExportResult(path=target, format=fmt, report=report)

    def _check_mp3(self, bitrate: int) -> None:
        if self.ffmpeg_path is None:
            raise ExportError("FFmpeg binary not found. Place ffmpeg(.exe) in third_party/ffmpeg or add it to PATH.")
        if int(bitrate) not in {128, 160, 192, 256, 320}:
            raise ExportError("MP3 bitrate must be one of 128/160/192/256/320 kbps")

    def _export_mp3(self, signal: np.ndarray, sr: int, target: Path, bitrate: int) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir) / "export.wav"
            sf.write(tmp.as_posix(), signal, sr, subtype="FLOAT")
            cmd = [self.ffmpeg_path.as_posix(), "-y", "-i", tmp.as_posix(), "-c:a", "libmp3lame", "-b:a", f"{int(bitrate)}k", target.as_posix()]
            try:
                subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except subprocess.CalledProcessError as exc:
                raise ExportError(exc.stderr.decode("utf-8", errors="ignore")[-800:]) from exc


__all__ = ["AudioExporter", "ExportResult", "ExportError"]
