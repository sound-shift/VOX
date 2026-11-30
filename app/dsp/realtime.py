"""Streaming (block-based) voice processing chain.

The same chain is used for live monitoring (small blocks from the audio engine)
and for offline export (large blocks), so what you hear is what you export.
Output is delayed by ``chain.latency`` samples; callers compensate by feeding
the chain ``latency`` samples ahead (see ``app.dsp.render``).

Order (spectral part works on the raw track signal, so a captured noise print
matches the material it was taken from):

    STFT: voice isolation (HPSS) -> denoise (noise print or adaptive gate)
          -> de-reverb -> match EQ -> de-esser
    input gain (auto, to the -23 LUFS working level) -> HPF 80 Hz -> gate
    -> compressor -> saturation -> exciter -> look-ahead limiter
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy.ndimage import median_filter
from scipy.signal import butter, sosfilt, sosfilt_zi

EPS = 1e-12
N_FFT = 2048
HOP = N_FFT // 4
N_BINS = N_FFT // 2 + 1
SUB = 32  # dynamics control-rate sub-block (samples)
HPSS_K = 8  # frames of look-ahead/behind for isolation median (kernel 2K+1)


@dataclass
class ChainParams:
    sr: int = 48000
    input_gain: float = 1.0
    # isolation (HPSS heuristic)
    isolation: float = 0.0
    # denoise
    noise_profile: Optional[np.ndarray] = None  # magnitude per bin (any length; resampled)
    denoise_db: float = 12.0
    denoise_floor_db: float = -36.0
    denoise_sensitivity: float = 0.5
    adaptive_denoise: bool = True  # used when no noise profile
    # de-reverb
    dereverb: float = 0.0
    # match EQ: complex/real gain per bin (any length; resampled to N_BINS)
    match_h: Optional[np.ndarray] = None
    # de-esser
    deess_db: float = 0.0
    # gate
    gate: bool = False
    gate_open_db: float = -45.0
    gate_close_db: float = -50.0
    gate_ratio: float = 1.5
    # compressor
    comp_thresh_db: float = -24.0
    comp_ratio: float = 2.5
    comp_attack_ms: float = 15.0
    comp_release_ms: float = 90.0
    comp_knee_db: float = 6.0
    comp_makeup_db: float = 0.0
    # colour
    sat_drive_db: float = 0.0
    sat_mix: float = 0.0
    exciter_amount: float = 0.0
    exciter_fc: float = 4000.0
    # limiter
    limiter_ceiling_db: float = -1.0
    limiter_lookahead_ms: float = 3.0
    limiter_release_ms: float = 50.0
    output_gain: float = 1.0


def _resample_bins(values: np.ndarray, n: int) -> np.ndarray:
    values = np.asarray(values)
    if values.shape[0] == n:
        return values
    src = np.linspace(0.0, 1.0, values.shape[0])
    dst = np.linspace(0.0, 1.0, n)
    if np.iscomplexobj(values):
        return np.interp(dst, src, values.real) + 1j * np.interp(dst, src, values.imag)
    return np.interp(dst, src, values)


class _SpectralStage:
    """WOLA STFT processor with optional frame look-ahead for HPSS."""

    def __init__(self, p: ChainParams) -> None:
        self.p = p
        sr = p.sr
        self.window = np.hanning(N_FFT + 1)[:-1].astype(np.float32)  # periodic Hann
        self.ola_norm = float(np.sum(self.window**2) / HOP)
        self.in_buf = np.zeros(N_FFT - HOP, dtype=np.float32)
        self.ola = np.zeros(N_FFT, dtype=np.float32)
        freqs = np.linspace(0.0, sr / 2.0, N_BINS)
        self.freqs = freqs

        self.use_iso = p.isolation > 0.01
        self.lookahead = HPSS_K if self.use_iso else 0
        self.iso_hist: Optional[np.ndarray] = None  # magnitudes (bins, frames)
        self.iso_cplx: Optional[np.ndarray] = None
        if self.use_iso:
            vocal_band = (freqs >= 180.0) & (freqs <= 4500.0)
            speech_band = (freqs >= 300.0) & (freqs <= 3400.0)
            vm = np.zeros(N_BINS, dtype=np.float32)
            vm[vocal_band] = 1.0
            vm[speech_band] = 1.35
            self.vocal_mask = vm[:, None]

        # denoise
        self.profile = None
        if p.noise_profile is not None and len(p.noise_profile) > 1:
            prof = _resample_bins(np.asarray(p.noise_profile, dtype=np.float64), N_BINS)
            # NoiseProfile magnitudes come from scipy.signal.stft (scaled by 1/sum(window));
            # this STFT is unscaled, so bring the profile to the same units.
            self.profile = (prof * float(self.window.sum())).astype(np.float32)
        self.red_lin = 10 ** (-p.denoise_db / 20.0)
        self.floor_lin = 10 ** (p.denoise_floor_db / 20.0)
        self.adaptive = self.profile is None and p.adaptive_denoise and p.denoise_db > 0.1
        # decision-directed Wiener state
        sens = float(np.clip(p.denoise_sensitivity, 0.05, 1.0))
        self.oversub = 0.5 + 2.0 * sens  # noise power over-estimation (sensitivity)
        self.dd_alpha = 0.98
        self.g_prev: Optional[np.ndarray] = None
        self.p_prev: Optional[np.ndarray] = None
        self.min_gain = max(self.red_lin, self.floor_lin)
        # adaptive noise tracking (no noise print): minimum statistics — the noise floor is the
        # minimum of the smoothed power over the last ~1.5 s (8 sub-windows), digital silence ignored
        self.p_smooth: Optional[np.ndarray] = None
        self.ms_sub_len = max(1, int(round(0.19 * sr / HOP)))
        self.ms_count = 0
        self.ms_cur: Optional[np.ndarray] = None
        self.ms_ring: list = []
        self.frames_seen = 0  # the first frames contain the zero pre-fill: keep them out of the stats
        if self.profile is not None:
            # profile = mean magnitude; for Gaussian noise E|N|^2 = mean^2 * 4/pi
            self.profile_psd = (self.profile.astype(np.float64) ** 2) * (4.0 / np.pi)

        # de-reverb
        self.use_dereverb = p.dereverb > 0.01
        self.atk: Optional[np.ndarray] = None
        self.tail: Optional[np.ndarray] = None
        self.alpha_atk = 0.3 ** (HOP / 1024.0)
        self.alpha_tail = 0.98 ** (HOP / 1024.0)
        hf = np.clip((freqs - 1500.0) / 6000.0, 0.0, 1.0)
        self.dr_k = (0.6 + 0.4 * hf).astype(np.float32)

        # match EQ
        self.match = None
        if p.match_h is not None and len(p.match_h) > 1:
            self.match = np.abs(_resample_bins(np.asarray(p.match_h), N_BINS)).astype(np.float32)

        # de-esser
        self.deess_band = (freqs >= 5000.0) & (freqs <= 10000.0)

    @property
    def latency(self) -> int:
        return N_FFT + self.lookahead * HOP

    def noise_state(self) -> Optional[dict]:
        if self.profile is not None or not self.adaptive or not self.ms_ring:
            return None
        return {"ring": [m.copy() for m in self.ms_ring], "p_smooth": None if self.p_smooth is None else self.p_smooth.copy()}

    def adopt_noise_state(self, state: Optional[dict]) -> None:
        if not state or self.profile is not None or not self.adaptive:
            return
        self.ms_ring = [m.copy() for m in state["ring"]]
        self.p_smooth = None if state["p_smooth"] is None else state["p_smooth"].copy()

    # -- per-stage helpers on (bins, frames) magnitude matrices --
    def _isolate(self, mags: np.ndarray, cplx: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Delay frames by HPSS_K and apply harmonic/percussive voice emphasis."""
        k = HPSS_K
        if self.iso_hist is None:
            self.iso_hist = np.repeat(mags[:, :1], k, axis=1)  # pretend past = first frame
            self.iso_cplx = np.zeros((N_BINS, k), dtype=np.complex64)
        hist = np.concatenate((self.iso_hist, mags), axis=1)
        hist_c = np.concatenate((self.iso_cplx, cplx), axis=1)
        n_out = hist.shape[1] - 2 * k
        if n_out <= 0:
            self.iso_hist, self.iso_cplx = hist, hist_c
            return np.zeros((N_BINS, 0), np.float32), np.zeros((N_BINS, 0), np.complex64)
        # time-median over 2k+1 frames, only for the frames we output
        harmonic = np.partition(sliding_window_view(hist, 2 * k + 1, axis=1), k, axis=-1)[..., k]
        centre = hist[:, k : k + n_out]
        percussive = median_filter(centre, size=(17, 1), mode="nearest")
        total = harmonic + percussive + EPS
        a = self.p.isolation
        h_w = 0.55 + 0.35 * a
        p_w = max(0.05, 0.45 - 0.35 * a)
        combined = centre * (harmonic / total) * h_w + centre * (percussive / total) * p_w
        masked = combined * self.vocal_mask
        out_mag = centre * (1.0 - a) + masked * a
        gain = out_mag / (centre + EPS)
        out_c = hist_c[:, k : k + n_out] * gain
        # keep last 2k frames as context (k past + k future of next output)
        self.iso_hist = hist[:, -2 * k :]
        self.iso_cplx = hist_c[:, -2 * k :]
        return np.abs(out_c).astype(np.float32), out_c.astype(np.complex64)

    def _process_frames(self, Z: np.ndarray) -> np.ndarray:
        """Z: (bins, frames) complex spectra -> processed spectra (frames may be delayed)."""
        mag = np.abs(Z).astype(np.float32)
        if self.use_iso:
            mag, Z = self._isolate(mag, Z)
            if Z.shape[1] == 0:
                return Z
        gain = np.ones_like(mag)

        if self.profile is not None or self.adaptive:
            # Decision-directed Wiener filter (Ephraim–Malah): strong reduction of stationary noise
            # with little "musical noise". Noise power comes from the captured noise print, or is
            # tracked from the signal (smoothed power, minimum that rises slowly) when there is none.
            power = mag.astype(np.float64) ** 2
            g_out = np.empty_like(mag)
            g_prev = self.g_prev if self.g_prev is not None else np.ones(N_BINS)
            p_prev = self.p_prev if self.p_prev is not None else power[:, 0].copy()
            a = self.dd_alpha
            if self.profile is not None:
                lam_fixed = self.profile_psd * self.oversub
            else:
                ps = self.p_smooth
            for t in range(mag.shape[1]):
                pw = power[:, t]
                if self.profile is not None:
                    lam = lam_fixed
                else:
                    lam = None
                    self.frames_seen += 1
                    if self.frames_seen >= N_FFT // HOP and float(pw.sum()) > 1e-10:  # skip pre-fill & digital silence
                        ps = pw.copy() if ps is None else 0.7 * ps + 0.3 * pw
                        self.ms_cur = ps.copy() if self.ms_cur is None else np.minimum(self.ms_cur, ps)
                        self.ms_count += 1
                        if self.ms_count >= self.ms_sub_len:
                            self.ms_ring.append(self.ms_cur)
                            if len(self.ms_ring) > 8:
                                self.ms_ring.pop(0)
                            self.ms_cur = None
                            self.ms_count = 0
                    floor = None
                    for m in self.ms_ring:
                        floor = m if floor is None else np.minimum(floor, m)
                    if self.ms_cur is not None:
                        floor = self.ms_cur if floor is None else np.minimum(floor, self.ms_cur)
                    if floor is None:
                        g_out[:, t] = 1.0
                        continue
                    lam = np.maximum(floor, 1e-20) * (1.5 * self.oversub)  # minimum is biased low
                gamma = pw / lam
                xi = a * (g_prev**2 * p_prev) / lam + (1.0 - a) * np.maximum(gamma - 1.0, 0.0)
                g = np.maximum(self.min_gain, xi / (1.0 + xi))
                g_out[:, t] = g
                g_prev, p_prev = g, pw
            self.g_prev, self.p_prev = g_prev, p_prev
            if self.profile is None:
                self.p_smooth = ps
            gain *= g_out

        if self.use_dereverb:
            cur = mag * gain + EPS
            atk = self.atk if self.atk is not None else cur[:, 0].copy()
            tail = self.tail if self.tail is not None else cur[:, 0].copy()
            A = np.empty_like(cur)
            T = np.empty_like(cur)
            aa, at = self.alpha_atk, self.alpha_tail
            for t in range(cur.shape[1]):
                atk = np.maximum(aa * atk, cur[:, t])
                tail = at * tail + (1.0 - at) * cur[:, t]
                A[:, t] = atk
                T[:, t] = tail
            self.atk, self.tail = atk, tail
            r = T / (A + EPS)
            k = self.dr_k[:, None]
            suppr = np.clip((r - k) / (1.5 - k), 0.0, 1.0)
            gain *= 10 ** (-(12.0 * self.p.dereverb * suppr) / 20.0)

        if self.match is not None:
            gain *= self.match[:, None]

        if self.p.deess_db > 0.01:
            cur = mag * gain
            band_e = np.mean(cur[self.deess_band, :], axis=0) + EPS
            wide_e = np.mean(cur, axis=0) + EPS
            atten_db = np.clip((band_e / wide_e - 1.0) * self.p.deess_db, 0.0, self.p.deess_db)
            gain[self.deess_band, :] *= (10 ** (-atten_db / 20.0))[None, :]

        return Z * gain

    def process(self, x: np.ndarray) -> np.ndarray:
        """x length must be a multiple of HOP. Returns len(x) - (frames delayed by look-ahead) samples."""
        buf = np.concatenate((self.in_buf, x))
        n_frames = len(x) // HOP
        if n_frames == 0:
            return np.zeros(0, np.float32)
        idx = np.arange(N_FFT)[None, :] + (np.arange(n_frames) * HOP)[:, None]
        frames = buf[idx] * self.window[None, :]
        Z = np.fft.rfft(frames, axis=1).T.astype(np.complex64)  # (bins, frames)
        self.in_buf = buf[-(N_FFT - HOP):]
        Y = self._process_frames(Z)
        n_out = Y.shape[1]
        if n_out == 0:
            return np.zeros(0, np.float32)
        y_frames = np.fft.irfft(Y.T, n=N_FFT, axis=1).astype(np.float32) * self.window[None, :] / self.ola_norm
        out = np.empty(n_out * HOP, dtype=np.float32)
        ola = self.ola
        for i in range(n_out):
            ola += y_frames[i]
            out[i * HOP : (i + 1) * HOP] = ola[:HOP]
            ola[:-HOP] = ola[HOP:]
            ola[-HOP:] = 0.0
        return out


