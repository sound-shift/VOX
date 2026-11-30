"""Take audio files: float32 WAV on disk, memory-mapped on load (no RAM copy)."""
from __future__ import annotations

import struct
import uuid
from pathlib import Path
from typing import Optional

import numpy as np
import soundfile as sf


def new_take_path(audio_dir: Path, prefix: str = "take") -> Path:
    audio_dir.mkdir(parents=True, exist_ok=True)
    return audio_dir / f"{prefix}_{uuid.uuid4().hex[:12]}.wav"


def write_take(path: Path, data: np.ndarray, sr: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path.as_posix(), np.asarray(data, dtype=np.float32), sr, subtype="FLOAT", format="WAV")
    return path


def _find_data_chunk(path: Path) -> tuple[int, int, int, int, int]:
    """Return (data_offset, data_bytes, format_tag, channels, bits) for a RIFF/WAVE file."""
    with open(path, "rb") as fh:
        header = fh.read(12)
        if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
            raise ValueError(f"Not a WAV file: {path}")
        fmt_tag = channels = bits = None
        while True:
            chunk = fh.read(8)
            if len(chunk) < 8:
                raise ValueError(f"No data chunk in {path}")
            cid, size = chunk[:4], struct.unpack("<I", chunk[4:])[0]
            if cid == b"fmt ":
                fmt = fh.read(size)
                fmt_tag, channels = struct.unpack("<HH", fmt[:4])
                bits = struct.unpack("<H", fmt[14:16])[0]
                if fmt_tag == 0xFFFE and len(fmt) >= 26:  # WAVE_FORMAT_EXTENSIBLE
                    fmt_tag = struct.unpack("<H", fmt[24:26])[0]
                if size % 2:
                    fh.read(1)
            elif cid == b"data":
                offset = fh.tell()
                file_size = path.stat().st_size
                size = min(size, file_size - offset) if size != 0xFFFFFFFF else file_size - offset
                return offset, size, int(fmt_tag or 0), int(channels or 0), int(bits or 0)
            else:
                fh.seek(size + (size % 2), 1)


def open_take(path: Path) -> np.ndarray:
    """Read-only float32 view of a take file. Mono float WAV is memory-mapped."""
    try:
        offset, nbytes, fmt_tag, channels, bits = _find_data_chunk(path)
        if fmt_tag == 3 and channels == 1 and bits == 32:
            count = nbytes // 4
            if count == 0:
                return np.zeros(0, dtype=np.float32)
            return np.memmap(path, dtype="<f4", mode="r", offset=offset, shape=(count,))
    except (OSError, ValueError, struct.error):
        pass
    data, _ = sf.read(path.as_posix(), dtype="float32", always_2d=True)
    arr = data.mean(axis=1).astype(np.float32)
    arr.setflags(write=False)
    return arr


class StreamingTakeWriter:
    """Append-only float32 WAV writer used while recording (crash-safe: data hits disk as it arrives)."""

    def __init__(self, path: Path, sr: int) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file: Optional[sf.SoundFile] = sf.SoundFile(
            path.as_posix(), mode="w", samplerate=sr, channels=1, subtype="FLOAT", format="WAV"
        )
        self.frames = 0

    def write(self, block: np.ndarray) -> None:
        if self._file is None or len(block) == 0:
            return
        self._file.write(np.asarray(block, dtype=np.float32))
        self.frames += len(block)
        if self.frames % (48000 * 5) < len(block):
            self._file.flush()

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None


__all__ = ["new_take_path", "write_take", "open_take", "StreamingTakeWriter"]
