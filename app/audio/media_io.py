"""Load audio from WAV, FLAC, MP3 and other formats (numpy float32 mono)."""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import numpy as np

from app.audio.engine import TARGET_SR
from third_party.ffmpeg.finder import find_ffmpeg

AUDIO_IMPORT_FILTER = "Audio (*.wav *.flac *.mp3 *.ogg *.m4a *.aac *.wma);;All files (*.*)"


def _to_mono_sr(data: np.ndarray, sr: int, target_sr: int) -> tuple[np.ndarray, int]:
    from app.legacy.unify.core import to_sr_mono

    if data.ndim == 2:
        data = data.mean(axis=1)
    mono = data.astype(np.float32, copy=False)
    mono, sr = to_sr_mono(mono, int(sr), target_sr)
    return np.ascontiguousarray(mono, dtype=np.float32), sr


def read_audio_mono(path: Path, target_sr: int = TARGET_SR) -> tuple[np.ndarray, int]:
    """Decode any supported audio file to mono float32 at *target_sr*."""
    path = Path(path).resolve()
    try:
        import soundfile as sf

        data, sr = sf.read(path.as_posix(), dtype="float32", always_2d=False)
        return _to_mono_sr(data, sr, target_sr)
    except Exception:
        return _read_with_ffmpeg(path, target_sr)


def _read_with_ffmpeg(path: Path, target_sr: int) -> tuple[np.ndarray, int]:
    import soundfile as sf

    ffmpeg = find_ffmpeg()
    if ffmpeg is None:
        raise RuntimeError(
            f"Cannot decode {path.suffix}: install FFmpeg or use WAV/FLAC. "
            "Place ffmpeg in third_party/ffmpeg/ or PATH."
        )
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    cmd = [ffmpeg.as_posix(), "-y", "-i", path.as_posix(), "-ac", "1", "-ar", str(target_sr), "-c:a", "pcm_f32le", tmp_path.as_posix()]
    try:
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        data, sr = sf.read(tmp_path.as_posix(), dtype="float32", always_2d=False)
        return _to_mono_sr(data, sr, target_sr)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(exc.stderr.decode("utf-8", errors="ignore")[-500:]) from exc
    finally:
        tmp_path.unlink(missing_ok=True)


def extract_audio_from_video(video_path: Path, target: Path, target_sr: int = TARGET_SR) -> tuple[np.ndarray, int]:
    """Extract the mono audio track of a video into *target* (float WAV, memory-mapped on return)."""
    from app.audio.audiofile import open_take

    ffmpeg = find_ffmpeg()
    if ffmpeg is None:
        raise RuntimeError("FFmpeg required for video import.")
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg.as_posix(), "-y", "-i", Path(video_path).resolve().as_posix(),
        "-vn", "-ac", "1", "-ar", str(target_sr), "-c:a", "pcm_f32le", target.as_posix(),
    ]
    try:
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(exc.stderr.decode("utf-8", errors="ignore")[-500:]) from exc
    return open_take(target), target_sr


__all__ = ["read_audio_mono", "extract_audio_from_video", "AUDIO_IMPORT_FILTER"]