class _Dynamics:
    """Sample-domain stages after the spectral block."""

    def __init__(self, p: ChainParams) -> None:
        self.p = p
        sr = p.sr
        self.hpf = butter(2, 80.0 / (sr / 2), btype="highpass", output="sos")
        self.hpf_zi = sosfilt_zi(self.hpf) * 0.0
        self.exc = butter(2, p.exciter_fc / (sr / 2), btype="highpass", output="sos")
        self.exc_zi = sosfilt_zi(self.exc) * 0.0
        # control-rate envelopes
        self.rms_hist = np.full(max(1, int(round(0.020 * sr / SUB))), 1e-10, dtype=np.float64)
        self.comp_gain_db = 0.0
        self.comp_a = math.exp(-SUB / max(1.0, sr * p.comp_attack_ms / 1000.0))
        self.comp_r = math.exp(-SUB / max(1.0, sr * p.comp_release_ms / 1000.0))
        self.prev_comp_lin = 1.0
        self.gate_open = False
        self.gate_gain = 1.0
        self.gate_smooth = math.exp(-SUB / (0.005 * sr))
        self.prev_gate_lin = 1.0
        # limiter
        self.look_subs = max(1, int(math.ceil(p.limiter_lookahead_ms / 1000.0 * sr / SUB)))
        self.look = self.look_subs * SUB
        self.lim_delay = np.zeros(self.look, dtype=np.float32)
        self.lim_peaks = np.zeros(self.look_subs, dtype=np.float32)
        self.lim_gain = 1.0
        self.lim_r = math.exp(-SUB / max(1.0, sr * p.limiter_release_ms / 1000.0))
        self.ceiling = 10 ** (p.limiter_ceiling_db / 20.0)

    @property
    def latency(self) -> int:
        return self.look

    @staticmethod
    def _ramp(prev: float, gains: np.ndarray) -> np.ndarray:
        """Per-sample gain: linear ramp from previous sub-block gain to each new one."""
        starts = np.concatenate(([prev], gains[:-1]))
        t = (np.arange(SUB, dtype=np.float32) + 1.0) / SUB
        return (starts[:, None] + (gains - starts)[:, None] * t[None, :]).reshape(-1).astype(np.float32)

    def process(self, x: np.ndarray) -> np.ndarray:
        p = self.p
        x = x * np.float32(p.input_gain)
        x, self.hpf_zi = sosfilt(self.hpf, x, zi=self.hpf_zi)
        x = x.astype(np.float32)
        n_sub = len(x) // SUB
        subs = x.reshape(n_sub, SUB)
        ms = np.mean(subs.astype(np.float64) ** 2, axis=1)

        # RMS over ~20 ms (moving average of sub-block powers, causal)
        hist = np.concatenate((self.rms_hist, ms))
        w = len(self.rms_hist)
        csum = np.concatenate(([0.0], np.cumsum(hist)))
        rms = np.sqrt((csum[w + 1 :] - csum[1 : n_sub + 1]) / w + EPS)
        self.rms_hist = hist[-w:]
        lvl_db = 20.0 * np.log10(rms + EPS)

        if p.gate:
            g = np.empty(n_sub, dtype=np.float64)
            open_, gg = self.gate_open, self.gate_gain
            sm = self.gate_smooth
            for i, edb in enumerate(lvl_db):
                if open_:
                    if edb < p.gate_close_db:
                        open_ = False
                elif edb > p.gate_open_db:
                    open_ = True
                # downward expander below the open threshold while closed (max 30 dB)
                target_db = 0.0 if open_ else max(-30.0, -max(0.0, p.gate_open_db - edb) * (p.gate_ratio - 1.0))
                target = 10 ** (target_db / 20.0)
                gg = sm * gg + (1.0 - sm) * target
                g[i] = gg
            self.gate_open, self.gate_gain = open_, gg
            x = x * self._ramp(self.prev_gate_lin, g)
            self.prev_gate_lin = float(g[-1])
            lvl_db = lvl_db + 20.0 * np.log10(np.maximum(g, 1e-6))

        # compressor (soft knee, gain computed at control rate)
        over = lvl_db - p.comp_thresh_db
        knee = p.comp_knee_db
        slope = 1.0 - 1.0 / p.comp_ratio
        gd = np.where(
            over <= -knee / 2,
            0.0,
            np.where(over >= knee / 2, slope * over, slope * ((over + knee / 2) / knee) ** 2 * knee / 2),
        )
        target = -gd
        sm_db = np.empty(n_sub, dtype=np.float64)
        prev = self.comp_gain_db
        ca, cr = self.comp_a, self.comp_r
        for i, gdb in enumerate(target):
            if gdb < prev:
                prev = ca * prev + (1.0 - ca) * gdb
            else:
                prev = cr * prev + (1.0 - cr) * gdb
            sm_db[i] = prev
        self.comp_gain_db = prev
        comp_lin = 10 ** ((sm_db + p.comp_makeup_db) / 20.0)
        x = x * self._ramp(self.prev_comp_lin, comp_lin)
        self.prev_comp_lin = float(comp_lin[-1])

        if p.sat_drive_db > 0 and p.sat_mix > 0:
            drive = 10 ** (p.sat_drive_db / 20.0)
            x = (1.0 - p.sat_mix) * x + p.sat_mix * np.tanh(drive * x)
        if p.exciter_amount > 0:
            h, self.exc_zi = sosfilt(self.exc, x, zi=self.exc_zi)
            x = x + p.exciter_amount * np.tanh(3.0 * h)
        x = x.astype(np.float32)

        # look-ahead limiter: gain for each sub-block = min over the window ahead
        ext = np.concatenate((self.lim_delay, x))
        peaks_new = np.max(np.abs(x.reshape(n_sub, SUB)), axis=1)
        peaks = np.concatenate((self.lim_peaks, peaks_new))
        L = self.look_subs
        win_peak = peaks[:n_sub].copy()
        for j in range(1, L + 1):
            win_peak = np.maximum(win_peak, peaks[j : j + n_sub])
        targets = np.minimum(1.0, self.ceiling / np.maximum(win_peak, EPS))
        lim = np.empty(n_sub, dtype=np.float64)
        g = self.lim_gain
        lr = self.lim_r
        for i, tg in enumerate(targets):
            g = tg if tg < g else lr * g + (1.0 - lr) * tg
            lim[i] = g
        self.lim_gain = g
        y = ext[: len(x)] * np.repeat(lim.astype(np.float32), SUB)
        self.lim_delay = ext[len(x) :]
        self.lim_peaks = peaks[n_sub:]
        y = y * np.float32(p.output_gain)
        return np.clip(y, -1.0, 1.0).astype(np.float32)


