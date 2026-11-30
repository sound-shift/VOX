"""Measure how far a dub is from the guide (or from the picture's lip movement), phrase by phrase."""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

import numpy as np
from scipy.ndimage import uniform_filter1d

ENV_RATE = 200.0  # envelope samples per second (5 ms)


@dataclass
class SyncPhrase:
    start: float  # seconds, relative to the analysed region
    end: float
    offset_ms: float  # + = dub is late, - = dub is early
    frames: float  # |offset| in video frames
    confidence: float  # 0..1 (peak correlation)

    @property
    def grade(self) -> str:
        """'good' within 1 frame, 'close' within 3, else 'off' — what dubbing directors use."""
        if self.frames <= 1.0:
            return "good"
        if self.frames <= 3.0:
            return "close"
        return "off"


def envelope(x: np.ndarray, sr: int) -> np.ndarray:
    """Log-energy envelope at ENV_RATE with onset emphasis (syllable attacks matter most for sync)."""
    x = np.asarray(x, dtype=np.float32).reshape(-1)
    hop = max(1, int(round(sr / ENV_RATE)))
    n = len(x) // hop
    if n == 0:
        return np.zeros(0, np.float32)
    e = np.sqrt(np.mean(x[: n * hop].reshape(n, hop).astype(np.float64) ** 2, axis=1) + 1e-10)
    db = 20 * np.log10(e)
    db = np.maximum(db, db.max() - 50.0)  # 50 dB range
    db = (db - db.min()) / max(1e-6, db.max() - db.min())
    onset = np.maximum(0.0, np.diff(db, prepend=db[0]))
    return (0.6 * db + 2.0 * uniform_filter1d(onset, 3)).astype(np.float32)


def phrases_from_activity(env: np.ndarray, min_gap: float = 0.25, min_len: float = 0.2) -> List[tuple]:
    """Active regions of a 0..1 envelope, merged across short gaps. Returns [(start_s, end_s)]."""
    if len(env) == 0:
        return []
    lvl = uniform_filter1d(env, int(0.03 * ENV_RATE) or 1)
    active = lvl > 0.35 * np.percentile(lvl, 95)
    edges = np.diff(np.concatenate([[0], active.astype(int), [0]]))
    starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
    out = []
    for s, e in zip(starts, ends):
        if out and (s - out[-1][1]) / ENV_RATE < min_gap:
            out[-1] = (out[-1][0], e)
        else:
            out.append((s, e))
    return [(s / ENV_RATE, e / ENV_RATE) for s, e in out if (e - s) / ENV_RATE >= min_len]


def _best_lag(a: np.ndarray, b: np.ndarray, max_lag: int) -> tuple[int, float]:
    """Lag (in envelope samples) by which b trails a; normalised correlation peak."""
    best, best_c = 0, -1.0
    for lag in range(-max_lag, max_lag + 1):
        if lag >= 0:
            x, y = a[: len(a) - lag], b[lag:]
        else:
            x, y = a[-lag:], b[: len(b) + lag]
        m = min(len(x), len(y))
        if m < 8:
            continue
        x, y = x[:m] - x[:m].mean(), y[:m] - y[:m].mean()
        c = float(np.dot(x, y) / ((np.linalg.norm(x) + 1e-9) * (np.linalg.norm(y) + 1e-9)))
        if c > best_c:
            best, best_c = lag, c
    return best, best_c


def _best_lag_window(ref: np.ndarray, region: np.ndarray, at: int, max_lag: int) -> tuple[int, float]:
    """Slide *ref* (which sits at index *at* of *region* when in sync) by ±max_lag; Pearson peak."""
    best, best_c = 0, -1.0
    r = ref - ref.mean()
    rn = np.linalg.norm(r) + 1e-9
    for lag in range(-max_lag, max_lag + 1):
        s = at + lag
        if s < 0 or s + len(ref) > len(region):
            continue
        y = region[s : s + len(ref)]
        y = y - y.mean()
        c = float(np.dot(r, y) / (rn * (np.linalg.norm(y) + 1e-9)))
        if c > best_c:
            best, best_c = lag, c
    return best, best_c


def measure_sync(
    dub: np.ndarray,
    guide: np.ndarray,
    sr: int,
    *,
    fps: float = 25.0,
    max_offset: float = 0.5,
    reference_env: Optional[np.ndarray] = None,
) -> List[SyncPhrase]:
    """Offsets of *dub* against *guide* per phrase of the guide.

    *reference_env* replaces the guide envelope (e.g. mouth openness resampled to
    ENV_RATE) when there is no usable guide audio.
    """
    ed = envelope(dub, sr)
    eg = reference_env if reference_env is not None else envelope(guide, sr)
    n = min(len(ed), len(eg))
    ed, eg = ed[:n], eg[:n]
    margin = int(max_offset * ENV_RATE)
    out: List[SyncPhrase] = []
    for s, e in phrases_from_activity(eg):
        a0, a1 = int(s * ENV_RATE), int(e * ENV_RATE)
        # the phrase of the guide against the dub around it (the dub may sit up to max_offset away)
        ref = eg[a0:a1]
        lo, hi = max(0, a0 - margin), min(n, a1 + margin)
        lag, conf = _best_lag_window(ref, ed[lo:hi], a0 - lo, margin)
        offset_ms = lag / ENV_RATE * 1000.0
        out.append(SyncPhrase(start=s, end=e, offset_ms=offset_ms, frames=abs(offset_ms) / 1000.0 * fps, confidence=max(0.0, conf)))
    return out


__all__ = ["SyncPhrase", "measure_sync", "envelope", "phrases_from_activity", "ENV_RATE"]
