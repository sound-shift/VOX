"""Timeline data model for VOX.

Take audio is a float32 numpy array treated as immutable (often a read-only
memory map of the take file). Edits always create new arrays, so undo
snapshots and the audio engine can share arrays without copying.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

import numpy as np

from app.plugins.host import PluginSlot

TRACK_AUDIO = "audio"
TRACK_GUIDE = "guide"  # Picture Lock / reference audio: never processed, not exported


def as_audio(data: Sequence[float] | np.ndarray | None) -> np.ndarray:
    if data is None:
        return np.zeros(0, dtype=np.float32)
    if isinstance(data, np.ndarray) and data.dtype == np.float32 and data.ndim == 1:
        return data  # keep identity (and memmap backing): arrays are shared, never copied
    return np.asarray(data, dtype=np.float32).reshape(-1)


@dataclass
class Marker:
    id: int
    position: float
    name: str


@dataclass
class Take:
    id: int
    clip_id: int
    index: int
    data: np.ndarray
    start: float
    end: float
    active: bool = False
    source: Optional[str] = None  # absolute path of the file holding exactly ``data``
    lufs: Optional[float] = None  # cached integrated loudness of ``data``

    def __post_init__(self) -> None:
        self.data = as_audio(self.data)

    def duration(self) -> float:
        return float(self.end - self.start)

    def has_audio(self) -> bool:
        return self.data is not None and len(self.data) > 0


@dataclass
class Clip:
    id: int
    track_id: int
    start: float
    end: float
    takes: List[Take] = field(default_factory=list)

    def duration(self) -> float:
        return float(self.end - self.start)

    def active_take(self) -> Optional[Take]:
        for take in self.takes:
            if take.active:
                return take
        return None

    def set_active_take(self, take_id: int) -> None:
        for take in self.takes:
            take.active = take.id == take_id


@dataclass
class Track:
    id: int
    name: str
    color: str
    clips: List[Clip] = field(default_factory=list)
    armed: bool = False
    monitor_processed: bool = False
    muted: bool = False
    solo: bool = False
    volume_db: float = 0.0
    kind: str = TRACK_AUDIO
    plugins: List[PluginSlot] = field(default_factory=list)  # VST3 inserts, post channel strip

    @property
    def is_guide(self) -> bool:
        return self.kind == TRACK_GUIDE


class Timeline:
    def __init__(self, sample_rate: int = 48000) -> None:
        self.sample_rate = sample_rate
        self.tracks: Dict[int, Track] = {}
        self.markers: Dict[int, Marker] = {}
        self._next_track_id = 1
        self._next_clip_id = 1
        self._next_take_id = 1
        self._next_marker_id = 1

    # tracks
    def add_track(self, name: str, color: str, kind: str = TRACK_AUDIO) -> Track:
        track = Track(id=self._next_track_id, name=name, color=color, kind=kind)
        self.tracks[track.id] = track
        self._next_track_id += 1
        return track

    def arm_track(self, track_id: int, armed: bool = True) -> None:
        self.tracks[track_id].armed = armed

    def get_track(self, track_id: int) -> Track:
        return self.tracks[track_id]

    def audible_tracks(self) -> List[Track]:
        any_solo = any(t.solo for t in self.tracks.values())
        return [t for t in self.tracks.values() if not t.muted and (t.solo or not any_solo)]

    def end_time(self) -> float:
        end = 0.0
        for track in self.tracks.values():
            for clip in track.clips:
                end = max(end, clip.end)
        return end

    # clips and takes
    def add_clip(self, track_id: int, start: float, end: float) -> Clip:
        clip = Clip(id=self._next_clip_id, track_id=track_id, start=start, end=end)
        self._next_clip_id += 1
        self.tracks[track_id].clips.append(clip)
        return clip

    def add_take(
        self,
        clip: Clip,
        data: Sequence[float] | np.ndarray,
        start: float,
        end: float,
        active: bool = True,
        *,
        source: Optional[str] = None,
        lufs: Optional[float] = None,
    ) -> Take:
        take = Take(
            id=self._next_take_id,
            clip_id=clip.id,
            index=len(clip.takes) + 1,
            data=as_audio(data),
            start=start,
            end=end,
            active=active,
            source=source,
            lufs=lufs,
        )
        self._next_take_id += 1
        clip.takes.append(take)
        if active:
            clip.set_active_take(take.id)
        return take

    def remove_clip(self, clip_id: int) -> bool:
        for track in self.tracks.values():
            for clip in list(track.clips):
                if clip.id == clip_id:
                    track.clips.remove(clip)
                    return True
        return False

    def blade(self, clip_id: int, position: float) -> Clip:
        sr = self.sample_rate
        for track in self.tracks.values():
            for clip in track.clips:
                if clip.id != clip_id:
                    continue
                if not (clip.start < position < clip.end):
                    raise ValueError("Split position must be within clip bounds")
                split_index = int(round((position - clip.start) * sr))
                new_clip = Clip(id=self._next_clip_id, track_id=clip.track_id, start=position, end=clip.end)
                self._next_clip_id += 1
                clip.end = position
                left_takes: List[Take] = []
                for take in clip.takes:
                    idx = min(split_index, len(take.data))
                    left = Take(
                        id=take.id,
                        clip_id=clip.id,
                        index=take.index,
                        data=take.data[:idx],
                        start=take.start,
                        end=min(position, take.end),
                        active=take.active,
                        lufs=take.lufs,
                    )
                    right = Take(
                        id=self._next_take_id,
                        clip_id=new_clip.id,
                        index=take.index,
                        data=take.data[idx:],
                        start=max(position, take.start),
                        end=take.end,
                        active=take.active,
                        lufs=take.lufs,
                    )
                    self._next_take_id += 1
                    left_takes.append(left)
                    new_clip.takes.append(right)
                clip.takes = left_takes
                track.clips.append(new_clip)
                return new_clip
        raise KeyError(f"Clip {clip_id} not found")

    # markers
    def add_marker(self, position: float, name: str) -> Marker:
        marker = Marker(id=self._next_marker_id, position=position, name=name)
        self.markers[marker.id] = marker
        self._next_marker_id += 1
        return marker

    def move_marker(self, marker_id: int, new_position: float) -> None:
        self.markers[marker_id].position = new_position

    def remove_marker(self, marker_id: int) -> None:
        self.markers.pop(marker_id, None)

    def cycle_active_take(self, clip_id: int, direction: int = 1) -> Optional[int]:
        clip = self.find_clip(clip_id)
        if clip is None or not clip.takes:
            return None
        take_ids = [take.id for take in clip.takes]
        active = clip.active_take()
        if active is None:
            clip.set_active_take(take_ids[0])
            return take_ids[0]
        idx = take_ids.index(active.id)
        next_id = take_ids[(idx + direction) % len(take_ids)]
        clip.set_active_take(next_id)
        return next_id

    def set_active_take(self, clip_id: int, take_id: int) -> bool:
        clip = self.find_clip(clip_id)
        if clip is None or not any(t.id == take_id for t in clip.takes):
            return False
        clip.set_active_take(take_id)
        return True

    def find_clip(self, clip_id: int) -> Optional[Clip]:
        for track in self.tracks.values():
            for clip in track.clips:
                if clip.id == clip_id:
                    return clip
        return None


__all__ = ["Timeline", "Track", "Clip", "Take", "Marker", "as_audio", "TRACK_AUDIO", "TRACK_GUIDE"]
