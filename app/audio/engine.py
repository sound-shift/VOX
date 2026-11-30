"""Take committing (record / punch-in), pre-roll cues and the transport position.

Live audio I/O lives in ``app.audio.device_engine``; this module is pure logic
so it can be tested without a sound card.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, List, Optional

import numpy as np

from app.timeline.model import Clip, Timeline, as_audio

BEEP_FREQ = 1000.0
BEEP_DURATION = 0.1
GO_SILENCE = 0.15
TARGET_SR = 48000
PUNCH_XFADE_SEC = 0.010


@dataclass
class PreRollCue:
    name: str
    data: np.ndarray


def generate_beep(sr: int, freq: float = BEEP_FREQ, duration: float = BEEP_DURATION, level: float = 0.3) -> np.ndarray:
    n = int(sr * duration)
    t = np.arange(n) / sr
    env = np.minimum(1.0, np.minimum(t, duration - t) / 0.004)  # 4 ms fades, no clicks
    return (level * np.sin(2 * np.pi * freq * t) * env).astype(np.float32)


def preroll_sequence(sr: int = TARGET_SR) -> Iterable[PreRollCue]:
    beep = generate_beep(sr)
    silence = np.zeros(int(sr * GO_SILENCE), dtype=np.float32)
    for idx in range(1, 4):
        yield PreRollCue(name=f"beep_{idx}", data=beep.copy())
        yield PreRollCue(name=f"pause_{idx}", data=silence.copy())
    yield PreRollCue(name="go", data=generate_beep(sr, freq=1500.0, duration=0.2))


def countdown_beeps(record_start_sec: float, preroll_sec: float) -> List[tuple[float, float]]:
    """ADR-style count-in: one beep per second before the record point (up to 3: at -3, -2, -1 s).

    Returns [(time_sec, freq)]; the last beep is higher so the talent knows the next second is "go".
    """
    count = int(min(3, math.floor(preroll_sec + 1e-6)))
    beeps = []
    for k in range(count, 0, -1):
        beeps.append((record_start_sec - k, 1500.0 if k == 1 else 1000.0))
    return beeps


@dataclass
class RecordedTake:
    clip: Clip
    data: np.ndarray
    file_path: Optional[Path]


def _xfade_splice(base: np.ndarray, insert: np.ndarray, at: int, sr: int) -> np.ndarray:
    """Return base with insert placed at sample *at* (base extended if needed), 10 ms crossfades."""
    end = at + len(insert)
    length = max(len(base), end)
    out = np.zeros(length, dtype=np.float32)
    out[: len(base)] = base
    xf = int(PUNCH_XFADE_SEC * sr)
    seg = insert.astype(np.float32, copy=True)
    # fade-in edge
    n_in = min(xf, len(seg), max(0, len(base) - at))
    if n_in > 0:
        ramp = np.linspace(0.0, 1.0, n_in, dtype=np.float32)
        seg[:n_in] = seg[:n_in] * ramp + out[at : at + n_in] * (1.0 - ramp)
    # fade-out edge (only if original material continues after the punch)
    n_out = min(xf, len(seg), max(0, len(base) - end))
    if n_out > 0:
        ramp = np.linspace(1.0, 0.0, n_out, dtype=np.float32)
        seg[-n_out:] = seg[-n_out:] * ramp + out[end - n_out : end] * (1.0 - ramp)
    out[at:end] = seg
    return out


class Recorder:
    """Commits captured audio into the timeline (new clip, or a new comp take over an existing clip)."""

    def __init__(self, timeline: Timeline, sr: int = TARGET_SR) -> None:
        self.timeline = timeline
        self.sample_rate = sr
        self.monitor_processed = False
        self.bypass_processing = False

    def commit(
        self,
        track_id: int,
        start_sec: float,
        data: np.ndarray,
        *,
        source: Optional[str] = None,
        lufs: Optional[float] = None,
    ) -> RecordedTake:
        """Place recorded *data* at *start_sec* on the track.

        If recording starts inside an existing clip, the result becomes a new
        take of that clip (original material kept around the punch, crossfaded),
        so earlier takes stay available in the take lanes.
        """
        sr = self.sample_rate
        data = as_audio(data)
        start_sec = max(0.0, start_sec)
        track = self.timeline.get_track(track_id)
        duration = len(data) / sr

        target: Optional[Clip] = None
        for candidate in track.clips:
            if candidate.start <= start_sec < candidate.end:
                take = candidate.active_take()
                if take is not None and take.has_audio():
                    target = candidate
                    break

        if target is None:
            clip = self.timeline.add_clip(track_id, start=start_sec, end=start_sec + duration)
            self.timeline.add_take(clip, data=data, start=0.0, end=duration, active=True, source=source, lufs=lufs)
            return RecordedTake(clip=clip, data=data, file_path=Path(source) if source else None)

        base = target.active_take().data
        at = int(round((start_sec - target.start) * sr))
        merged = _xfade_splice(np.asarray(base), data, at, sr)
        merged.setflags(write=False)
        clip_duration = len(merged) / sr
        target.end = max(target.end, target.start + clip_duration)
        self.timeline.add_take(target, data=merged, start=0.0, end=clip_duration, active=True)
        return RecordedTake(clip=target, data=merged, file_path=None)

    # ----------------------------------------------------------------- offline / test helpers
    def record(
        self,
        track_id: int,
        duration: float,
        source: Optional[Callable[[int], np.ndarray]] = None,
        *,
        prefer_live: bool = False,
        start_sec: Optional[float] = None,
    ) -> RecordedTake:
        """Synthetic/offline capture (live capture goes through ``AudioEngine``)."""
        track = self.timeline.get_track(track_id)
        if not track.armed:
            raise RuntimeError("Track must be armed before recording")
        n = int(self.sample_rate * duration)
        data = as_audio(source(n)) if source is not None else self._simulate_voice(n)
        if start_sec is None:
            start_sec = max((c.end for c in track.clips), default=0.0)
        return self.commit(track_id, start_sec, data)

    def punch_record(
        self,
        track_id: int,
        punch_in: float,
        punch_out: float,
        *,
        prefer_live: bool = False,
        source: Optional[Callable[[int], np.ndarray]] = None,
    ) -> RecordedTake:
        track = self.timeline.get_track(track_id)
        if not track.armed:
            raise RuntimeError("Track must be armed before recording")
        duration = punch_out - punch_in
        if duration < 0.05:
            raise RuntimeError("Punch region too short (need ≥ 0.05 s)")
        n = int(round(duration * self.sample_rate))
        data = as_audio(source(n)) if source is not None else self._simulate_voice(n)
        return self.commit(track_id, punch_in, data)

    def _simulate_voice(self, samples: int) -> np.ndarray:
        t = np.arange(samples) / self.sample_rate
        rng = np.random.default_rng()
        out = 0.1 * np.sin(2 * np.pi * 220.0 * t) + 0.02 * np.sin(2 * np.pi * 3.0 * t)
        out += 0.01 * (rng.random(samples) * 2.0 - 1.0)
        return out.astype(np.float32)

    def transport_end(self) -> float:
        return self.timeline.end_time()


class Transport:
    """Logical playhead (seconds). The audio engine drives it while running."""

    def __init__(self, timeline: Timeline, sr: int = TARGET_SR) -> None:
        self.timeline = timeline
        self.sample_rate = sr
        self.playing = False
        self.position = 0.0

    def play(self) -> None:
        self.playing = True

    def pause(self) -> None:
        self.playing = False

    def toggle(self) -> None:
        self.playing = not self.playing

    def locate(self, position: float) -> None:
        self.position = max(0.0, position)


def write_wav_mono(path: Path, data, sr: int = TARGET_SR) -> None:
    import soundfile as sf

    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path.as_posix(), np.asarray(data, dtype=np.float32), sr, subtype="PCM_24")


__all__ = [
    "Recorder",
    "Transport",
    "preroll_sequence",
    "countdown_beeps",
    "generate_beep",
    "RecordedTake",
    "write_wav_mono",
    "TARGET_SR",
]
