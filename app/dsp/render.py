"""Timeline mixing — shared by live playback (block by block) and offline export.

``MixSnapshot`` is an immutable view of the timeline (arrays are shared, never
copied) so the audio thread can render while the UI keeps editing.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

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
    plugins: List[Any] = field(default_factory=list)  # LivePlugin-like: .process(x), .latency, .reset()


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
    plugins_for: Optional[Callable[[Any], List[Any]]] = None,
) -> MixSnapshot:
    """Build a mix snapshot. ``chain_params_for(track_id)`` returns params or None (dry).

    ``plugins_for(track)`` returns the processing objects for the track's enabled inserts.
    """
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
                plugins=list(plugins_for(track)) if (plugins_for is not None and not bypass) else [],
            )
        )
    return MixSnapshot(sr=sr, tracks=views, end_sample=end_sample)


def _same_params(a: Optional[ChainParams], b: Optional[ChainParams]) -> bool:
    if a is b:
        return True
    if a is None or b is None:
        return False
    for f in dataclasses.fields(a):
        x, y = getattr(a, f.name), getattr(b, f.name)
        if isinstance(x, np.ndarray) or isinstance(y, np.ndarray):
            if x is y:
                continue
            if x is None or y is None or np.shape(x) != np.shape(y) or not np.array_equal(x, y):
                return False
        elif x != y:
            return False
    return True


class _TrackProc:
    """Channel strip chain + plugin inserts of one track, with total latency."""

    def __init__(self, track: TrackView, noise_state: Optional[dict]) -> None:
        self.params = track.chain_params if track.processed else None
        self.chain: Optional[StreamingChain] = None
        if self.params is not None:
            self.chain = StreamingChain(self.params)
            self.chain.adopt_noise_state(noise_state)
        self.plugins = list(track.plugins)
        self.plugin_ids = [id(p) for p in self.plugins]
        self.latency = (self.chain.latency if self.chain else 0) + sum(int(getattr(p, "latency", 0)) for p in self.plugins)

    def process(self, x: np.ndarray) -> np.ndarray:
        if self.chain is not None:
            x = self.chain.process(x)
        for plugin in self.plugins:
            x = plugin.process(x)
        return x

    def noise_state(self) -> Optional[dict]:
        return self.chain.noise_state() if self.chain is not None else None


class BlockRenderer:
    """Renders consecutive blocks of the mix starting at an arbitrary position.

    Processed tracks are fed ``latency`` samples ahead (chain + plugins) so all
    tracks stay sample-aligned. After a seek the chain is primed with a short
    run-up so adaptive stages (noise tracking, de-reverb) start settled.
    """

    PRIME_SEC = 0.3
    # adaptive noise-floor estimates survive seeks, knob changes and transport restarts
    _noise_states: Dict[int, dict] = {}

    def __init__(self, snapshot: MixSnapshot, start_sample: int, prime_sec: float = PRIME_SEC) -> None:
        self.snapshot = snapshot
        self.pos = start_sample
        self.prime_sec = prime_sec
        self._procs: Dict[int, _TrackProc] = {}
        self._reset_procs(full=True)

    @staticmethod
    def _needs_proc(track: TrackView) -> bool:
        return track.audible and ((track.processed and track.chain_params is not None) or bool(track.plugins))

    def _save_noise(self, track_id: int, proc: _TrackProc) -> None:
        state = proc.noise_state()
        if state is not None:
            BlockRenderer._noise_states[track_id] = state

    def _reset_procs(self, full: bool) -> None:
        """(Re)build per-track processors. Unless *full*, unchanged ones keep running seamlessly."""
        old = self._procs
        self._procs = {}
        for track in self.snapshot.tracks:
            if not self._needs_proc(track):
                continue
            prev = old.pop(track.id, None)
            if (
                not full
                and prev is not None
                and _same_params(prev.params, track.chain_params if track.processed else None)
                and prev.plugin_ids == [id(p) for p in track.plugins]
            ):
                self._procs[track.id] = prev
                continue
            if prev is not None:
                self._save_noise(track.id, prev)
            if full or prev is None:
                for plugin in track.plugins:
                    reset = getattr(plugin, "reset", None)
                    if reset is not None:
                        reset()
            proc = _TrackProc(track, BlockRenderer._noise_states.get(track.id))
            prime = int(self.prime_sec * self.snapshot.sr)
            # feed [pos - prime, pos + latency): output discarded, processor now ready for pos
            run_up = self.snapshot.raw(track, self.pos - prime, prime + proc.latency)
            step = 8192
            for i in range(0, len(run_up), step):
                proc.process(run_up[i : i + step])
            self._procs[track.id] = proc
        for track_id, proc in old.items():
            self._save_noise(track_id, proc)

    def seek(self, start_sample: int) -> None:
        self.pos = start_sample
        self._reset_procs(full=True)

    def replace_snapshot(self, snapshot: MixSnapshot) -> None:
        """Swap in a new timeline/params snapshot at the current position."""
        self.snapshot = snapshot
        self._reset_procs(full=False)

    def render(self, n: int) -> np.ndarray:
        out = np.zeros(n, dtype=np.float32)
        for track in self.snapshot.tracks:
            if not track.audible:
                continue
            proc = self._procs.get(track.id)
            if proc is not None:
                block = proc.process(self.snapshot.raw(track, self.pos + proc.latency, n))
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
