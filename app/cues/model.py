"""Cue list (ADR / dubbing script): one entry per line the actor has to record."""
from __future__ import annotations

import re
import uuid
from dataclasses import asdict, dataclass, field
from typing import Iterable, List, Optional

STATUS_TODO = "todo"
STATUS_RECORDED = "recorded"
STATUS_APPROVED = "approved"
STATUSES = (STATUS_TODO, STATUS_RECORDED, STATUS_APPROVED)

# a calm, distinguishable colour per character (dark UI)
CHARACTER_COLORS = (
    "#5ab0ff", "#ff8a4c", "#3ddc97", "#c38bff", "#ffd166", "#ff6b9a", "#4dd6e0", "#a3e05a",
)


def character_color(name: str) -> str:
    if not name:
        return "#9aa3b2"
    h = 0
    for ch in name.strip().upper():
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    return CHARACTER_COLORS[h % len(CHARACTER_COLORS)]


# --------------------------------------------------------------------------- timecode
_TC_FRAMES = re.compile(r"^\s*(\d{1,2})[:;.](\d{2})[:;.](\d{2})[:;.](\d{1,2})\s*$")
_TC_MS = re.compile(r"^\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?\s*$")


def parse_timecode(text, fps: float = 25.0) -> Optional[float]:
    """'01:02:03:04' (frames), '01:02:03,456' / '01:02:03.456' (SRT/VTT), '02:03.5', '123.4' -> seconds."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    if hasattr(text, "hour") and hasattr(text, "minute"):  # datetime.time from Excel
        return text.hour * 3600 + text.minute * 60 + text.second + getattr(text, "microsecond", 0) / 1e6
    if hasattr(text, "total_seconds"):  # timedelta from Excel
        return float(text.total_seconds())
    s = str(text).strip()
    if not s:
        return None
    m = _TC_FRAMES.match(s)
    if m:
        hh, mm, ss, ff = (int(g) for g in m.groups())
        fps_i = max(1, int(round(fps)))
        if ff >= fps_i:  # frames out of range: probably not a frame count
            return None
        # timecode counts whole frames at the nominal rate (24 for 23.976): real time = frame count / fps
        return ((hh * 3600 + mm * 60 + ss) * fps_i + ff) / float(fps)
    m = _TC_MS.match(s)
    if m:
        hh = int(m.group(1) or 0)
        mm, ss = int(m.group(2)), int(m.group(3))
        frac = m.group(4)
        ms = int(frac.ljust(3, "0")) if frac else 0
        return hh * 3600 + mm * 60 + ss + ms / 1000.0
    try:
        v = float(s.replace(",", "."))
    except ValueError:
        return None
    return v if v >= 0 else None


def looks_like_timecode(text) -> bool:
    if text is None or isinstance(text, bool):
        return False
    if hasattr(text, "hour") or hasattr(text, "total_seconds"):
        return True
    s = str(text).strip()
    return bool(_TC_FRAMES.match(s) or _TC_MS.match(s))


def format_timecode(seconds: float, fps: float = 25.0) -> str:
    fps_i = max(1, int(round(fps)))
    frames = int(round(max(0.0, seconds) * fps))
    s, ff = divmod(frames, fps_i)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}:{ff:02d}"


# --------------------------------------------------------------------------- cues
@dataclass
class Cue:
    start: float
    end: float
    text: str
    character: str = ""
    number: str = ""
    note: str = ""
    status: str = STATUS_TODO
    takes: int = 0
    uid: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def contains(self, t: float) -> bool:
        return self.start <= t < self.end

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict) -> "Cue":
        known = {k: d[k] for k in ("start", "end", "text", "character", "number", "note", "status", "takes", "uid") if k in d}
        cue = cls(**known)
        if cue.status not in STATUSES:
            cue.status = STATUS_TODO
        return cue


def estimate_end(start: float, text: str, next_start: Optional[float]) -> float:
    """A script with only TC IN: ~14 characters per second, at least 1 s, not into the next line."""
    length = max(1.0, min(12.0, len(text.strip()) / 14.0 + 0.4))
    end = start + length
    if next_start is not None and next_start > start:
        end = min(end, next_start - 0.04) if next_start - 0.04 > start + 0.3 else min(end, next_start)
    return end


class CueList:
    def __init__(self, cues: Iterable[Cue] = (), fps: float = 25.0, source: str = "", tc_start: float = 0.0) -> None:
        self.cues: List[Cue] = sorted(cues, key=lambda c: (c.start, c.end))
        self.fps = fps
        self.source = source
        self.tc_start = tc_start  # programme start subtracted on import (e.g. 10:00:00:00), seconds

    def __len__(self) -> int:
        return len(self.cues)

    def __iter__(self):
        return iter(self.cues)

    def __bool__(self) -> bool:
        return bool(self.cues)

    def sort(self) -> None:
        self.cues.sort(key=lambda c: (c.start, c.end))

    def get(self, uid: str) -> Optional[Cue]:
        for c in self.cues:
            if c.uid == uid:
                return c
        return None

    def index_of(self, uid: str) -> int:
        for i, c in enumerate(self.cues):
            if c.uid == uid:
                return i
        return -1

    def at(self, t: float) -> Optional[Cue]:
        """The cue being spoken at *t* (the latest-starting one when lines overlap)."""
        hit = None
        for c in self.cues:
            if c.start > t:
                break
            if c.contains(t):
                hit = c
        return hit

    def upcoming(self, t: float, within: float) -> Optional[Cue]:
        for c in self.cues:
            if c.start > t:
                return c if c.start - t <= within else None
        return None

    def next_after(self, t: float, eps: float = 1e-3) -> Optional[Cue]:
        for c in self.cues:
            if c.start > t + eps:
                return c
        return None

    def prev_before(self, t: float, eps: float = 1e-3) -> Optional[Cue]:
        prev = None
        for c in self.cues:
            if c.start >= t - eps:
                break
            prev = c
        return prev

    def overlapping(self, start: float, end: float) -> List[Cue]:
        return [c for c in self.cues if c.start < end and c.end > start]

    def characters(self) -> List[str]:
        seen = []
        for c in self.cues:
            if c.character and c.character not in seen:
                seen.append(c.character)
        return seen

    def stats(self) -> dict:
        total = len(self.cues)
        rec = sum(1 for c in self.cues if c.status != STATUS_TODO)
        ok = sum(1 for c in self.cues if c.status == STATUS_APPROVED)
        return {"total": total, "recorded": rec, "approved": ok}

    def remove(self, uid: str) -> None:
        self.cues = [c for c in self.cues if c.uid != uid]

    def add(self, cue: Cue) -> Cue:
        self.cues.append(cue)
        self.sort()
        return cue

    def to_json(self) -> dict:
        return {"fps": self.fps, "source": self.source, "tc_start": self.tc_start,
                "items": [c.to_json() for c in self.cues]}

    @classmethod
    def from_json(cls, d) -> "CueList":
        if not isinstance(d, dict):
            return cls()
        items = [Cue.from_json(x) for x in d.get("items", []) if isinstance(x, dict)]
        return cls(items, fps=float(d.get("fps", 25.0) or 25.0), source=str(d.get("source", "") or ""),
                   tc_start=float(d.get("tc_start", 0.0) or 0.0))


__all__ = [
    "Cue", "CueList", "STATUS_TODO", "STATUS_RECORDED", "STATUS_APPROVED", "STATUSES",
    "parse_timecode", "looks_like_timecode", "format_timecode", "estimate_end", "character_color",
]
