"""Delivery for the mix: every recorded line (or clip, or a whole track) as a time-stamped BWF,
plus a session the re-recording mixer opens directly — AAF (audio embedded), CMX3600 EDL per
track and a CSV line list.

Per-line files carry *handles*: extra audio before and after the line, so the mixer can
slide the edit. In the AAF/EDL only the line itself is placed; the handles stay hidden
inside the file, exactly as picture editors deliver to sound.
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from app.cues.model import Cue, CueList, format_timecode
from app.dsp.render import MixSnapshot, TrackView, render_offline
from app.export.bwf import write_bwf

MODE_LINES = "lines"
MODE_CLIPS = "clips"
MODE_STEMS = "stems"

ACTIVITY_DB = -48.0  # below this (RMS over 10 ms) a zone counts as silent
MIN_ACTIVE_SEC = 0.12
PAD_IN = 0.12
PAD_OUT = 0.2


def file_safe(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name)).strip().strip(".")
    return re.sub(r"\s+", " ", name) or "Untitled"


@dataclass
class DeliveryOptions:
    folder: Path
    project: str = "VOX"
    mode: str = MODE_LINES
    processed: bool = True  # as heard (channel strip + inserts + fader) or dry takes
    handle: float = 1.0
    tc_start: float = 0.0  # programme start: the timeline's zero is this timecode
    fps: float = 25.0
    aaf: bool = True
    edl: bool = True
    report: bool = True


@dataclass
class DeliveryItem:
    track_id: int
    track_name: str
    body_start: float  # what is placed in the session (timeline seconds)
    body_end: float
    file_start: float  # what is rendered into the file (body + handles)
    file_end: float
    name: str  # file stem
    cue: Optional[Cue] = None
    path: Optional[Path] = None
    peak: float = 0.0

    @property
    def offset(self) -> float:
        return self.body_start - self.file_start


@dataclass
class DeliveryResult:
    folder: Path
    items: List[DeliveryItem]
    aaf: Optional[Path] = None
    edls: List[Path] = field(default_factory=list)
    report: Optional[Path] = None
    aaf_error: str = ""

    @property
    def clipped(self) -> List[DeliveryItem]:
        return [i for i in self.items if i.peak >= 1.0]


# --------------------------------------------------------------------------- planning
def _segments(track: TrackView, sr: int) -> List[Tuple[float, float]]:
    """Union of the track's clip intervals, in seconds."""
    spans = sorted((c.start / sr, min(c.end, c.start + len(c.data)) / sr) for c in track.clips)
    out: List[List[float]] = []
    for a, b in spans:
        if b <= a:
            continue
        if out and a <= out[-1][1] + 1e-6:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def _rms(snapshot: MixSnapshot, track: TrackView, a: float, b: float) -> Tuple[np.ndarray, float]:
    """10 ms RMS frames of the raw takes in [a, b) and the frame length in seconds."""
    sr = snapshot.sr
    hop = max(1, sr // 100)
    x = snapshot.raw(track, int(round(a * sr)), max(0, int(round((b - a) * sr))))
    m = len(x) // hop
    if m == 0:
        return np.zeros(0), hop / sr
    return np.sqrt(np.mean(x[: m * hop].reshape(m, hop).astype(np.float64) ** 2, axis=1)), hop / sr


_THRESHOLD = 10 ** (ACTIVITY_DB / 20.0)


def _activity(snapshot: MixSnapshot, track: TrackView, a: float, b: float) -> Optional[Tuple[float, float]]:
    """First/last moment with signal in [a, b) (raw takes), padded; None if (nearly) silent."""
    rms, step = _rms(snapshot, track, a, b)
    active = np.flatnonzero(rms > _THRESHOLD)
    if active.size * step < MIN_ACTIVE_SEC:
        return None
    lo = a + active[0] * step - PAD_IN
    hi = a + (active[-1] + 1) * step + PAD_OUT
    return max(a, lo), min(b, hi)


def _quiet_cut(snapshot: MixSnapshot, track: TrackView, a: float, b: float) -> float:
    """Where to split two neighbouring lines: the middle of the longest silence between them,
    so a phrase that runs past its line is never cut in two."""
    if b - a < 0.05:
        return (a + b) / 2.0
    rms, step = _rms(snapshot, track, a, b)
    if rms.size == 0:
        return (a + b) / 2.0
    quiet = np.concatenate(([False], rms <= _THRESHOLD, [False])).astype(np.int8)
    edges = np.flatnonzero(np.diff(quiet))
    starts, ends = edges[0::2], edges[1::2]
    if starts.size == 0:
        k = int(np.argmin(rms))
        return a + (k + 0.5) * step
    j = int(np.argmax(ends - starts))
    return a + (starts[j] + ends[j]) / 2.0 * step


def _zones(cues: Sequence[Cue], cut=None) -> List[Tuple[float, float]]:
    """Each line owns the time up to the cut towards its neighbours (first/last are open-ended).
    ``cut(a, b)`` picks the split inside the gap [a, b]; by default its middle."""
    cuts = []
    for prev, nxt in zip(cues, cues[1:]):
        a, b = prev.end, nxt.start
        cuts.append(cut(a, b) if (cut is not None and b > a) else (a + b) / 2.0)
    return [(-1e12 if i == 0 else cuts[i - 1], 1e12 if i == len(cues) - 1 else cuts[i]) for i in range(len(cues))]


def _line_label(cue: Cue, index: int) -> str:
    num = cue.number.strip() if cue.number else str(index + 1)
    if num.isdigit():
        num = num.zfill(3)
    return file_safe(f"{num}_{cue.character}" if cue.character else num)


def plan_delivery(snapshot: MixSnapshot, track_names: Dict[int, str], cues: Optional[CueList],
                  opts: DeliveryOptions) -> List[DeliveryItem]:
    """Decide which files to write. Tracks to deliver are the snapshot's audible non-guide tracks."""
    sr = snapshot.sr
    tracks = [t for t in snapshot.tracks if t.audible and not t.is_guide and t.clips]
    cue_list = list(cues.cues) if cues else []
    mode = opts.mode if (opts.mode != MODE_LINES or cue_list) else MODE_CLIPS
    items: List[DeliveryItem] = []
    for track in tracks:
        tname = track_names.get(track.id, f"Track {track.id}")
        segs = _segments(track, sr)
        if not segs:
            continue
        lo_all, hi_all = segs[0][0], segs[-1][1]
        if mode == MODE_STEMS:
            items.append(DeliveryItem(track.id, tname, 0.0, hi_all, 0.0, hi_all, file_safe(f"{opts.project}_{tname}")))
            continue
        if mode == MODE_CLIPS:
            for k, (a, b) in enumerate(segs):
                over = [c for c in cue_list if c.end > a and c.start < b]
                tag = f"_{_line_label(over[0], cue_list.index(over[0]))}" if len(over) == 1 else ""
                items.append(DeliveryItem(track.id, tname, a, b, a, b, file_safe(f"{tname}_{k + 1:03d}{tag}")))
            continue
        # a track named after a character (one actor per track) only delivers that character's lines
        own = [c for c in cue_list if c.character and c.character.strip().casefold() == tname.strip().casefold()]
        track_cues = own or cue_list
        suffix = "" if own else f"_{file_safe(tname)}"
        zones = _zones(track_cues, lambda a, b, t=track: _quiet_cut(snapshot, t, a, b))
        for cue, (za, zb) in zip(track_cues, zones):
            i = cue_list.index(cue)
            body = None
            for a, b in segs:
                a2, b2 = max(a, za, lo_all), min(b, zb, hi_all)
                if b2 - a2 < 0.02:
                    continue
                act = _activity(snapshot, track, a2, b2)
                if act is not None:
                    body = act if body is None else (min(body[0], act[0]), max(body[1], act[1]))
            if body is None:
                continue
            items.append(DeliveryItem(track.id, tname, body[0], body[1], body[0], body[1],
                                      f"{_line_label(cue, i)}{suffix}", cue=cue))
    # handles, never before the timeline start; unique names
    seen: Dict[str, int] = {}
    for it in items:
        if mode != MODE_STEMS:
            it.file_start = max(0.0, it.body_start - opts.handle)
            it.file_end = it.body_end + opts.handle
        key = it.name.lower()
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > 1:
            it.name = f"{it.name}_{seen[key]}"
    return items


# --------------------------------------------------------------------------- rendering
def solo_snapshot(snapshot: MixSnapshot, track_id: int, processed: bool) -> MixSnapshot:
    tracks = []
    for t in snapshot.tracks:
        if t.id != track_id:
            continue
        if processed:
            tracks.append(replace(t, audible=True))
        else:
            tracks.append(replace(t, audible=True, processed=False, chain_params=None, plugins=[], gain=1.0))
    return MixSnapshot(sr=snapshot.sr, tracks=tracks, end_sample=snapshot.end_sample)


def deliver(snapshot: MixSnapshot, items: List[DeliveryItem], opts: DeliveryOptions, *,
            progress: Optional[Callable[[float], None]] = None,
            cancelled: Optional[Callable[[], bool]] = None) -> DeliveryResult:
    sr = snapshot.sr
    folder = Path(opts.folder)
    audio_dir = folder / "Audio Files"
    audio_dir.mkdir(parents=True, exist_ok=True)
    total = sum(max(1e-3, it.file_end - it.file_start) for it in items) or 1.0
    done = 0.0
    solos: Dict[int, MixSnapshot] = {}
    for it in items:
        solo = solos.setdefault(it.track_id, solo_snapshot(snapshot, it.track_id, opts.processed))
        span = max(1e-3, it.file_end - it.file_start)
        base = done
        audio = render_offline(
            solo, int(round(it.file_start * sr)), int(round(it.file_end * sr)),
            progress=(lambda f, b=base, w=span: progress(0.92 * (b + f * w) / total)) if progress else None,
            cancelled=cancelled,
        )
        it.peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        cue = it.cue
        desc = " · ".join(x for x in (
            f"#{cue.number}" if cue and cue.number else "", cue.character if cue else "", it.track_name,
            (cue.text[:120] if cue else ""),
        ) if x)
        it.path = write_bwf(
            audio_dir / f"{it.name}.wav", audio, sr,
            time_reference=int(round((opts.tc_start + it.file_start) * sr)),
            description=desc, fps=opts.fps, project=opts.project,
            scene=(cue.number if cue else ""), take=str(cue.takes) if cue and cue.takes else "",
            note=(cue.text if cue else ""), track_name=it.track_name,
        )
        done += span
    result = DeliveryResult(folder=folder, items=items)
    if opts.report:
        result.report = write_report(items, opts, folder / f"{file_safe(opts.project)}_lines.csv")
    if opts.edl:
        for tid, name in _track_order(items):
            track_items = [i for i in items if i.track_id == tid]
            result.edls.append(write_edl(track_items, opts, folder / f"{file_safe(opts.project)}_{file_safe(name)}.edl"))
    if opts.aaf:
        try:
            result.aaf = write_aaf(items, opts, sr, folder / f"{file_safe(opts.project)}.aaf")
        except Exception as exc:  # pyaaf2 missing or failed: the BWFs and EDLs are still there
            result.aaf_error = str(exc) or exc.__class__.__name__
    if progress:
        progress(1.0)
    return result


def _track_order(items: Sequence[DeliveryItem]) -> List[Tuple[int, str]]:
    order: List[Tuple[int, str]] = []
    for it in items:
        if all(tid != it.track_id for tid, _ in order):
            order.append((it.track_id, it.track_name))
    return order


# --------------------------------------------------------------------------- session files
def write_report(items: Sequence[DeliveryItem], opts: DeliveryOptions, path: Path) -> Path:
    tc = lambda s: format_timecode(opts.tc_start + s, opts.fps)  # noqa: E731
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["File", "Track", "#", "Character", "TC in", "TC out", "Handle in", "Handle out",
                    "Line", "Status", "Takes", "Peak dBFS"])
        for it in items:
            c = it.cue
            peak = f"{20 * np.log10(max(it.peak, 1e-9)):.1f}" if it.path else ""
            w.writerow([
                it.path.name if it.path else f"{it.name}.wav", it.track_name, c.number if c else "",
                c.character if c else "", tc(it.body_start), tc(it.body_end),
                f"{it.body_start - it.file_start:.2f}", f"{it.file_end - it.body_end:.2f}",
                c.text if c else "", c.status if c else "", c.takes if c else "", peak,
            ])
    return path


