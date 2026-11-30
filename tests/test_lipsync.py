"""Lip-sync tools: auto-align, sync measurement, mouth activity."""
from __future__ import annotations

import numpy as np
import pytest

SR = 16000  # speech features are bandwidth-limited anyway; keeps the tests fast


def _syllables(onsets, sr=SR, total=None, seed=0):
    """Speech-like test signal: voiced 'syllables' with different vowels (formants) and pitch."""
    rng = np.random.default_rng(seed)
    total = total or int((max(onsets) + 0.6) * sr)
    x = np.zeros(total, np.float32)
    vowels = [(700, 1200), (300, 2300), (500, 900), (400, 1900), (650, 1700)]
    for k, on in enumerate(onsets):
        dur = 0.18 + 0.08 * (k % 3)
        n = int(dur * sr)
        t = np.arange(n) / sr
        f0 = 120 + 25 * np.sin(k)
        src = np.sign(np.sin(2 * np.pi * f0 * t)) * 0.3 + rng.standard_normal(n) * 0.02
        f1, f2 = vowels[k % len(vowels)]
        y = np.zeros(n)
        for f, bw in ((f1, 80), (f2, 120)):
            r = np.exp(-np.pi * bw / sr)
            a = [1, -2 * r * np.cos(2 * np.pi * f / sr), r * r]
            from scipy.signal import lfilter

            y += lfilter([1 - r], a, src)
        env = np.sin(np.pi * np.arange(n) / n) ** 0.7
        s = int(on * sr)
        x[s : s + n] += (y * env).astype(np.float32)[: len(x) - s]
    return x / (np.max(np.abs(x)) + 1e-9) * 0.5


def _onsets_from(x, sr=SR, thresh=0.1):
    from scipy.ndimage import uniform_filter1d

    env = uniform_filter1d(np.abs(x), int(0.01 * sr))
    on = env > thresh * env.max()
    edges = np.flatnonzero(np.diff(on.astype(int)) == 1) / sr
    merged = []
    for e in edges:  # threshold chatter on a rising edge is one onset
        if not merged or e - merged[-1] > 0.05:
            merged.append(e)
    return np.array(merged)


GUIDE_ON = [0.30, 0.62, 0.95, 1.40, 1.70, 2.20, 2.55, 3.00]
# the actor was early on some syllables, late on others (up to ~180 ms)
DUB_ON = [0.25, 0.70, 1.10, 1.48, 1.85, 2.30, 2.62, 3.18]


def test_align_moves_syllables_onto_the_guide():
    from app.lipsync.align import align_to_guide

    guide = _syllables(GUIDE_ON, seed=1)
    dub = _syllables(DUB_ON, total=len(guide) + int(0.2 * SR), seed=2)
    aligned, rep = align_to_guide(dub, guide, SR)
    assert len(aligned) == len(guide)
    g_on = _onsets_from(guide)
    before = _onsets_from(dub)
    after = _onsets_from(aligned)
    assert len(after) == len(g_on)
    err_before = np.max(np.abs(before[: len(g_on)] - g_on))
    err_after = np.max(np.abs(after - g_on))
    assert err_before > 0.12
    assert err_after < 0.04  # within one video frame at 25 fps (was up to 180 ms)
    assert rep.max_shift_ms > 100
    assert 0.5 <= rep.min_rate and rep.max_rate <= 2.0


def test_align_keeps_pitch():
    from app.lipsync.align import wsola_warp

    sr = SR
    t = np.arange(sr) / sr
    x = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    # play it 25 % slower: 1.25 s of output from 1 s of input
    n_out = int(1.25 * sr)
    y = wsola_warp(x, sr, np.linspace(0, sr - 1, n_out))
    seg = y[2000:-2000]
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
    f = np.argmax(spec) * sr / len(seg)
    assert f == pytest.approx(220, abs=3)


def test_strength_zero_is_identity_timing():
    from app.lipsync.align import time_map

    path = np.array([[i, min(2 * i, 199)] for i in range(100)])
    m = time_map(path, 100, strength=0.0)
    assert np.allclose(np.diff(m), m[-1] / 99, atol=1e-6)


def test_sync_offsets_found():
    from app.lipsync.sync import measure_sync

    guide = _syllables(GUIDE_ON, seed=1)
    late = np.concatenate([np.zeros(int(0.12 * SR), np.float32), guide])[: len(guide)]
    phrases = measure_sync(late, guide, SR, fps=25.0)
    assert phrases
    offs = [p.offset_ms for p in phrases]
    assert np.median(offs) == pytest.approx(120, abs=15)
    assert all(p.frames == pytest.approx(3.0, abs=0.5) for p in phrases)


def test_mouth_activity_and_closures():
    from app.lipsync.mouth import MouthTrack

    fps = 25.0
    t = np.arange(int(4 * fps)) / fps
    opening = np.clip(np.sin(2 * np.pi * 3 * t), 0, None)  # speaking 0..2 s
    opening[t >= 2.0] = 0.0
    track = MouthTrack(fps=fps, openness=opening.astype(np.float32), face=np.ones_like(opening, bool))
    active = track.speaking()
    assert active[: int(1.8 * fps)].mean() > 0.8
    assert active[int(2.5 * fps):].mean() < 0.1
    closes = track.closures()
    assert len(closes) >= 4  # lips meet between the syllables
    assert all(c < 2.1 for c in closes)


def test_mouth_track_roundtrip(tmp_path):
    from app.lipsync.mouth import MouthTrack

    tr = MouthTrack(fps=24.0, openness=np.linspace(0, 1, 48, dtype=np.float32), face=np.ones(48, bool))
    p = tmp_path / "m.npz"
    tr.save(p)
    back = MouthTrack.load(p)
    assert back.fps == 24.0 and np.allclose(back.openness, tr.openness)
    assert back.value_at(1.0) == pytest.approx(tr.openness[24], abs=1e-6)


def test_timecode_formatting():
    from app.ui.transport_bar import timecode

    assert timecode(0.0, 25) == "00:00:00:00"
    assert timecode(13.0, 25) == "00:00:13:00"
    assert timecode(61.52, 25) == "00:01:01:13"
    assert timecode(3600 + 0.5, 24) == "01:00:00:12"
