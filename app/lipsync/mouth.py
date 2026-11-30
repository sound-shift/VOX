"""Lip movement from the picture (Google MediaPipe Face Landmarker, runs locally on the CPU).

For every video frame: how open the speaking mouth is (inner-lip gap relative
to face size, 0..1) and whether a face was seen at all. From that track VOX
draws "lip flaps" over the timeline, marks lip closures (p / b / m — the hard
sync points of dubbing) and checks a dub against the picture.

Video frames come from ffmpeg (scaled to 480 px wide); MediaPipe's own image
utilities are not needed, so its optional OpenCV / matplotlib dependencies are
stubbed out if they are missing.
"""
from __future__ import annotations

import re
import subprocess
import sys
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

import numpy as np
from scipy.ndimage import uniform_filter1d

from third_party.ffmpeg.finder import find_ffmpeg

MODEL_PATH = Path(__file__).resolve().parent / "models" / "face_landmarker.task"
ANALYSIS_WIDTH = 480
# FaceMesh landmark indices
UPPER_LIP_INNER, LOWER_LIP_INNER = 13, 14
MOUTH_LEFT, MOUTH_RIGHT = 78, 308
FOREHEAD, CHIN = 10, 152


class LipsyncError(RuntimeError):
    pass


@dataclass
class MouthTrack:
    fps: float
    openness: np.ndarray  # float32 per frame, 0 = closed, ~1 = wide open
    face: np.ndarray  # bool per frame: a face was found

    @property
    def duration(self) -> float:
        return len(self.openness) / self.fps if self.fps else 0.0

    def value_at(self, t: float) -> float:
        i = int(round(t * self.fps))
        return float(self.openness[i]) if 0 <= i < len(self.openness) else 0.0

    def speaking(self) -> np.ndarray:
        """Per frame: the mouth is moving like speech (variation over ~0.3 s)."""
        x = self.openness.astype(np.float64)
        w = max(3, int(round(0.3 * self.fps)))
        mean = uniform_filter1d(x, w, mode="nearest")
        var = uniform_filter1d(x * x, w, mode="nearest") - mean * mean
        return (np.sqrt(np.maximum(var, 0.0)) > 0.08) & self.face

    def closures(self) -> List[float]:
        """Times (s) where the lips meet inside speech: local minima near zero after an opening."""
        x = self.openness
        speak = uniform_filter1d(self.speaking().astype(np.float32), max(3, int(0.2 * self.fps)), mode="nearest") > 0.3
        out = []
        last_open = False
        for i in range(1, len(x) - 1):
            if x[i] > 0.25:
                last_open = True
            if last_open and speak[i] and x[i] <= x[i - 1] and x[i] <= x[i + 1] and x[i] < 0.08:
                out.append(i / self.fps)
                last_open = False
        return out

    def envelope(self, rate: float, n: Optional[int] = None, start: float = 0.0) -> np.ndarray:
        """Openness resampled to *rate* Hz from *start* seconds (for sync measurement)."""
        n = n if n is not None else int((self.duration - start) * rate)
        t = start + np.arange(n) / rate
        idx = np.clip(t * self.fps, 0, len(self.openness) - 1)
        return np.interp(idx, np.arange(len(self.openness)), self.openness).astype(np.float32)

    def save(self, path: Path) -> None:
        np.savez_compressed(Path(path), fps=self.fps, openness=self.openness, face=self.face)

    @classmethod
    def load(cls, path: Path) -> "MouthTrack":
        with np.load(Path(path)) as z:
            return cls(fps=float(z["fps"]), openness=z["openness"].astype(np.float32), face=z["face"].astype(bool))


# ---------------------------------------------------------------------------- analysis
def available() -> bool:
    if not MODEL_PATH.exists():
        return False
    try:
        _import_mediapipe()
    except Exception:
        return False
    return True


def _import_mediapipe():
    for name in ("cv2", "matplotlib", "matplotlib.pyplot"):
        try:
            __import__(name)
        except ImportError:
            sys.modules.setdefault(name, types.ModuleType(name))
    import mediapipe as mp
    from mediapipe.tasks.python import BaseOptions, vision

    return mp, BaseOptions, vision


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def probe_video(path: Path) -> tuple[int, int, float, float]:
    """(width, height, fps, duration_s) via ffmpeg."""
    ffmpeg = find_ffmpeg()
    if ffmpeg is None:
        raise LipsyncError("ffmpeg not found")
    proc = subprocess.run([str(ffmpeg), "-hide_banner", "-i", str(path)], capture_output=True, text=True,
                          errors="replace", creationflags=_no_window())
    err = proc.stderr or ""
    m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", err)
    if not m:
        raise LipsyncError("no video stream found")
    w, h = int(m.group(1)), int(m.group(2))
    fps_m = re.search(r"(\d+(?:\.\d+)?)\s*fps", err) or re.search(r"(\d+(?:\.\d+)?)\s*tbr", err)
    fps = float(fps_m.group(1)) if fps_m else 25.0
    d = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
    dur = int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3)) if d else 0.0
    return w, h, fps, dur