def write_edl(items: Sequence[DeliveryItem], opts: DeliveryOptions, path: Path) -> Path:
    """CMX3600, one audio track. Source timecode = the file's BWF stamp, so conform tools find the media."""
    tc = lambda s: format_timecode(opts.tc_start + s, opts.fps)  # noqa: E731
    title = file_safe(f"{opts.project} {items[0].track_name if items else ''}")[:70]
    lines = [f"TITLE: {title}", "FCM: NON-DROP FRAME", ""]
    for n, it in enumerate(sorted(items, key=lambda i: i.body_start), 1):
        fname = it.path.name if it.path else f"{it.name}.wav"
        reel = "AX"
        lines.append(f"{n:03d}  {reel:<8} A     C        {tc(it.body_start)} {tc(it.body_end)} "
                     f"{tc(it.body_start)} {tc(it.body_end)}")
        lines.append(f"* FROM CLIP NAME: {fname}")
        lines.append(f"* SOURCE FILE: {fname}")
        if it.cue is not None and it.cue.text:
            lines.append(f"* COMMENT: {it.cue.character + ': ' if it.cue.character else ''}{it.cue.text[:200]}")
        lines.append("")
    path.write_text("\r\n".join(lines), encoding="utf-8")
    return path


def _rate(fps: float):
    from fractions import Fraction

    return {23.976: Fraction(24000, 1001), 29.97: Fraction(30000, 1001), 59.94: Fraction(60000, 1001)}.get(
        round(fps, 3), Fraction(int(round(fps)), 1))


