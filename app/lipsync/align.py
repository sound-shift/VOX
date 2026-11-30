"""Auto-align a dubbed take to the guide (original dialogue) — VocALign-style.

1. Both signals become short-time spectral features (log-mel cepstra, 10 ms hop,
   mean-normalised so mic / room differences matter less).
2. Dynamic time warping with slope-limited steps (1,1), (1,2), (2,1): the local
   tempo may change between 0.5x and 2x, never jump. Each DP row depends only
   on the two previous rows, so it vectorises over the dub axis.
3. The path becomes a smooth, monotonic time map guide-time -> dub-time.
   *strength* blends it with the identity (1.0 = follow the guide exactly).
4. WSOLA renders the dub along that map: pitch and formants stay untouched,
   only timing changes.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np
from scipy.fft import dct
from scipy.ndimage import median_filter, uniform_filter1d

HOP_SEC = 0.010
WIN_SEC = 0.032
N_MELS = 40
N_CEPS = 20


@dataclass
class AlignReport:
    mean_shift_ms: float  # average |dub time - guide time| before alignment
    max_shift_ms: float
    min_rate: float  # local tempo applied (dub seconds per guide second)
    max_rate: float
    cost: float  # mean DTW frame distance (lower = more similar)


# ---------------------------------------------------------------------------- features
def _mel_filterbank(sr: int, n_fft: int, n_mels: int = N_MELS, fmin: float = 60.0, fmax: Optional[float] = None) -> np.ndarray:
    fmax = fmax or min(8000.0, sr / 2)
    mel = lambda f: 2595.0 * np.log10(1.0 + f / 700.0)  # noqa: E731
    inv = lambda m: 700.0 * (10 ** (m / 2595.0) - 1.0)  # noqa: E731
    pts = inv(np.linspace(mel(fmin), mel(fmax), n_mels + 2))
    bins = np.fft.rfftfreq(n_fft, 1.0 / sr)
    fb = np.zeros((n_mels, len(bins)), dtype=np.float32)
    for i in range(n_mels):
        lo, mid, hi = pts[i], pts[i + 1], pts[i + 2]
        up = (bins - lo) / max(mid - lo, 1e-9)
        down = (hi - bins) / max(hi - mid, 1e-9)
        fb[i] = np.maximum(0.0, np.minimum(up, down))
    return fb


def features(x: np.ndarray, sr: int) -> np.ndarray:
    """(frames, N_CEPS) normalised cepstral features + log energy, 10 ms hop."""
    x = np.asarray(x, dtype=np.float32).reshape(-1)
    hop = int(round(HOP_SEC * sr))
    win = int(round(WIN_SEC * sr))
    n_fft = 1 << (win - 1).bit_length()
    if len(x) < win:
        x = np.pad(x, (0, win - len(x)))
    n = 1 + (len(x) - win) // hop
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    frames = x[idx] * np.hanning(win).astype(np.float32)[None, :]
    spec = np.abs(np.fft.rfft(frames, n=n_fft, axis=1)) ** 2
    mel = spec @ _mel_filterbank(sr, n_fft).T
    logmel = np.log(mel + 1e-8)
    ceps = dct(logmel, type=2, axis=1, norm="ortho")[:, 1 : N_CEPS + 1]
    energy = logmel.mean(axis=1, keepdims=True)
    feat = np.concatenate([ceps, 0.5 * energy], axis=1)
    feat -= feat.mean(axis=0, keepdims=True)
    feat /= feat.std(axis=0, keepdims=True) + 1e-6
    return feat.astype(np.float32)


# ---------------------------------------------------------------------------- DTW
def dtw_path(a: np.ndarray, b: np.ndarray, band: Optional[int] = None, metric: str = "cosine"):
    """Slope-constrained DTW between feature sequences a (guide) and b (dub).

    Returns (path, mean cost): path is an (k, 2) int array of (i_guide, j_dub), start to end.
    *metric* "cosine" for spectral features, "abs" for 1-D activity envelopes.
    """
    na, nb = len(a), len(b)
    if metric == "abs":
        a2 = a.reshape(na, -1).astype(np.float32)
        b2 = b.reshape(nb, -1).astype(np.float32)
        cost = np.zeros((na, nb), dtype=np.float32)
        for k in range(a2.shape[1]):  # one 2-D slab per feature (no 3-D temporary)
            cost += np.abs(a2[:, k : k + 1] - b2[None, :, k])
    else:
        an = a / (np.linalg.norm(a, axis=1, keepdims=True) + 1e-9)
        bn = b / (np.linalg.norm(b, axis=1, keepdims=True) + 1e-9)
        cost = (1.0 - an @ bn.T).astype(np.float32)  # cosine distance
    if band is not None:
        ii = np.arange(na)[:, None] * (nb / max(na, 1))
        cost[np.abs(ii - np.arange(nb)[None, :]) > band] = np.inf
    INF = np.float32(np.inf)
    D = np.full((na, nb), INF, dtype=np.float32)
    step = np.zeros((na, nb), dtype=np.int8)  # 0: (1,1)  1: (1,2)  2: (2,1)
    D[0, 0] = cost[0, 0]
    for i in range(1, na):
        c = cost[i]
        cand = np.full((3, nb), INF, dtype=np.float32)
        cand[0, 1:] = D[i - 1, :-1]  # diagonal
        if nb > 2:
            cand[1, 2:] = D[i - 1, :-2] + cost[i, 1:-1]  # two dub frames for one guide frame (dub faster)
        if i >= 2:
            cand[2, 1:] = D[i - 2, :-1] + cost[i - 1, 1:]  # one dub frame for two guide frames (dub slower)
        k = np.argmin(cand, axis=0)
        D[i] = c + cand[k, np.arange(nb)]
        step[i] = k
    if not np.isfinite(D[-1, -1]):
        raise ValueError("lines are too different in length to align (more than 2x)")
    path = []
    i, j = na - 1, nb - 1
    while i > 0 or j > 0:
        path.append((i, j))
        k = step[i, j]
        if k == 0:
            i, j = i - 1, j - 1
        elif k == 1:
            path.append((i, j - 1))
            i, j = i - 1, j - 2
        else:
            path.append((i - 1, j))
            i, j = i - 2, j - 1
        if i < 0 or j < 0:
            break
    path.append((0, 0))
    out = np.array(path[::-1], dtype=np.int64)
    out[:, 0] = np.clip(out[:, 0], 0, na - 1)
    out[:, 1] = np.clip(out[:, 1], 0, nb - 1)
    return out, float(D[-1, -1] / max(len(out), 1))


def time_map(
    path: np.ndarray, n_guide: int, strength: float = 1.0, smooth_frames: int = 7, rate_limits: tuple = (0.5, 2.0)
) -> np.ndarray:
    """dub frame position for every guide frame (float, monotonic, smoothed)."""
    gi, dj = path[:, 0].astype(np.float64), path[:, 1].astype(np.float64)
    # average dub position for every guide frame on the path
    sums = np.bincount(gi.astype(int), weights=dj, minlength=n_guide)
    cnts = np.bincount(gi.astype(int), minlength=n_guide)
    m = np.where(cnts > 0, sums / np.maximum(cnts, 1), np.nan)
    valid = ~np.isnan(m)
    m = np.interp(np.arange(n_guide), np.flatnonzero(valid), m[valid])
    m = median_filter(m, size=5, mode="nearest")
    m = uniform_filter1d(m, size=max(1, smooth_frames), mode="nearest")
    # keep the local tempo within the DTW slope limits (0.5x..2x) after smoothing
    d = np.clip(np.diff(m), rate_limits[0], rate_limits[1])
    m = m[0] + np.concatenate([[0.0], np.cumsum(d)])
    if strength < 1.0:
        identity = np.arange(n_guide) * (m[-1] / max(n_guide - 1, 1))
        m = strength * m + (1.0 - strength) * identity
    return m


# ---------------------------------------------------------------------------- WSOLA
def wsola_warp(x: np.ndarray, sr: int, src_pos: np.ndarray, frame: int = 1024, hop: int = 256, tol: int = 256) -> np.ndarray:
    """Render ``len(src_pos)`` output samples; output sample t is taken from x near ``src_pos[t]``.

    Waveform-similarity overlap-add: each grain is shifted (within ±tol) to best
    continue the previous grain, so there is no phasiness and pitch is untouched.
    """
    x = np.asarray(x, dtype=np.float32).reshape(-1)
    n_out = len(src_pos)
    win = np.hanning(frame).astype(np.float32)
    pad = frame + tol
    xp = np.concatenate([np.zeros(pad, np.float32), x, np.zeros(pad + frame, np.float32)])
    out = np.zeros(n_out + frame, dtype=np.float32)
    norm = np.zeros(n_out + frame, dtype=np.float32)
    prev_start = None
    for k, t in enumerate(range(0, n_out, hop)):
        center = float(src_pos[min(t, n_out - 1)])
        nominal = int(round(center)) - frame // 2 + pad
        if prev_start is None:
            start = nominal
        else:
            target = xp[prev_start + hop : prev_start + hop + frame]  # natural continuation of the previous grain
            lo = max(0, nominal - tol)
            region = xp[lo : nominal + tol + frame]
            if len(region) >= frame and np.any(target):
                corr = np.correlate(region, target, mode="valid")
                energy = np.sqrt(uniform_filter1d(region.astype(np.float64) ** 2, size=frame, mode="constant")[frame // 2 : frame // 2 + len(corr)] * frame + 1e-12)
                start = lo + int(np.argmax(corr / energy[: len(corr)]))
            else:
                start = nominal
        grain = xp[start : start + frame]
        if len(grain) < frame:
            grain = np.pad(grain, (0, frame - len(grain)))
        a = t - frame // 2
        lo_o, hi_o = max(0, a), min(len(out), a + frame)
        out[lo_o:hi_o] += grain[lo_o - a : hi_o - a] * win[lo_o - a : hi_o - a]
        norm[lo_o:hi_o] += win[lo_o - a : hi_o - a]
        prev_start = start
    y = out[:n_out] / np.maximum(norm[:n_out], 1e-3)
    return y.astype(np.float32)


# ---------------------------------------------------------------------------- public API
def align_to_guide(
    dub: np.ndarray,
    guide: np.ndarray,
    sr: int,
    *,
    strength: float = 1.0,
    progress: Optional[Callable[[float], None]] = None,
) -> tuple[np.ndarray, AlignReport]:
    """Time-warp *dub* so its words land where they are in *guide*. Output length = len(guide)."""
    dub = np.asarray(dub, dtype=np.float32).reshape(-1)
    guide = np.asarray(guide, dtype=np.float32).reshape(-1)
    fa, fb = features(guide, sr), features(dub, sr)
    if progress:
        progress(0.15)
    band = None
    if len(fa) * len(fb) > 4_000_000:  # long lines: stay near the diagonal (±3 s)
        band = int(3.0 / HOP_SEC) + abs(len(fa) - len(fb))
    path, cost = dtw_path(fa, fb, band=band)
    if progress:
        progress(0.55)
    m = time_map(path, len(fa), strength=strength)
    hop = int(round(HOP_SEC * sr))
    # frame index -> sample position (frame k is centred at k*hop + win/2; the offset cancels)
    t_frames = np.arange(len(m)) * hop
    src = np.interp(np.arange(len(guide)), t_frames, m * hop)
    rates = np.diff(m)
    shift = np.abs(m - np.arange(len(m))) * HOP_SEC * 1000.0
    y = wsola_warp(dub, sr, src)
    if progress:
        progress(1.0)
    rep = AlignReport(
        mean_shift_ms=float(np.mean(shift)),
        max_shift_ms=float(np.max(shift)),
        min_rate=float(np.percentile(rates, 2)) if len(rates) else 1.0,
        max_rate=float(np.percentile(rates, 98)) if len(rates) else 1.0,
        cost=cost,
    )
    return y, rep


def activity(x: np.ndarray, sr: int) -> np.ndarray:
    """Speech activity 0..1 at the feature rate (100 Hz): smoothed log energy above the noise floor."""
    x = np.asarray(x, dtype=np.float32).reshape(-1)
    hop = int(round(HOP_SEC * sr))
    n = len(x) // hop
    if n == 0:
        return np.zeros(0, np.float32)
    e = np.sqrt(np.mean(x[: n * hop].reshape(n, hop).astype(np.float64) ** 2, axis=1) + 1e-10)
    db = 20 * np.log10(e)
    floor = np.percentile(db, 10)
    top = np.percentile(db, 98)
    act = np.clip((db - floor - 6.0) / max(1.0, top - floor - 6.0), 0.0, 1.0)
    return uniform_filter1d(act, 5).astype(np.float32)


def fit_to_activity(
    dub: np.ndarray,
    sr: int,
    reference: np.ndarray,
    *,
    strength: float = 1.0,
    rate_limits: tuple = (0.75, 1.33),
    progress: Optional[Callable[[float], None]] = None,
) -> tuple[np.ndarray, AlignReport]:
    """Fit a dub to *reference* speech activity (100 Hz, 0..1) — e.g. lip movement from the picture
    or the original's voice activity. Works across languages: phrases are moved and gently
    stretched (within *rate_limits*) so they start and stop with the mouths on screen.
    Output length = len(reference) * 10 ms.
    """
    dub = np.asarray(dub, dtype=np.float32).reshape(-1)
    ref = np.asarray(reference, dtype=np.float32).reshape(-1)
    act = activity(dub, sr)
    if progress:
        progress(0.1)
    # onsets weigh extra: phrase starts are what viewers notice
    def feat(v):
        on = np.maximum(0.0, np.diff(v, prepend=v[:1]))
        return np.stack([v, 2.0 * uniform_filter1d(on, 3)], axis=1)

    # 20 ms resolution is plenty for picture sync (a frame is 40 ms) and keeps the DTW matrix small
    dec = 2

    def decimate(v):
        n = len(v) // dec
        return v[: n * dec].reshape(n, dec).mean(axis=1)

    fa, fb = feat(decimate(ref)), feat(decimate(act))
    band = int(4.0 / (HOP_SEC * dec)) + abs(len(fa) - len(fb))
    path, cost = dtw_path(fa, fb, band=band if len(fa) * len(fb) > 2_000_000 else None, metric="abs")
    if progress:
        progress(0.5)
    m_dec = time_map(path, len(fa), strength=strength, smooth_frames=13, rate_limits=rate_limits)
    # back to 10 ms frames
    m = np.interp(np.arange(len(ref)) / dec, np.arange(len(m_dec)), m_dec) * dec
    hop = int(round(HOP_SEC * sr))
    n_out = len(ref) * hop
    src = np.interp(np.arange(n_out), np.arange(len(m)) * hop, m * hop)
    src = np.clip(src, 0, len(dub) - 1)
    y = wsola_warp(dub, sr, src)
    if progress:
        progress(1.0)
    rates = np.diff(m)
    shift = np.abs(m - np.arange(len(m))) * HOP_SEC * 1000.0
    rep = AlignReport(
        mean_shift_ms=float(np.mean(shift)), max_shift_ms=float(np.max(shift)),
        min_rate=float(np.percentile(rates, 2)) if len(rates) else 1.0,
        max_rate=float(np.percentile(rates, 98)) if len(rates) else 1.0, cost=cost,
    )
    return y, rep


__all__ = ["fit_to_activity", "activity", "align_to_guide", "AlignReport", "features", "dtw_path", "time_map", "wsola_warp"]
