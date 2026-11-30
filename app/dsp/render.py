"""Timeline mixing — shared by live playback (block by block) and offline export.

``MixSnapshot`` is an immutable view of the timeline (arrays are shared, never
copied) so the audio thread can render while the UI keeps editing.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

from app.dsp.realtime import ChainParams, StreamingChain
from app.timeline.model import Timeline


@dataclass(frozen=True)
class ClipView:
    start: int  # timeline sample
    end: int
    data: np.ndarray


@dataclass
class TrackView:
    id: int
    clips: List[ClipView]
    gain: float
    audible: bool
    processed: bool  # run through the chain
    is_guide: bool
    chain_params: Optional[ChainParams] = None


@dataclass
class MixSnapshot:
    sr: int
    tracks: List[TrackView]
    end_sample: int = 0

    def raw(self, track: TrackView, start: int, n: int) -> np.ndarray:
        out = np.zeros(n, dtype=np.float32)
        end = start + n
        for clip in track.clips:
            if clip.end <= start or clip.start >= end:
                continue
            a = max(start, clip.start)
            b = min(end, clip.end, clip.start + len(clip.data))
            if b <= a:
                continue
            out[a - start : b - start] += clip.data[a - clip.start : b - clip.start]
        return out


def snapshot_timeline(
    timeline: Timeline,
    chain_params_for: Callable[[int], Optional[ChainParams]],
    *,
    bypass: bool = False,
    for_export: bool = False,
) -> MixSnapshot:
    """Build a mix snapshot. ``chain_params_for(track_id)`` returns params or None (dry)."""
    sr = timeline.sample_rate
    audible_ids = {t.id for t in timeline.audible_tracks()}
    views: List[TrackView] = []
    end_sample = 0
    for track in timeline.tracks.values():
        clips: List[ClipView] = []
        for clip in track.clips:
            take = clip.active_take()
            if take is None or not take.has_audio():
                continue
            s = int(round(clip.start * sr))
            e = int(round(clip.end * sr))
            clips.append(ClipView(start=s, end=e, data=take.data))
            end_sample = max(end_sample, e)
        if for_export:
            processed = not track.is_guide and not bypass
        else:
            processed = track.monitor_processed and not track.is_guide and not bypass
        params = chain_params_for(track.id) if processed else None
        views.append(
            TrackView(
                id=track.id,
                clips=clips,
                gain=float(10 ** (track.volume_db / 20.0)),
                audible=track.id in audible_ids,
                processed=params is not None,
                is_guide=track.is_guide,
                chain_params=params,
            )
        )
    return MixSnapshot(sr=sr, tracks=views, end_sample=end_sample)


class BlockRenderer:
    """Renders consecutive blocks of the mix starting at an arbitrary position.

    Processed tracks are fed ``chain.latency`` samples ahead so all tracks stay
    sample-aligned. After a seek the chain is primed with a short run-up so
    adaptive stages (noise tracking, de-reverb) start settled.
    """

    PRIME_SEC = 0.3
    # adaptive noise-floor estimates survive seeks, knob changes and transport restarts
    _noise_states: Dict[int, dict] = {}

    def __init__(self, snapshot: MixSnapshot, start_sample: int, prime_sec: float = PRIME_SEC) -> None:
        self.snapshot = snapshot
        self.pos = start_sample
        self.prime_sec = prime_sec
        self._chains: Dict[int, StreamingChain] = {}
        self._reset_chains()

    def _reset_chains(self) -> None:
        for track_id, old in self._chains.items():
            state = old.noise_state()
            if state is not None:
                BlockRenderer._noise_states[track_id] = state
        self._chains.clear()
        sr = self.snapshot.sr
        for track in self.snapshot.tracks:
            if not (track.processed and track.audible and track.chain_params is not None):
                continue
            chain = StreamingChain(track.chain_params)
            chain.adopt_noise_state(BlockRenderer._noise_states.get(track.id))
            prime = int(self.prime_sec * sr)
            run_up_start = self.pos - prime
            # feed [pos - prime, pos + latency): output discarded, chain now ready for pos
            chain.process(self.snapshot.raw(track, run_up_start, prime + chain.latency))
            self._chains[track.id] = chain

    def seek(self, start_sample: int) -> None:
        self.pos = start_sample
        self._reset_chains()

    def replace_snapshot(self, snapshot: MixSnapshot) -> None:
        """Swap in a new timeline/params snapshot at the current position."""
        self.snapshot = snapshot
        self._reset_chains()

    def render(self, n: int) -> np.ndarray:
        out = np.zeros(n, dtype=np.float32)
        for track in self.snapshot.tracks:
            if not track.audible:
                continue
            chain = self._chains.get(track.id)
            if chain is not None:
                block = chain.process(self.snapshot.raw(track, self.pos + chain.latency, n))
            else:
                block = self.snapshot.raw(track, self.pos, n)
            if track.gain != 1.0:
                block = block * np.float32(track.gain)
            out += block
        self.pos += n
        return out


def render_offline(
    snapshot: MixSnapshot,
    start_sample: int,
    end_sample: int,
    *,
    block: int = 48000,
    progress: Optional[Callable[[float], None]] = None,
    cancelled: Optional[Callable[[], bool]] = None,
) -> np.ndarray:
    """Render [start, end) of the mix with the same chains used for monitoring."""
    total = max(0, end_sample - start_sample)
    out = np.zeros(total, dtype=np.float32)
    renderer = BlockRenderer(snapshot, start_sample, prime_sec=2.0)  # offline: settle adaptive stages fully
    pos = 0
    while pos < total:
        if cancelled is not None and cancelled():
            raise InterruptedError("Render cancelled")
        n = min(block, total - pos)
        out[pos : pos + n] = renderer.render(n)
        pos += n
        if progress is not None:
            progress(pos / total)
    return out


__all__ = ["MixSnapshot", "TrackView", "ClipView", "snapshot_timeline", "BlockRenderer", "render_offline"]