def write_aaf(items: Sequence[DeliveryItem], opts: DeliveryOptions, sr: int, path: Path) -> Path:
    """AAF composition, one sound slot per track, media embedded (Pro Tools, Nuendo, Resolve, Media Composer)."""
    import aaf2

    path = Path(path)
    if path.exists():
        path.unlink()
    rate = _rate(opts.fps)
    end = max((it.body_end for it in items), default=0.0)
    with aaf2.open(str(path), "w") as f:
        comp = f.create.CompositionMob(file_safe(opts.project))
        comp.usage = "Usage_TopLevel"
        f.content.mobs.append(comp)
        tc_slot = comp.create_timeline_slot(rate)
        tc_seg = f.create.Timecode(int(round(opts.fps)), drop=False, length=int(end * float(rate)) + 1)
        tc_seg.start = int(round(opts.tc_start * float(rate)))
        tc_slot.segment = tc_seg
        masters: Dict[Path, object] = {}
        for n, (tid, name) in enumerate(_track_order(items), 1):
            slot = comp.create_sound_slot(edit_rate=sr)
            slot.name = name
            slot["PhysicalTrackNumber"].value = n
            seq = slot.segment
            pos = 0
            for it in sorted((i for i in items if i.track_id == tid), key=lambda i: i.body_start):
                if it.path is None:
                    continue
                start = int(round(it.body_start * sr))
                length = int(round((it.body_end - it.body_start) * sr))
                if start < pos:  # never overlap on one track
                    length -= pos - start
                    start = pos
                if length <= 0:
                    continue
                if start > pos:
                    seq.components.append(f.create.Filler("sound", start - pos))
                master = masters.get(it.path)
                if master is None:
                    master = f.create.MasterMob(it.path.stem)
                    f.content.mobs.append(master)
                    master.import_audio_essence(str(it.path), sr)
                    masters[it.path] = master
                offset = int(round((it.body_start - it.file_start) * sr)) + (start - int(round(it.body_start * sr)))
                seq.components.append(master.create_source_clip(slot_id=1, start=offset, length=length))
                pos = start + length
    return path


__all__ = [
    "DeliveryOptions", "DeliveryItem", "DeliveryResult", "plan_delivery", "deliver", "solo_snapshot",
    "write_bwf", "write_edl", "write_aaf", "write_report", "MODE_LINES", "MODE_CLIPS", "MODE_STEMS",
]
