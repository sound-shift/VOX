"""Input monitoring: near-zero-latency chain and the engine's mic pass-through."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from app.dsp.realtime import ChainParams, MonitorChain, minimum_phase_fir

SR = 48000


def test_minimum_phase_fir_matches_magnitude_and_is_early():
    freqs = np.linspace(0, SR / 2, 1025)
    mag = np.where(freqs < 1000, 0.5, 1.0) * np.where(freqs > 5000, 2.0, 1.0)
    h = minimum_phase_fir(mag, taps=256)
    H = np.abs(np.fft.rfft(h, 2048))
    for f, want in ((300, 0.5), (2500, 1.0), (9000, 2.0)):
        i = int(f / (SR / 2) * 1024)
        assert H[i] == pytest.approx(want, rel=0.15)
    energy = np.cumsum(h.astype(np.float64) ** 2)
    # minimum phase: most energy in the first few milliseconds (a linear-phase FIR would centre at 128)
    assert np.searchsorted(energy, 0.9 * energy[-1]) < 48


def test_monitor_chain_latency_and_block_sizes():
    p = ChainParams(sr=SR, match_h=np.ones(1025))
    chain = MonitorChain(p)
    assert chain.latency <= 64  # < 1.5 ms of look-ahead
    rng = np.random.default_rng(0)
    for n in (128, 256, 512):
        y = chain.process((rng.standard_normal(n) * 0.05).astype(np.float32))
        assert y.shape == (n,) and np.all(np.isfinite(y))


def test_monitor_chain_skips_plugins_with_latency():
    zero = SimpleNamespace(latency=0, process=lambda x: x * np.float32(0.5))
    slow = SimpleNamespace(latency=512, process=lambda x: x)
    chain = MonitorChain(ChainParams(sr=SR, comp_ratio=1.0), [zero, slow])
    assert chain.plugins == [zero] and chain.skipped_plugins == [slow]


class _Stream:
    latency = (0.003, 0.003)
    device = (0, 0)

    def stop(self):
        pass

    def close(self):
        pass


def _callback(engine, mic):
    out = np.zeros((len(mic), 2), np.float32)
    status = SimpleNamespace(input_overflow=False, output_underflow=False)
    engine._callback_duplex(mic[:, None].astype(np.float32), out, len(mic), None, status)
    return out


def test_engine_direct_and_processed_monitoring():
    from app.audio.device_engine import MONITOR_DIRECT, MONITOR_OFF, MONITOR_PROCESSED, AudioEngine

    engine = AudioEngine(SR)
    engine._stream = _Stream()
    engine._has_input = True
    mic = (np.sin(2 * np.pi * 440 * np.arange(256) / SR) * 0.2).astype(np.float32)
    assert np.all(_callback(engine, mic) == 0)  # off by default
    engine.set_input_monitor(MONITOR_DIRECT)
    out = _callback(engine, mic)
    np.testing.assert_allclose(out[:, 0], mic, atol=1e-7)
    np.testing.assert_allclose(out[:, 1], mic, atol=1e-7)
    half = SimpleNamespace(latency=0, process=lambda x: x * np.float32(0.5))
    engine.set_input_monitor(MONITOR_PROCESSED, half)
    np.testing.assert_allclose(_callback(engine, mic)[:, 0], mic * 0.5, atol=1e-7)
    assert engine.monitor_latency_ms() == pytest.approx(6.0, abs=0.01)

    def boom(_x):
        raise RuntimeError("plugin crashed")

    engine.set_input_monitor(MONITOR_PROCESSED, SimpleNamespace(latency=0, process=boom))
    out = _callback(engine, mic)  # must not raise inside the audio callback
    assert engine.monitor_mode == MONITOR_DIRECT
    assert any(e.startswith("monitor_error") for e in engine.poll_events())
    engine.set_input_monitor(MONITOR_OFF)
    assert np.all(_callback(engine, mic) == 0)
    engine.shutdown()


def test_block_size_follows_buffer_setting():
    from app.audio.device_engine import BLOCK_FOR_LATENCY

    assert BLOCK_FOR_LATENCY == {"high": 512, "low": 256, "lowest": 128}
