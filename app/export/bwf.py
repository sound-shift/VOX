"""Broadcast Wave (BWF) writer: 24-bit PCM with a ``bext`` time stamp and an ``iXML`` chunk.

The time stamp (samples since midnight) is what lets Pro Tools, Nuendo, Reaper or
Resolve drop the file exactly where it was recorded ("Spot to original time stamp").
soundfile cannot write ``bext``, so the RIFF file is assembled here by hand.
"""
from __future__ import annotations

import datetime as _dt
import struct
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape

import numpy as np

ORIGINATOR = "VOX"


def _fixed(text: str, size: int) -> bytes:
    """UTF-8, cut on a character boundary, NUL padded to *size* bytes."""
    raw = (text or "").encode("utf-8")
    while len(raw) > size:
        text = text[:-1]
        raw = text.encode("utf-8")
    return raw.ljust(size, b"\x00")


def _chunk(cid: bytes, payload: bytes) -> bytes:
    pad = b"\x00" if len(payload) % 2 else b""
    return cid + struct.pack("<I", len(payload)) + payload + pad


def pcm24(signal: np.ndarray) -> bytes:
    x = np.clip(np.asarray(signal, dtype=np.float64), -1.0, 1.0 - 1.0 / 8388608.0)
    ints = np.round(x * 8388608.0).astype("<i4")
    b = ints.view(np.uint8).reshape(-1, 4)[:, :3]
    return b.tobytes()


def bext_chunk(description: str, time_reference: int, when: Optional[_dt.datetime] = None,
               originator_reference: str = "", coding_history: str = "") -> bytes:
    when = when or _dt.datetime.now()
    tr = max(0, int(time_reference))
    body = (
        _fixed(description, 256)
        + _fixed(ORIGINATOR, 32)
        + _fixed(originator_reference, 32)
        + when.strftime("%Y-%m-%d").encode("ascii")
        + when.strftime("%H:%M:%S").encode("ascii")
        + struct.pack("<IIH", tr & 0xFFFFFFFF, tr >> 32, 1)
        + b"\x00" * 64  # UMID
        + b"\x00" * 190  # reserved (version 1)
        + coding_history.encode("ascii", "replace")
    )
    return _chunk(b"bext", body)


def ixml_chunk(*, sr: int, time_reference: int, fps: float, project: str = "", scene: str = "", take: str = "",
               tape: str = "", note: str = "", track_name: str = "") -> bytes:
    rate = {23.976: "24000/1001", 29.97: "30000/1001", 59.94: "60000/1001"}.get(round(fps, 3), f"{fps:g}/1")
    tr = max(0, int(time_reference))
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<BWFXML>\n'
        "<IXML_VERSION>1.61</IXML_VERSION>\n"
        f"<PROJECT>{escape(project)}</PROJECT>\n<SCENE>{escape(scene)}</SCENE>\n<TAKE>{escape(take)}</TAKE>\n"
        f"<TAPE>{escape(tape)}</TAPE>\n<NOTE>{escape(note)}</NOTE>\n"
        "<SPEED>"
        f"<MASTER_SPEED>{rate}</MASTER_SPEED><CURRENT_SPEED>{rate}</CURRENT_SPEED>"
        f"<TIMECODE_RATE>{rate}</TIMECODE_RATE><TIMECODE_FLAG>NDF</TIMECODE_FLAG>"
        f"<FILE_SAMPLE_RATE>{sr}</FILE_SAMPLE_RATE><AUDIO_BIT_DEPTH>24</AUDIO_BIT_DEPTH>"
        f"<TIMESTAMP_SAMPLE_RATE>{sr}</TIMESTAMP_SAMPLE_RATE>"
        f"<TIMESTAMP_SAMPLES_SINCE_MIDNIGHT_HI>{tr >> 32}</TIMESTAMP_SAMPLES_SINCE_MIDNIGHT_HI>"
        f"<TIMESTAMP_SAMPLES_SINCE_MIDNIGHT_LO>{tr & 0xFFFFFFFF}</TIMESTAMP_SAMPLES_SINCE_MIDNIGHT_LO>"
        "</SPEED>\n"
        "<TRACK_LIST><TRACK_COUNT>1</TRACK_COUNT><TRACK><CHANNEL_INDEX>1</CHANNEL_INDEX>"
        f"<INTERLEAVE_INDEX>1</INTERLEAVE_INDEX><NAME>{escape(track_name)}</NAME></TRACK></TRACK_LIST>\n"
        "</BWFXML>\n"
    )
    return _chunk(b"iXML", xml.encode("utf-8"))


def write_bwf(path: Path, signal: np.ndarray, sr: int, *, time_reference: int, description: str = "",
              fps: float = 25.0, project: str = "", scene: str = "", take: str = "", note: str = "",
              track_name: str = "") -> Path:
    """Write mono *signal* (float, ±1) as a 24-bit BWF stamped at *time_reference* samples since midnight."""
    path = Path(path)
    data = pcm24(np.asarray(signal, dtype=np.float32).reshape(-1))
    fmt = struct.pack("<HHIIHH", 1, 1, int(sr), int(sr) * 3, 3, 24)
    chunks = (
        _chunk(b"fmt ", fmt)
        + bext_chunk(description, time_reference, coding_history=f"A=PCM,F={int(sr)},W=24,M=mono,T=VOX\r\n")
        + ixml_chunk(sr=sr, time_reference=time_reference, fps=fps, project=project, scene=scene, take=take,
                     note=note, track_name=track_name)
        + _chunk(b"data", data)
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WAVE" + chunks)
    return path


def read_time_reference(path: Path) -> Optional[int]:
    """The ``bext`` time stamp of a WAV file (None if it has none)."""
    with open(path, "rb") as fh:
        head = fh.read(12)
        if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            return None
        while True:
            h = fh.read(8)
            if len(h) < 8:
                return None
            cid, size = h[:4], struct.unpack("<I", h[4:])[0]
            if cid == b"bext":
                body = fh.read(size)
                lo, hi = struct.unpack_from("<II", body, 338)
                return lo | (hi << 32)
            fh.seek(size + (size & 1), 1)


__all__ = ["write_bwf", "read_time_reference", "pcm24"]
