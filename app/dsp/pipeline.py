"""Processing settings -> streaming chain parameters; offline helpers built on the same chain."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional, Sequence

import numpy as np

from app.dsp import loudness
from app.dsp.noise_profile import NoiseProfile
from app.dsp.presets import VoicePreset, get_preset
from app.dsp.realtime import ChainParams, StreamingChain
from app.legacy.unify.core import compute_match_filter

WORKING_LUFS = -23.0
MATCH_NFFT = 4096


@dataclass
class ProcessingOptions:
    preset_key: str = "male_low"
    reference_path: Optional[Path] = None
    match_weight: float = 1.0
    tilt_db_per_oct: Optional[float] = None
    isolation_amount: float = 0.0
    denoise_reduction_db: float = 12.0
    denoise_floor_db: float = -36.0
    denoise_sensitivity: float = 0.5
    noise_profile: Optional[NoiseProfile] = None
    use_noise_profile: bool = True
    dereverb_amount: float = 0.35
    gate_enable: bool = False
    bypass: bool = False
    use_ml_isolation: bool = False  # Demucs is an offline action now; kept for settings compatibility
    target_lufs: float = WORKING_LUFS


@dataclass
class ProcessResult:
    processed: np.ndarray
    report: loudness.LoudnessReport
    metadata: Dict[str, float]


# ----------------------------------------------------------------- spectra cache
_SPECTRUM_CACHE: Dict[tuple, np.ndarray] = {}


def average_spectrum(x: np.ndarray, n_fft: int = MATCH_NFFT, max_frames: int = 400) -> np.ndarray:
    """Average magnitude spectrum from up to *max_frames* evenly spread frames (fast on long takes)."""
    x = np.asarray(x, dtype=np.float32)
    if len(x) < n_fft:
        x = np.pad(x, (0, n_fft - len(x)))
    n_avail = (len(x) - n_fft) // (n_fft // 4) + 1
    count = min(max_frames, n_avail)
    starts = np.linspace(0, len(x) - n_fft, count).astype(np.int64)
    frames = x[starts[:, None] + np.arange(n_fft)[None, :]] * np.hanning(n_fft)[None, :].astype(np.float32)
    mag = np.abs(np.fft.rfft(frames, axis=1))
    return mag.mean(axis=0) + 1e-12


def cached_take_spectrum(data: np.ndarray) -> np.ndarray:
    key = (id(data), len(data))
    spec = _SPECTRUM_CACHE.get(key)
    if spec is None:
        spec = average_spectrum(data)
        if len(_SPECTRUM_CACHE) > 256:
            _SPECTRUM_CACHE.clear()
        _SPECTRUM_CACHE[key] = spec
    return spec


_REF_CACHE: Dict[tuple, np.ndarray] = {}


def reference_spectrum(path: Path, sr: int) -> Optional[np.ndarray]:
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime, stat.st_size, sr)
    if key not in _REF_CACHE:
        from app.audio.media_io import read_audio_mono

        data, _ = read_audio_mono(path, sr)
        _REF_CACHE.clear()
        _REF_CACHE[key] = average_spectrum(data)
    return _REF_CACHE[key]


def match_filter(cur_spec: np.ndarray, ref_spec: np.ndarray, sr: int, preset: VoicePreset, opts: ProcessingOptions) -> np.ndarray:
    tilt = opts.tilt_db_per_oct if opts.tilt_db_per_oct is not None else preset.tilt_db_per_oct
    return compute_match_filter(
        ref_spec,
        cur_spec,
        sr,
        MATCH_NFFT,
        max_gain_db=6.0,
        weight=float(np.clip(opts.match_weight, 0.0, 1.0)),
        bass_guard_hz=preset.low_guard_hz,
        bass_guard_max_boost_db=max(0.5, preset.low_shelf_gain_db + 1.0),
        tilt_db_per_oct=tilt,
    )


# ----------------------------------------------------------------- params
def build_chain_params(
    opts: ProcessingOptions,
    sr: int,
    *,
    input_gain: float = 1.0,
    material_spectrum: Optional[np.ndarray] = None,
) -> ChainParams:
    preset = get_preset(opts.preset_key)
    profile = None
    if opts.noise_profile is not None and opts.use_noise_profile and opts.noise_profile.sr == sr:
        profile = np.asarray(opts.noise_profile.magnitude, dtype=np.float32)
    match_h = None
    if opts.reference_path and opts.match_weight > 0.01 and material_spectrum is not None:
        ref = reference_spectrum(Path(opts.reference_path), sr)
        if ref is not None:
            try:
                match_h = match_filter(material_spectrum, ref, sr, preset, opts)
            except Exception:
                match_h = None
    return ChainParams(
        sr=sr,
        input_gain=float(input_gain),
        isolation=float(np.clip(opts.isolation_amount, 0.0, 1.0)),
        noise_profile=profile,
        denoise_db=float(opts.denoise_reduction_db),
        denoise_floor_db=float(opts.denoise_floor_db),
        denoise_sensitivity=float(opts.denoise_sensitivity),
        adaptive_denoise=True,
        dereverb=float(np.clip(opts.dereverb_amount, 0.0, 1.0)),
        match_h=match_h,
        deess_db=4.0 if preset.deesser_range else 2.0,
        gate=bool(opts.gate_enable),
        sat_drive_db=2.0,
        sat_mix=0.15,
        exciter_amount=0.08,
        limiter_ceiling_db=-1.0,
    )


def combined_loudness(takes_lufs: Sequence[tuple[float, float]]) -> Optional[float]:
    """Energy-average of (lufs, duration) pairs."""
    num = 0.0
    den = 0.0
    for lufs, dur in takes_lufs:
        if lufs is None or not np.isfinite(lufs) or dur <= 0:
            continue
        num += dur * 10 ** (lufs / 10.0)
        den += dur
    if den <= 0 or num <= 0:
        return None
    return float(10.0 * np.log10(num / den))


def gain_for_loudness(lufs: Optional[float], target: float = WORKING_LUFS) -> float:
    if lufs is None or not np.isfinite(lufs):
        return 1.0
    return float(np.clip(10 ** ((target - lufs) / 20.0), 0.01, 100.0))


# ----------------------------------------------------------------- offline single-signal processing
def process_take(signal: Sequence[float] | np.ndarray, sr: int, opts: ProcessingOptions) -> ProcessResult:
    x = np.asarray(signal, dtype=np.float32).reshape(-1)
    if opts.bypass or x.size == 0:
        normalized, report = loudness.normalize(x, sr, opts.target_lufs)
        return ProcessResult(processed=normalized, report=report, metadata={"bypass": 1.0})
    if sr != 48000:
        from app.legacy.unify.core import to_sr_mono

        x, sr = to_sr_mono(x, sr, 48000)

    gain = gain_for_loudness(loudness.estimate_loudness(x, sr))
    params = build_chain_params(opts, sr, input_gain=gain, material_spectrum=average_spectrum(x))
    y = StreamingChain(params).process_offline(x)
    processed, report = loudness.normalize(y, sr, opts.target_lufs)
    preset = get_preset(opts.preset_key)
    metadata = {
        "preset": preset.name,
        "match_weight": opts.match_weight if params.match_h is not None else 0.0,
        "isolation": params.isolation,
        "dereverb": params.dereverb,
        "denoise_db": params.denoise_db,
        "noise_profile": 1.0 if params.noise_profile is not None else 0.0,
    }
    return ProcessResult(processed=processed, report=report, metadata=metadata)


__all__ = [
    "ProcessingOptions",
    "ProcessResult",
    "process_take",
    "build_chain_params",
    "average_spectrum",
    "cached_take_spectrum",
    "combined_loudness",
    "gain_for_loudness",
    "WORKING_LUFS",
]
