"""Where in the line the actor should be right now (the 'wipe' over the text on the picture).

Without a guide the wipe runs evenly over the cue. With the original voice, it follows
the original's speech: it only advances while the original actor is actually talking,
so pauses in the line are pauses of the wipe too.
"""
from __future__ import annotations

from typing import Optional

import numpy as np

CURVE_RATE = 100.0  # samples per second of a progress curve


def speech_curve(guide: np.ndarray, sr: int, start: float, end: float) -> Optional[np.ndarray]:
    """Cumulative speech progress 0..1 over [start, end) at CURVE_RATE, from the guide audio of that span.
    None when the span is (almost) silent — the caller falls back to an even wipe."""
    from app.lipsync.align import activity

    x = np.asarray(guide, dtype=np.float32).reshape(-1)
    n = int(round((end - start) * CURVE_RATE))
    if n < 5 or len(x) < sr * 0.1:
        return None
    act = activity(x, sr).astype(np.float64)
    if len(act) == 0 or float(np.max(act)) < 0.15:
        return None
    act = np.interp(np.linspace(0, len(act) - 1, n), np.arange(len(act)), act)
    w = np.where(act > 0.25, act, 0.0) + 0.02  # a little drift so the wipe never stalls completely
    cum = np.cumsum(w)
    return (cum / cum[-1]).astype(np.float32)


def progress(start: float, end: float, t: float, curve: Optional[np.ndarray] = None) -> float:
    if t <= start:
        return 0.0
    if t >= end or end <= start:
        return 1.0
    if curve is not None and len(curve) > 1:
        pos = (t - start) * CURVE_RATE
        return float(np.interp(pos, np.arange(len(curve)), curve))
    return (t - start) / (end - start)


def chars_spoken(text: str, fraction: float) -> int:
    """How many characters of *text* the wipe covers. Spaces cost little, so words get
    their time in proportion to their length."""
    if fraction <= 0.0 or not text:
        return 0
    if fraction >= 1.0:
        return len(text)
    weights = np.array([0.35 if ch.isspace() else 1.0 for ch in text], dtype=np.float64)
    cum = np.cumsum(weights)
    target = fraction * cum[-1]
    return int(np.searchsorted(cum, target, side="right"))


__all__ = ["speech_curve", "progress", "chars_spoken", "CURVE_RATE"]
