"""Video proxies — small, seek-friendly copies of the picture for smooth ADR scrubbing.

Camera / delivery files (4K, long-GOP H.264/H.265, ProRes) seek slowly and eat
CPU that the audio thread needs. The proxy is a scaled H.264 with a keyframe
every 12 frames and no audio, cached next to the project and reused as long
as the source file is unchanged.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

from third_party.ffmpeg.finder import find_ffmpeg

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


class ProxyError(RuntimeError):
    pass


def proxy_path_for(video: Path, cache_dir: Path, height: int) -> Path:
    st = video.stat()
    key = f"{video.resolve()}|{st.st_size}|{int(st.st_mtime)}|{height}".lower()
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
    return Path(cache_dir) / f"{video.stem}_proxy{height}_{digest}.mp4"


def existing_proxy(video: Path, cache_dir: Path, height: int) -> Optional[Path]:
    try:
        path = proxy_path_for(video, cache_dir, height)
    except OSError:
        return None
    return path if path.exists() and path.stat().st_size > 0 else None


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def probe_duration(video: Path) -> Optional[float]:
    ffmpeg = find_ffmpeg()
    if ffmpeg is None:
        return None
    proc = subprocess.run(
        [str(ffmpeg), "-hide_banner", "-i", str(video)],
        capture_output=True, text=True, errors="replace", creationflags=_no_window(),
    )
    m = _DURATION_RE.search(proc.stderr or "")
    if not m:
        return None
    h, mi, se = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(se)


def make_proxy(
    video: Path,
    cache_dir: Path,
    height: int = 540,
    *,
    progress: Optional[Callable[[float], None]] = None,
    cancelled: Optional[Callable[[], bool]] = None,
) -> Path:
    """Create (or reuse) the proxy for *video*; returns its path."""
    video = Path(video)
    cache_dir = Path(cache_dir)
    out = proxy_path_for(video, cache_dir, height)
    if out.exists() and out.stat().st_size > 0:
        return out
    ffmpeg = find_ffmpeg()
    if ffmpeg is None:
        raise ProxyError("ffmpeg not found")
    cache_dir.mkdir(parents=True, exist_ok=True)
    duration = probe_duration(video) or 0.0
    tmp = out.with_suffix(".part.mp4")
    cmd = [
        str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(video),
        "-map", "0:v:0", "-an",
        "-vf", f"scale=-2:{int(height)}:flags=bilinear",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-tune", "fastdecode",
        "-g", "12", "-keyint_min", "12", "-sc_threshold", "0",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-progress", "pipe:1", "-nostats",
        str(tmp),
    ]
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
        creationflags=_no_window(),
    )
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            if cancelled is not None and cancelled():
                proc.kill()
                raise InterruptedError("Proxy cancelled")
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    us = int(line.split("=", 1)[1])
                except ValueError:
                    continue
                if duration > 0 and progress is not None:
                    progress(min(1.0, us / 1e6 / duration))
        proc.wait()
        if proc.returncode != 0:
            err = proc.stderr.read() if proc.stderr else ""
            raise ProxyError(f"ffmpeg failed: {err.strip()[-400:]}")
        tmp.replace(out)
    finally:
        if proc.poll() is None:
            proc.kill()
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return out


__all__ = ["make_proxy", "existing_proxy", "proxy_path_for", "probe_duration", "ProxyError"]