class StreamingChain:
    """Block-in / block-out processor with fixed latency ``self.latency``."""

    def __init__(self, params: ChainParams) -> None:
        self.params = params
        self.spectral = _SpectralStage(params)
        self.dynamics = _Dynamics(params)
        # Output FIFO pre-filled so that every call returns exactly len(input) samples.
        self._prefill = self.spectral.lookahead * HOP + HOP
        self.latency = (N_FFT - HOP) + self._prefill + self.dynamics.latency
        self._in_pending = np.zeros(0, dtype=np.float32)
        self._out_fifo = np.zeros(self._prefill, dtype=np.float32)

    def noise_state(self) -> Optional[dict]:
        return self.spectral.noise_state()

    def adopt_noise_state(self, state: Optional[dict]) -> None:
        """Carry the adaptive noise-floor estimate over from a previous chain (seek / knob change)."""
        self.spectral.adopt_noise_state(state)

    def process(self, x: np.ndarray) -> np.ndarray:
        x = np.asarray(x, dtype=np.float32).reshape(-1)
        n = len(x)
        pending = np.concatenate((self._in_pending, x))
        usable = (len(pending) // HOP) * HOP
        if usable:
            spec = self.spectral.process(pending[:usable])
            if len(spec):
                dyn = self.dynamics.process(spec)
                self._out_fifo = np.concatenate((self._out_fifo, dyn))
        self._in_pending = pending[usable:]
        if len(self._out_fifo) < n:  # should not happen after warm-up; pad defensively
            self._out_fifo = np.concatenate((np.zeros(n - len(self._out_fifo), np.float32), self._out_fifo))
        out = self._out_fifo[:n]
        self._out_fifo = self._out_fifo[n:]
        return out

    def process_offline(self, x: np.ndarray, block: int = 48000) -> np.ndarray:
        """Process a whole signal, compensating latency (output aligned with input)."""
        x = np.asarray(x, dtype=np.float32).reshape(-1)
        total = len(x) + self.latency
        padded = np.concatenate((x, np.zeros(self.latency + block, np.float32)))
        out = np.empty(total, dtype=np.float32)
        pos = 0
        while pos < total:
            n = min(block, total - pos)
            out[pos : pos + n] = self.process(padded[pos : pos + n])
            pos += n
        return out[self.latency : self.latency + len(x)]


def minimum_phase_fir(mag: np.ndarray, taps: int = 256) -> np.ndarray:
    """Minimum-phase FIR with magnitude response *mag* (rfft bins over 0..sr/2).

    Homomorphic method: fold the real cepstrum of log|H| onto positive quefrencies.
    The energy sits at the start of the filter, so the effective delay is a few samples.
    """
    mag = np.maximum(np.asarray(mag, dtype=np.float64), 1e-4)
    n_fft = 2 * (len(mag) - 1)
    cep = np.fft.irfft(np.log(mag), n=n_fft)
    fold = np.zeros(n_fft)
    fold[0] = cep[0]
    fold[1 : n_fft // 2] = 2.0 * cep[1 : n_fft // 2]
    fold[n_fft // 2] = cep[n_fft // 2]
    h = np.fft.irfft(np.exp(np.fft.rfft(fold)), n=n_fft)[:taps]
    fade = max(8, taps // 8)
    h[-fade:] *= np.hanning(2 * fade)[fade:]  # smooth truncation
    return h.astype(np.float32)


class MonitorChain:
    """Near-zero-latency version of the chain for hearing yourself while recording.

    Look-ahead stages (isolation, denoise, de-reverb, de-esser) are left out — they
    need tens of milliseconds of future signal. What remains: the channel EQ as a
    minimum-phase FIR, then the same gate / compressor / colour / limiter as the
    full chain (limiter look-ahead 32 samples), then zero-latency plug-ins.
    Block length must be a multiple of 32 samples.
    """

    def __init__(self, params: ChainParams, plugins: Optional[list] = None) -> None:
        from scipy.signal import lfilter  # noqa: F401  (import cost paid here, not in the callback)

        self.params = params
        self.fir: Optional[np.ndarray] = None
        self.fir_zi: Optional[np.ndarray] = None
        if params.match_h is not None and len(params.match_h) > 1:
            mag = np.abs(_resample_bins(np.asarray(params.match_h), N_BINS))
            self.fir = minimum_phase_fir(mag)
            self.fir_zi = np.zeros(len(self.fir) - 1, dtype=np.float64)
        import dataclasses

        # the shortest possible limiter look-ahead: one control sub-block (32 samples)
        self.dynamics = _Dynamics(dataclasses.replace(params, limiter_lookahead_ms=0.5))
        self.plugins = [p for p in (plugins or []) if int(getattr(p, "latency", 0)) == 0]
        self.skipped_plugins = [p for p in (plugins or []) if int(getattr(p, "latency", 0)) != 0]
        self.latency = self.dynamics.latency

    def process(self, x: np.ndarray) -> np.ndarray:
        from scipy.signal import lfilter

        x = np.asarray(x, dtype=np.float32).reshape(-1)
        if self.fir is not None:
            y, self.fir_zi = lfilter(self.fir, [1.0], x, zi=self.fir_zi)
            x = y.astype(np.float32)
        x = self.dynamics.process(x)
        for plugin in self.plugins:
            x = plugin.process(x)
        return x


__all__ = ["ChainParams", "StreamingChain", "MonitorChain", "minimum_phase_fir", "N_FFT", "HOP", "N_BINS"]