def _openness(landmarks) -> float:
    up, lo = landmarks[UPPER_LIP_INNER], landmarks[LOWER_LIP_INNER]
    top, chin = landmarks[FOREHEAD], landmarks[CHIN]
    face_h = float(np.hypot(top.x - chin.x, top.y - chin.y)) + 1e-6
    gap = float(np.hypot(up.x - lo.x, up.y - lo.y))
    return gap / face_h


def analyze_video(
    path: Path,
    *,
    progress: Optional[Callable[[float], None]] = None,
    cancelled: Optional[Callable[[], bool]] = None,
    max_faces: int = 3,
) -> MouthTrack:
    """Mouth openness for every frame of *path*. With several faces, the most open mouth counts
    (the speaking character; listeners usually keep their mouths closed)."""
    if not MODEL_PATH.exists():
        raise LipsyncError(f"face model missing: {MODEL_PATH}")
    mp, BaseOptions, vision = _import_mediapipe()
    w, h, fps, duration = probe_video(path)
    aw = ANALYSIS_WIDTH if w > ANALYSIS_WIDTH else w - (w % 2)
    ah = int(round(h * aw / w / 2)) * 2
    ffmpeg = find_ffmpeg()
    cmd = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-i", str(path), "-an",
           "-vf", f"scale={aw}:{ah}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_no_window())
    options = vision.FaceLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=str(MODEL_PATH)),
        running_mode=vision.RunningMode.VIDEO,
        num_faces=max_faces,
        min_face_detection_confidence=0.4,
        min_tracking_confidence=0.4,
    )
    frame_bytes = aw * ah * 3
    raw: List[float] = []
    face: List[bool] = []
    expected = max(1, int(duration * fps))
    try:
        with vision.FaceLandmarker.create_from_options(options) as landmarker:
            assert proc.stdout is not None
            i = 0
            while True:
                if cancelled is not None and cancelled():
                    raise InterruptedError("lip analysis cancelled")
                buf = proc.stdout.read(frame_bytes)
                if len(buf) < frame_bytes:
                    break
                img = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.frombuffer(buf, np.uint8).reshape(ah, aw, 3))
                res = landmarker.detect_for_video(img, int(round(i * 1000.0 / fps)))
                if res.face_landmarks:
                    raw.append(max(_openness(lm) for lm in res.face_landmarks))
                    face.append(True)
                else:
                    raw.append(0.0)
                    face.append(False)
                i += 1
                if progress is not None and i % 25 == 0:
                    progress(min(0.99, i / expected))
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    x = np.asarray(raw, dtype=np.float32)
    seen = np.asarray(face, dtype=bool)
    if seen.any():
        # inner-lip gap ~0.01 of face height when closed, ~0.12-0.2 wide open
        closed = np.percentile(x[seen], 10)
        wide = max(np.percentile(x[seen], 98), closed + 0.03)
        x = np.clip((x - closed) / (wide - closed), 0.0, 1.0)
        x[~seen] = 0.0
    if progress is not None:
        progress(1.0)
    return MouthTrack(fps=fps, openness=x.astype(np.float32), face=seen)


def cached_analysis(video: Path, cache_dir: Path, **kw) -> MouthTrack:
    """Analyse once per video file (cached next to the project's proxies)."""
    st = Path(video).stat()
    key = f"{Path(video).stem}_lips_{st.st_size}_{int(st.st_mtime)}.npz"
    cache = Path(cache_dir) / key
    if cache.exists():
        return MouthTrack.load(cache)
    track = analyze_video(Path(video), **kw)
    cache.parent.mkdir(parents=True, exist_ok=True)
    track.save(cache)
    return track


def cached_path(video: Path, cache_dir: Path) -> Optional[Path]:
    try:
        st = Path(video).stat()
    except OSError:
        return None
    p = Path(cache_dir) / f"{Path(video).stem}_lips_{st.st_size}_{int(st.st_mtime)}.npz"
    return p if p.exists() else None


__all__ = ["MouthTrack", "analyze_video", "cached_analysis", "cached_path", "available", "probe_video", "LipsyncError", "MODEL_PATH"]
