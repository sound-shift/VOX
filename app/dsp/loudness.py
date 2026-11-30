"""Loudness measurement (ITU-R BS.1770 / EBU R128) and normalization — vectorized numpy."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence, Tuple

import numpy as np
from scipy.signal import resample_poly, sosfilt

TARGET_LUFS = -23.0
TRUE_PEAK_LIMIT = -1.0  # dBTP
OVERSAMPLE = 4
_ABS_GATE = -70.0
_EPS = 1e-12


@dataclass
class LoudnessReport:
    integrated_lufs: float
    loudness_range: float
    true_peak: float
    target_lufs: float = TARGET_LUFS

    def as_dict(self) -> dict:
        return {
            "integrated_lufs": self.integrated_lufs,
            "loudness_range": self.loudness_range,
            "true_peak": self.true_peak,
            "target_lufs": self.target_lufs,
        }


def _as_array(signal: Sequence[float] | np.ndarray) -> np.ndarray:
    return np.asarray(signal, dtype=np.float32).reshape(-1)


def _k_weighting_sos(sr: int) -> np.ndarray:
    """K-weighting (pre-filter shelf + RLB high-pass) for any sample rate (BS.1770-4)."""
    # Stage 1: high-shelf
    f0 = 1681.974450955533
    G = 3.999843853973347
    Q = 0.7071752369554196
    K = np.tan(np.pi * f0 / sr)
    Vh = 10 ** (G / 20.0)
    Vb = Vh ** 0.4996667741545416
    a0 = 1.0 + K / Q + K * K
    b_shelf = [(Vh + Vb * K / Q + K * K) / a0, 2.0 * (K * K - Vh) / a0, (Vh - Vb * K / Q + K * K) / a0]
    a_shelf = [1.0, 2.0 * (K * K - 1.0) / a0, (1.0 - K / Q + K * K) / a0]
    # Stage 2: RLB high-pass
    f0 = 38.13547087602444
    Q = 0.5003270373238773
    K = np.tan(np.pi * f0 / sr)
    a0 = 1.0 + K / Q + K * K
    b_hp = [1.0, -2.0, 1.0]
    a_hp = [1.0, 2.0 * (K * K - 1.0) / a0, (1.0 - K / Q + K * K) / a0]
    return np.array([b_shelf + a_shelf, b_hp + a_hp], dtype=np.float64)


def _block_powers(x: np.ndarray, sr: int, block_sec: float, overlap: float) -> np.ndarray:
    """Mean-square power of K-weighted overlapping blocks (block = whole number of hops)."""
    block = int(round(block_sec * sr))
    hop = max(1, int(round(block * (1.0 - overlap))))
    per_block = max(1, int(round(block / hop)))
    n_hops = len(x) // hop
    if n_hops < per_block:
        return np.array([], dtype=np.float64)
    y = sosfilt(_k_weighting_sos(sr).astype(np.float32), x[: n_hops * hop].astype(np.float32, copy=False))
    hop_energy = np.einsum("ij,ij->i", y.reshape(n_hops, hop), y.reshape(n_hops, hop)).astype(np.float64)
    csum = np.concatenate(([0.0], np.cumsum(hop_energy)))
    return (csum[per_block:] - csum[:-per_block]) / (per_block * hop)


def _lufs(power: np.ndarray | float) -> np.ndarray | float:
    return -0.691 + 10.0 * np.log10(np.maximum(power, _EPS))


def integrated_loudness(signal: Sequence[float] | np.ndarray, sr: int) -> float:
    x = _as_array(signal)
    powers = _block_powers(x, sr, 0.400, 0.75)
    if powers.size == 0:
        # Too short for gating — fall back to ungated loudness of the whole signal
        if x.size == 0:
            return -float("inf")
        y = sosfilt(_k_weighting_sos(sr), x.astype(np.float64))
        p = float(np.mean(y * y))
        return float(_lufs(p)) if p > _EPS else -float("inf")
    loud = _lufs(powers)
    gated = powers[loud > _ABS_GATE]
    if gated.size == 0:
        return -float("inf")
    rel_thresh = _lufs(np.mean(gated)) - 10.0
    final = powers[(loud > _ABS_GATE) & (loud > rel_thresh)]
    if final.size == 0:
        return -float("inf")
    return float(_lufs(np.mean(final)))


def loudness_range(signal: Sequence[float] | np.ndarray, sr: int) -> float:
    """EBU Tech 3342 loudness range (short-term 3 s blocks, 10th–95th percentile)."""
    x = _as_array(signal)
    powers = _block_powers(x, sr, 3.0, 2.0 / 3.0)
    if powers.size < 2:
        return 0.0
    loud = _lufs(powers)
    gated = powers[loud > _ABS_GATE]
    if gated.size < 2:
        return 0.0
    rel = _lufs(np.mean(gated)) - 20.0
    vals = _lufs(gated)
    vals = vals[vals > rel]
    if vals.size < 2:
        return 0.0
    return float(np.percentile(vals, 95) - np.percentile(vals, 10))


_TP_TAPS = 12  # taps per polyphase branch (48-tap 4x interpolator, as in BS.1770-4 Annex 2)
_TP_FILTERS: dict = {}


def _tp_filters(oversample: int) -> np.ndarray:
    if oversample not in _TP_FILTERS:
        from scipy.signal import firwin

        h = firwin(_TP_TAPS * oversample, 0.9 / oversample) * oversample
        # branch p evaluates x at fractional offset p/oversample
        _TP_FILTERS[oversample] = h.reshape(_TP_TAPS, oversample).T[:, ::-1].astype(np.float32)
    return _TP_FILTERS[oversample]


def true_peak(signal: Sequence[float] | np.ndarray, oversample: int = OVERSAMPLE) -> float:
    """True peak in dBTP.

    Inter-sample overshoot only happens next to loud samples, so the polyphase
    interpolator is evaluated only around samples within 6 dB of the sample peak.
    """
    x = _as_array(signal)
    if x.size == 0:
        return -120.0
    absx = np.abs(x)
    sample_peak = float(absx.max())
    if sample_peak <= 1e-9:
        return -120.0
    hot = np.flatnonzero(absx >= sample_peak * 0.5)
    # evaluate between hot[i]-1 .. hot[i]+1
    centers = np.unique(np.clip(np.concatenate((hot - 1, hot)), 0, x.size - 1))
    half = _TP_TAPS // 2
    xp = np.pad(x, (half, half))
    idx = centers[:, None] + np.arange(_TP_TAPS)[None, :] + 1
    segs = xp[idx]  # (n, taps)
    filt = _tp_filters(oversample)  # (oversample, taps)
    peak = sample_peak
    chunk = 200_000
    for start in range(0, segs.shape[0], chunk):
        vals = segs[start : start + chunk] @ filt.T
        peak = max(peak, float(np.max(np.abs(vals))))
    return 20.0 * float(np.log10(max(peak, 1e-9)))


def estimate_loudness(signal: Sequence[float] | np.ndarray, sr: int, max_blocks: int = 600) -> float:
    """Integrated loudness; for long signals estimated from evenly spread 400 ms blocks."""
    x = _as_array(signal)
    block = int(0.4 * sr)
    total_blocks = len(x) // (block // 4)
    if total_blocks <= max_blocks * 4:
        return integrated_loudness(x, sr)
    warm = int(0.1 * sr)
    starts = np.linspace(warm, len(x) - block - 1, max_blocks).astype(np.int64)
    idx = starts[:, None] + np.arange(-warm, block)[None, :]
    segs = x[idx]
    y = sosfilt(_k_weighting_sos(sr).astype(np.float32), segs, axis=1)[:, warm:]
    powers = np.mean(y.astype(np.float64) ** 2, axis=1)
    loud = _lufs(powers)
    gated = powers[loud > _ABS_GATE]
    if gated.size == 0:
        return -float("inf")
    rel = _lufs(np.mean(gated)) - 10.0
    final = powers[(loud > _ABS_GATE) & (loud > rel)]
    return float(_lufs(np.mean(final))) if final.size else -float("inf")


def measure(signal: Sequence[float] | np.ndarray, sr: int) -> LoudnessReport:
    x = _as_array(signal)
    return LoudnessReport(
        integrated_lufs=integrated_loudness(x, sr),
        loudness_range=loudness_range(x, sr),
        true_peak=true_peak(x),
    )


def gain_to_target(signal: Sequence[float] | np.ndarray, sr: int, target_lufs: float = TARGET_LUFS) -> float:
    """Linear gain that brings *signal* to *target_lufs* (1.0 for silence)."""
    current = integrated_loudness(signal, sr)
    if not np.isfinite(current):
        return 1.0
    return float(10 ** ((target_lufs - current) / 20.0))


def peak_limit(y: np.ndarray, sr: int, ceiling_db: float, *, max_reduction_db: float = 6.0) -> np.ndarray:
    """Look-ahead peak limiter (offline, vectorised).

    The gain curve is the minimum of the needed gain over a 50 ms hold window,
    smoothed over 25 ms; smoothing a hold-minimum never exceeds the needed gain,
    so samples land at or under *ceiling_db* (sample peak; true peak is re-checked
    by the caller).
    """
    from scipy.ndimage import minimum_filter1d, uniform_filter1d

    ceiling = 10 ** (ceiling_db / 20.0)
    floor_gain = 10 ** (-max_reduction_db / 20.0)
    a = np.abs(y)
    need = np.minimum(1.0, ceiling / np.maximum(a, 1e-12)).astype(np.float32)
    if need.min() >= 1.0:
        return y
    need = np.maximum(need, np.float32(floor_gain))
    hold = max(3, int(0.05 * sr) | 1)
    g = minimum_filter1d(need, size=hold, mode="nearest")
    g = uniform_filter1d(g, size=max(3, hold // 2), mode="nearest")
    return (y * g).astype(np.float32)


def normalize(
    signal: Sequence[float] | np.ndarray,
    sr: int,
    target_lufs: float = TARGET_LUFS,
    true_peak_limit: float = TRUE_PEAK_LIMIT,
    limit_db: float = 6.0,
) -> Tuple[np.ndarray, LoudnessReport]:
    """Normalize to *target_lufs*.

    Peaks that would cross the true-peak ceiling are first caught by a transparent
    peak limiter (at most *limit_db* of gain reduction, 0 disables it); whatever is
    still over the ceiling is solved by lowering the whole file — the ceiling wins.
    """
    x = _as_array(signal)
    gain = gain_to_target(x, sr, target_lufs)
    y = x * np.float32(gain)
    tp = true_peak(y)
    if tp > true_peak_limit and limit_db > 0:
        ceiling = true_peak_limit - 0.3
        # limiting lowers loudness a little: re-level and limit again (converges in 2-3 rounds)
        for _ in range(3):
            y = peak_limit(y, sr, ceiling, max_reduction_db=limit_db)
            level = integrated_loudness(y, sr)
            if not np.isfinite(level) or abs(level - target_lufs) < 0.1:
                break
            y = y * np.float32(10 ** ((target_lufs - level) / 20.0))
        y = peak_limit(y, sr, ceiling, max_reduction_db=limit_db)
        tp = true_peak(y)
    if tp > true_peak_limit:
        y = y * np.float32(10 ** ((true_peak_limit - 0.1 - tp) / 20.0))
    y = np.clip(y, -1.0, 1.0).astype(np.float32)
    report = measure(y, sr)
    report.target_lufs = target_lufs
    return y, report


__all__ = [
    "LoudnessReport",
    "measure",
    "normalize",
    "integrated_loudness",
    "loudness_range",
    "true_peak",
    "gain_to_target",
    "estimate_loudness",
    "TARGET_LUFS",
    "TRUE_PEAK_LIMIT",
]
