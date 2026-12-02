"""Arrange view — track lanes, waveforms, lip-flap lane, timecode ruler, playhead.

Waveforms are drawn only for the visible region from a cached peak pyramid,
so hour-long takes scroll and zoom smoothly; playhead moves repaint only two
thin strips.
"""
from __future__ import annotations

import weakref
from typing import Dict, List, Optional, Tuple

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

from app.timeline.model import Timeline, Track
from app.ui import palette
from app.ui.icons import pixmap
from app.i18n import tr

TRACK_HEADER_W = 184
RULER_H = 34
LIP_H = 36
CUE_H = 30
TRACK_H = 84
CLIP_LABEL_H = 15
MIN_PPSS = 2.0
MAX_PPSS = 600.0
DEFAULT_PPSS = 90.0
BASE_SPP = 256  # samples per peak in the cached level

_PEAK_CACHE: Dict[int, Tuple["weakref.ref", np.ndarray]] = {}

FADER_MIN_DB = -60.0
FADER_MAX_DB = 6.0


def fader_pos_to_db(p: float) -> float:
    """Fader travel 0..1 -> dB. Amplitude = 2*p^2, so 0 dB sits at ~71% and the top is +6 dB."""
    p = min(1.0, max(0.0, p))
    if p <= 0.0:
        return FADER_MIN_DB
    return float(max(FADER_MIN_DB, min(FADER_MAX_DB, 20.0 * np.log10(2.0 * p * p))))


def fader_db_to_pos(db: float) -> float:
    if db <= FADER_MIN_DB:
        return 0.0
    return float(min(1.0, np.sqrt(10.0 ** (db / 20.0) / 2.0)))


def _base_peaks(data: np.ndarray) -> np.ndarray:
    key = id(data)
    hit = _PEAK_CACHE.get(key)
    if hit is not None and hit[0]() is data:
        return hit[1]
    n = len(data) // BASE_SPP
    peaks = np.zeros(n + 1, dtype=np.float32)
    if n:
        peaks[:n] = np.abs(np.asarray(data[: n * BASE_SPP], dtype=np.float32).reshape(n, BASE_SPP)).max(axis=1)
    tail = data[n * BASE_SPP :]
    peaks[n] = float(np.abs(tail).max()) if len(tail) else 0.0
    try:
        ref = weakref.ref(data, lambda _r, k=key: _PEAK_CACHE.pop(k, None))
        _PEAK_CACHE[key] = (ref, peaks)
    except TypeError:
        pass
    return peaks


def column_peaks(data: np.ndarray, spp: float, col0: int, col1: int) -> np.ndarray:
    """Peak per pixel column [col0, col1) for a take drawn at *spp* samples per pixel."""
    cols = max(0, col1 - col0)
    if cols == 0 or len(data) == 0:
        return np.zeros(cols, dtype=np.float32)
    edges = (np.arange(col0, col1 + 1) * spp).astype(np.int64)
    edges = np.clip(edges, 0, len(data))
    if spp >= BASE_SPP * 2:
        # zoomed out: aggregate the cached 256-sample peaks
        peaks = _base_peaks(data)
        starts = np.clip(edges[:-1] // BASE_SPP, 0, len(peaks) - 1)
        ends = np.maximum(np.clip((edges[1:] - 1) // BASE_SPP + 1, 0, len(peaks)), starts + 1)
        valid = edges[:-1] < len(data)
        out = np.zeros(cols, dtype=np.float32)
        if np.any(valid):
            out[valid] = _reduce_max(peaks, starts[valid], ends[valid])
        return out
    seg = np.abs(np.asarray(data[edges[0] : edges[-1]], dtype=np.float32))
    out = np.zeros(cols, dtype=np.float32)
    if len(seg) == 0:
        return out
    rel = edges - edges[0]
    starts = rel[:-1]
    ends = np.maximum(rel[1:], starts + 1)
    valid = starts < len(seg)
    if np.any(valid):
        out[valid] = _reduce_max(seg, starts[valid], np.minimum(ends[valid], len(seg)))
    return out


def _reduce_max(arr: np.ndarray, starts: np.ndarray, ends: np.ndarray) -> np.ndarray:
    """max(arr[s:e]) for each (s, e) with non-empty ranges, vectorized via reduceat."""
    starts = np.asarray(starts, dtype=np.int64)
    ends = np.minimum(np.asarray(ends, dtype=np.int64), len(arr))
    ends = np.maximum(ends, starts + 1)
    # reduceat needs increasing indices; ranges here are contiguous & ordered
    idx = np.empty(len(starts) * 2, dtype=np.int64)
    idx[0::2] = starts
    idx[1::2] = np.minimum(ends, len(arr) - 1)
    red = np.maximum.reduceat(arr, idx)[0::2]
    # reduceat over [s, e) when e == len(arr)-1 excludes last element; patch it
    last = ends >= len(arr)
    if np.any(last):
        red[last] = np.maximum(red[last], arr[-1])
    return red.astype(np.float32)


class ArrangeCanvas(QtWidgets.QWidget):
    trackSelected = QtCore.Signal(int)
    playheadMoved = QtCore.Signal(float)
    armToggled = QtCore.Signal(int)
    muteToggled = QtCore.Signal(int)
    soloToggled = QtCore.Signal(int)
    takeSelected = QtCore.Signal(int, int)
    volumeChanged = QtCore.Signal(int, float)  # live while dragging
    volumeCommitted = QtCore.Signal(int, float, float)  # track, old dB, new dB (undo step)
    cueClicked = QtCore.Signal(str)
    cueActivated = QtCore.Signal(str)

    def __init__(self, timeline: Timeline, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.timeline = timeline
        self.selected_track_id: Optional[int] = None
        self.playhead_sec = 0.0
        self.pps = DEFAULT_PPSS
        self.fps = 25.0
        self.loop_in: Optional[float] = None
        self.loop_out: Optional[float] = None
        self.recording: Optional[Tuple[int, float, float]] = None  # (track_id, start, end)
        self.lips = None  # MouthTrack of the picture (lip flaps lane)
        self.lips_visible = True
        self._closures: List[float] = []
        self._speaking: Optional[np.ndarray] = None
        self.sync_marks: Dict[int, list] = {}  # clip_id -> [(abs_start, abs_end, grade, offset_ms)]
        self.cues = None  # CueList of the dubbing script (cue lane)
        self.cue_filter: Optional[str] = None  # one character highlighted, the others dimmed
        self.selected_cue: Optional[str] = None
        self._fader_drag = None
        self.setMouseTracking(True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._recompute_size()

    # ------------------------------------------------------------------ state
    @property
    def top(self) -> int:
        """y of the first track row (below the ruler, the cue lane and the lip lane)."""
        return self.lips_y + (LIP_H if self._lips_shown() else 0)

    @property
    def lips_y(self) -> int:
        return RULER_H + (CUE_H if self._cues_shown() else 0)

    def _cues_shown(self) -> bool:
        return bool(self.cues)

    def _lips_shown(self) -> bool:
        return self.lips is not None and self.lips_visible

    def refresh(self) -> None:
        if self.selected_track_id is None and self.timeline.tracks:
            self.selected_track_id = next(iter(self.timeline.tracks))
        self._recompute_size()
        self.update()

    def set_lips(self, track) -> None:
        self.lips = track
        if track is not None:
            self._closures = track.closures()
            self._speaking = track.speaking()
        else:
            self._closures, self._speaking = [], None
        self._recompute_size()
        self.update()

    def set_sync_marks(self, clip_id: int, marks: Optional[list]) -> None:
        if marks:
            self.sync_marks[clip_id] = marks
        else:
            self.sync_marks.pop(clip_id, None)
        self.update()

    def _x_of(self, sec: float) -> float:
        return TRACK_HEADER_W + sec * self.pps

    def set_playhead(self, seconds: float) -> None:
        seconds = max(0.0, seconds)
        old_x = int(self._x_of(self.playhead_sec))
        self.playhead_sec = seconds
        new_x = int(self._x_of(seconds))
        if old_x == new_x:
            return
        h = self.height()
        self.update(QtCore.QRect(old_x - 12, 0, 24, h))
        self.update(QtCore.QRect(new_x - 12, 0, 24, h))

    def set_recording(self, rec: Optional[Tuple[int, float, float]]) -> None:
        self.recording = rec
        if rec is not None and rec[2] + 2.0 > self._content_duration():
            self._recompute_size()
        self.update()

    def set_zoom(self, delta: float) -> None:
        factor = 1.25 if delta > 0 else 0.8
        self.pps = float(max(MIN_PPSS, min(MAX_PPSS, self.pps * factor)))
        self._recompute_size()
        self.update()

    def set_loop_region(self, loop_in: Optional[float], loop_out: Optional[float]) -> None:
        self.loop_in = loop_in
        self.loop_out = loop_out
        self.update()

    def _content_duration(self) -> float:
        end = max(30.0, self.timeline.end_time() + 2.0)
        if self.lips is not None:
            end = max(end, self.lips.duration + 2.0)
        if self.recording is not None:
            end = max(end, self.recording[2] + 10.0)
        return end

    def _recompute_size(self) -> None:
        track_count = max(1, len(self.timeline.tracks))
        width = TRACK_HEADER_W + int(self._content_duration() * self.pps) + 200
        height = self.top + track_count * TRACK_H + 16
        self.setMinimumSize(width, height)
        self.resize(max(width, self.width() if self.width() < width else width), height)

    # ------------------------------------------------------------------ geometry
    def _tracks(self) -> List[Track]:
        return list(self.timeline.tracks.values())

    def _track_at_y(self, y: float) -> Optional[Track]:
        if y < self.top:
            return None
        idx = int((y - self.top) // TRACK_H)
        tracks = self._tracks()
        return tracks[idx] if 0 <= idx < len(tracks) else None

    def _row_y(self, idx: int) -> int:
        return self.top + idx * TRACK_H

    def _sec_at_x(self, x: float) -> float:
        return max(0.0, (x - TRACK_HEADER_W) / self.pps)

    @staticmethod
    def _fader_rect(y0: int) -> QtCore.QRect:
        return QtCore.QRect(16, y0 + 62, TRACK_HEADER_W - 70, 14)

    @staticmethod
    def _header_buttons(y0: int) -> Dict[str, QtCore.QRect]:
        return {
            "arm": QtCore.QRect(16, y0 + 36, 28, 20),
            "mute": QtCore.QRect(48, y0 + 36, 28, 20),
            "solo": QtCore.QRect(80, y0 + 36, 28, 20),
        }

    @staticmethod
    def _clip_box(x: float, y0: int, w: float) -> QtCore.QRectF:
        return QtCore.QRectF(x, y0 + 6, w, TRACK_H - 12)

    def _clip_hit(self, x: float, y: float) -> tuple[Optional[int], Optional[int]]:
        track = self._track_at_y(y)
        if track is None or x < TRACK_HEADER_W:
            return None, None
        sec = self._sec_at_x(x)
        idx = self._tracks().index(track)
        y0 = self._row_y(idx)
        box = self._clip_box(0, y0, 1)
        lanes_top = box.y() + CLIP_LABEL_H
        lane_h = box.height() - CLIP_LABEL_H
        rel_y = y - lanes_top
        for clip in track.clips:
            if not (clip.start <= sec < clip.end):
                continue
            take_count = max(1, len(clip.takes))
            lane_idx = min(take_count - 1, max(0, int(rel_y / max(1.0, lane_h / take_count))))
            if 0 <= lane_idx < len(clip.takes):
                return clip.id, clip.takes[lane_idx].id
            return clip.id, None
        return None, None

    # ------------------------------------------------------------------ painting
    def paintEvent(self, event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        exposed = event.rect()
        painter.fillRect(exposed, palette.qcolor(palette.BG_DEEP))
        vis_x0, vis_x1 = exposed.left(), exposed.right() + 1
        sec0 = max(0.0, (vis_x0 - TRACK_HEADER_W) / self.pps)
        sec1 = max(0.0, (vis_x1 - TRACK_HEADER_W) / self.pps)
        h = self.height()
        sr = self.timeline.sample_rate
        top = self.top
        tracks = self._tracks()
        any_solo = any(t.solo for t in tracks)

        # 1) lane backgrounds (selected row slightly lifted)
        for idx, track in enumerate(tracks):
            y0 = self._row_y(idx)
            if y0 > exposed.bottom() or y0 + TRACK_H < exposed.top():
                continue
            bg = palette.BG_TRACK if track.id == self.selected_track_id else (palette.BG_PANEL if idx % 2 == 0 else palette.BG_DEEP)
            painter.fillRect(max(TRACK_HEADER_W, vis_x0), y0, vis_x1 - max(TRACK_HEADER_W, vis_x0), TRACK_H, palette.qcolor(bg))
            painter.fillRect(max(TRACK_HEADER_W, vis_x0), y0 + TRACK_H - 1, vis_x1 - max(TRACK_HEADER_W, vis_x0), 1, palette.qcolor(palette.GRID_MINOR))

        # 2) grid
        step = self._grid_step()
        grid_t = int(sec0 // step) * step
        grid_marks = []
        while grid_t <= sec1 + step:
            major = abs((grid_t / (step * 5)) - round(grid_t / (step * 5))) < 1e-6
            grid_marks.append((grid_t, major))
            x = int(self._x_of(grid_t))
            painter.setPen(palette.qcolor(palette.GRID_MAJOR if major else palette.GRID_MINOR))
            painter.drawLine(x, top, x, h)
            grid_t += step

        # 3) loop region wash under the clips
        loop_ok = self.loop_in is not None and self.loop_out is not None and self.loop_out > self.loop_in
        if loop_ok:
            lx0, lx1 = self._x_of(self.loop_in), self._x_of(self.loop_out)
            painter.fillRect(QtCore.QRectF(lx0, top, lx1 - lx0, h - top), palette.qcolor(palette.BRAND_A, 22))

        # 4) clips
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        for idx, track in enumerate(tracks):
            y0 = self._row_y(idx)
            if y0 > exposed.bottom() or y0 + TRACK_H < exposed.top():
                continue
            selected = track.id == self.selected_track_id
            dimmed = track.muted or (any_solo and not track.solo)
            for clip in track.clips:
                if clip.end < sec0 or clip.start > sec1:
                    continue
                self._paint_clip(painter, track, clip, y0, selected, dimmed, vis_x0, vis_x1, sr)

        # recording in progress
        if self.recording is not None:
            rec_track, rs, re_ = self.recording
            ids = [t.id for t in tracks]
            if rec_track in ids:
                y0 = self._row_y(ids.index(rec_track))
                rx0, rx1 = self._x_of(rs), self._x_of(max(rs, re_))
                box = self._clip_box(rx0, y0, max(3.0, rx1 - rx0))
                painter.setPen(QtGui.QPen(palette.qcolor(palette.ACCENT_RECORD), 1.5))
                painter.setBrush(palette.qcolor(palette.ACCENT_RECORD, 60))
                painter.drawRoundedRect(box, 6, 6)
                painter.setPen(palette.qcolor("#ffffff"))
                painter.setFont(QtGui.QFont("Segoe UI", 8, QtGui.QFont.Weight.Bold))
                if box.width() > 50:
                    painter.drawText(box.adjusted(8, 2, -4, 0), QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop, tr("● REC"))

        # 5) cue lane and lip lane
        if self._cues_shown():
            self._paint_cues(painter, vis_x0, vis_x1, sec0, sec1)
        if self._lips_shown():
            self._paint_lips(painter, vis_x0, vis_x1, sec0, sec1)

        # 6) ruler
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        painter.fillRect(vis_x0, 0, vis_x1 - vis_x0, RULER_H, palette.qcolor(palette.BG_TRANSPORT))
        painter.setFont(QtGui.QFont("Consolas", 8))
        for grid_t, major in grid_marks:
            x = int(self._x_of(grid_t))
            painter.setPen(palette.qcolor(palette.BORDER_LIGHT if major else palette.GRID_MAJOR))
            painter.drawLine(x, RULER_H - (12 if major else 5), x, RULER_H)
            if major:
                painter.setPen(palette.qcolor(palette.TEXT_SECONDARY))
                painter.drawText(x + 5, RULER_H - 6, self._fmt_time(grid_t))
        painter.setPen(palette.qcolor(palette.BORDER))
        painter.drawLine(vis_x0, RULER_H - 1, vis_x1, RULER_H - 1)

        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        if loop_ok:
            lx0, lx1 = self._x_of(self.loop_in), self._x_of(self.loop_out)
            band = QtCore.QRectF(lx0, 3, max(4.0, lx1 - lx0), 9)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QBrush(palette.brand_gradient(lx0, 0, lx1, 0)))
            painter.drawRoundedRect(band, 4.5, 4.5)
            painter.setPen(QtGui.QPen(palette.qcolor(palette.BRAND_A, 150), 1))
            painter.drawLine(QtCore.QPointF(lx0, top), QtCore.QPointF(lx0, h))
            painter.drawLine(QtCore.QPointF(lx1, top), QtCore.QPointF(lx1, h))

        # markers: flag in the ruler + hairline
        painter.setFont(QtGui.QFont("Segoe UI", 7, QtGui.QFont.Weight.Bold))
        fm = painter.fontMetrics()
        for marker in self.timeline.markers.values():
            mx = self._x_of(marker.position)
            if not (vis_x0 - 140 <= mx <= vis_x1):
                continue
            painter.setPen(QtGui.QPen(palette.qcolor(palette.ACCENT_VIOLET, 140), 1, QtCore.Qt.PenStyle.DashLine))
            painter.drawLine(QtCore.QPointF(mx, RULER_H), QtCore.QPointF(mx, h))
            tw = fm.horizontalAdvance(marker.name) + 10
            flag = QtCore.QRectF(mx, 14, tw, 14)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(palette.qcolor(palette.ACCENT_VIOLET))
            painter.drawRoundedRect(flag, 3, 3)
            painter.setPen(palette.qcolor("#16101f"))
            painter.drawText(flag, QtCore.Qt.AlignmentFlag.AlignCenter, marker.name)

        # 7) headers (sticky) cover anything scrolled underneath
        self._paint_headers(painter, tracks, exposed)

        # 8) playhead with a soft glow
        ph_x = self._x_of(self.playhead_sec)
        if vis_x0 - 12 <= ph_x <= vis_x1 + 12 and ph_x >= self._header_x() + TRACK_HEADER_W - 1:
            painter.setPen(QtGui.QPen(palette.qcolor(palette.BRAND_A, 45), 6))
            painter.drawLine(QtCore.QPointF(ph_x, RULER_H), QtCore.QPointF(ph_x, h))
            painter.setPen(QtGui.QPen(palette.qcolor(palette.BRAND_A), 1.6))
            painter.drawLine(QtCore.QPointF(ph_x, 0), QtCore.QPointF(ph_x, h))
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(palette.qcolor(palette.BRAND_A))
            head = QtGui.QPainterPath()
            head.addRoundedRect(QtCore.QRectF(ph_x - 6, 1, 12, 10), 3, 3)
            head.moveTo(ph_x - 6, 9)
            head.lineTo(ph_x + 6, 9)
            head.lineTo(ph_x, 16)
            head.closeSubpath()
            painter.drawPath(head)

        if not tracks:
            painter.setPen(palette.qcolor(palette.TEXT_DIM))
            painter.setFont(QtGui.QFont("Segoe UI", 11))
            painter.drawText(TRACK_HEADER_W + 24, top + 48, tr("Arm a track (R) and press Record — or import audio"))
        painter.end()

    def _grid_step(self) -> float:
        for step in (0.1, 0.5, 1.0, 5.0, 10.0, 30.0, 60.0, 300.0, 600.0):
            if step * self.pps >= 48:
                return step
        return 1800.0

    def _fmt_time(self, t: float) -> str:
        fps = max(1, int(round(self.fps)))
        frames = int(round(t * self.fps))
        s, ff = divmod(frames, fps)
        m, s = divmod(s, 60)
        if self._grid_step() < 1.0:
            return f"{m:02d}:{s:02d}:{ff:02d}"
        return f"{m:02d}:{s:02d}"

    # ------------------------------------------------------------------ cues
    def _paint_cues(self, painter: QtGui.QPainter, vis_x0: int, vis_x1: int, sec0: float, sec1: float) -> None:
        from app.cues.model import STATUS_APPROVED, STATUS_RECORDED, character_color

        y0 = RULER_H
        x_a = max(TRACK_HEADER_W, vis_x0)
        painter.fillRect(QtCore.QRectF(x_a, y0, vis_x1 - x_a, CUE_H), palette.qcolor(palette.BG_DEEP))
        painter.setFont(QtGui.QFont("Segoe UI", 8))
        fm = painter.fontMetrics()
        for cue in self.cues:
            if cue.end < sec0 - 0.05 or cue.start > sec1 + 0.05:
                continue
            x0, x1 = self._x_of(cue.start), self._x_of(cue.end)
            box = QtCore.QRectF(x0, y0 + 4, max(3.0, x1 - x0 - 1), CUE_H - 8)
            col = palette.qcolor(character_color(cue.character))
            dim = self.cue_filter is not None and cue.character != self.cue_filter
            fill_a = {STATUS_APPROVED: 90, STATUS_RECORDED: 70}.get(cue.status, 28)
            if dim:
                fill_a = 14
            painter.setBrush(QtGui.QColor(col.red(), col.green(), col.blue(), fill_a))
            if cue.uid == self.selected_cue:
                painter.setPen(QtGui.QPen(palette.qcolor(palette.BRAND_A), 1.6))
            else:
                painter.setPen(QtGui.QPen(QtGui.QColor(col.red(), col.green(), col.blue(), 70 if dim else 190), 1))
            painter.drawRoundedRect(box, 5, 5)
            if box.width() > 18:
                label = (f"{cue.character}: " if cue.character else "") + cue.text
                tx = box.adjusted(6, 0, -4, 0)
                if cue.status == STATUS_APPROVED and box.width() > 34:
                    painter.drawPixmap(QtCore.QPointF(box.right() - 16, box.top() + 4), pixmap("check", palette.SYNC_GOOD, 14))
                    tx = tx.adjusted(0, 0, -14, 0)
                painter.setPen(palette.qcolor(palette.TEXT_DIM if dim else palette.TEXT_PRIMARY))
                painter.drawText(tx, QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft,
                                 fm.elidedText(label, QtCore.Qt.TextElideMode.ElideRight, int(tx.width())))
        painter.setPen(palette.qcolor(palette.BORDER))
        painter.drawLine(QtCore.QPointF(x_a, y0 + CUE_H - 0.5), QtCore.QPointF(vis_x1, y0 + CUE_H - 0.5))

    def _cue_hit(self, x: float, y: float):
        if not self._cues_shown() or not (RULER_H <= y < RULER_H + CUE_H):
            return None
        sec = self._sec_at_x(x)
        hit = None
        for cue in self.cues:
            if cue.start <= sec <= cue.end:
                hit = cue
        return hit

    # ------------------------------------------------------------------ lips
    def _paint_lips(self, painter: QtGui.QPainter, vis_x0: int, vis_x1: int, sec0: float, sec1: float) -> None:
        lips = self.lips
        y0 = self.lips_y
        y1 = y0 + LIP_H
        x_a = max(TRACK_HEADER_W, vis_x0)
        painter.fillRect(QtCore.QRectF(x_a, y0, vis_x1 - x_a, LIP_H), palette.qcolor(palette.BG_PANEL))
        base = y1 - 5
        amp = LIP_H - 10
        cols = np.arange(x_a, vis_x1, 2, dtype=np.float64)
        if len(cols) >= 2:
            t = (cols - TRACK_HEADER_W) / self.pps
            idx = t * lips.fps
            n = len(lips.openness)
            valid = (idx >= 0) & (idx < n - 1)
            vals = np.zeros_like(t)
            if np.any(valid):
                vals[valid] = np.interp(idx[valid], np.arange(n), lips.openness)
            if self._speaking is not None and np.any(valid):
                sp = np.zeros_like(t, dtype=bool)
                sp[valid] = self._speaking[np.clip(idx[valid].astype(int), 0, n - 1)]
                # speaking spans as a faint band
                edges = np.diff(np.concatenate([[0], sp.astype(int), [0]]))
                for s, e in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
                    painter.fillRect(QtCore.QRectF(cols[s], y0 + 2, cols[min(e, len(cols) - 1)] - cols[s] + 2, LIP_H - 4),
                                     palette.qcolor(palette.ACCENT_LIPS, 26))
            path = QtGui.QPainterPath(QtCore.QPointF(cols[0], base))
            for x, v in zip(cols, vals):
                path.lineTo(x, base - v * amp)
            path.lineTo(cols[-1], base)
            path.closeSubpath()
            grad = QtGui.QLinearGradient(0, y0, 0, base)
            grad.setColorAt(0.0, palette.qcolor(palette.ACCENT_LIPS, 230))
            grad.setColorAt(1.0, palette.qcolor(palette.ACCENT_LIPS, 60))
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QBrush(grad))
            painter.drawPath(path)
        # lip closures (p / b / m): the hard sync points
        painter.setPen(QtGui.QPen(palette.qcolor("#ffffff", 200), 1.2))
        for c in self._closures:
            if sec0 - 0.1 <= c <= sec1 + 0.1:
                cx = self._x_of(c)
                painter.drawLine(QtCore.QPointF(cx, y0 + 3), QtCore.QPointF(cx, y0 + 9))
                painter.drawLine(QtCore.QPointF(cx, base + 1), QtCore.QPointF(cx, y1 - 1))
        painter.setPen(palette.qcolor(palette.BORDER))
        painter.drawLine(QtCore.QPointF(x_a, y1 - 0.5), QtCore.QPointF(vis_x1, y1 - 0.5))

    # ------------------------------------------------------------------ headers
    def _paint_headers(self, painter: QtGui.QPainter, tracks: List[Track], exposed: QtCore.QRect) -> None:
        # The header column is drawn at the left of the *viewport*, so it stays visible while scrolling.
        hx = self._header_x()
        if exposed.right() < hx or exposed.left() > hx + TRACK_HEADER_W:
            return
        painter.save()
        painter.translate(hx, 0)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(0, 0, TRACK_HEADER_W, self.height(), palette.qcolor(palette.BG_PANEL))
        # corner: project tracks title over the ruler
        painter.fillRect(0, 0, TRACK_HEADER_W, RULER_H, palette.qcolor(palette.BG_TRANSPORT))
        painter.setPen(palette.qcolor(palette.TEXT_DIM))
        painter.setFont(QtGui.QFont("Segoe UI", 7, QtGui.QFont.Weight.Bold))
        painter.drawText(QtCore.QRect(16, 0, TRACK_HEADER_W, RULER_H), QtCore.Qt.AlignmentFlag.AlignVCenter,
                         tr("TRACKS · {v1}", v1=len(tracks)))
        if self._cues_shown():
            painter.fillRect(0, RULER_H, TRACK_HEADER_W, CUE_H, palette.qcolor(palette.BG_PANEL))
            painter.drawPixmap(14, RULER_H + 7, pixmap("script", palette.TEXT_SECONDARY, 16))
            painter.setPen(palette.qcolor(palette.TEXT_SECONDARY))
            painter.setFont(QtGui.QFont("Segoe UI", 8, QtGui.QFont.Weight.DemiBold))
            st = self.cues.stats()
            painter.drawText(38, RULER_H + 14, tr("Script"))
            painter.setPen(palette.qcolor(palette.TEXT_DIM))
            painter.setFont(QtGui.QFont("Segoe UI", 7))
            who = f"{self.cue_filter} · " if self.cue_filter else ""
            painter.drawText(38, RULER_H + 25, tr("{who}{v1}/{v3} approved", who=who, v1=st['approved'], v3=st['total']))
            painter.setPen(palette.qcolor(palette.BORDER))
            painter.drawLine(0, RULER_H + CUE_H - 1, TRACK_HEADER_W, RULER_H + CUE_H - 1)
        if self._lips_shown():
            ly = self.lips_y
            painter.fillRect(0, ly, TRACK_HEADER_W, LIP_H, palette.qcolor(palette.BG_PANEL))
            painter.drawPixmap(14, ly + 8, pixmap("lips", palette.ACCENT_LIPS, 16))
            painter.setPen(palette.qcolor(palette.TEXT_SECONDARY))
            painter.setFont(QtGui.QFont("Segoe UI", 8, QtGui.QFont.Weight.DemiBold))
            painter.drawText(38, ly + 15, tr("Lip flaps"))
            painter.setPen(palette.qcolor(palette.TEXT_DIM))
            painter.setFont(QtGui.QFont("Segoe UI", 7))
            face = float(np.mean(self.lips.face)) * 100 if len(self.lips.face) else 0.0
            painter.drawText(38, ly + 27, tr("face {face:.0f}% · {v3} closures", face=face, v3=len(self._closures)))
            painter.setPen(palette.qcolor(palette.BORDER))
            painter.drawLine(0, ly + LIP_H - 1, TRACK_HEADER_W, ly + LIP_H - 1)
        any_solo = any(t.solo for t in tracks)
        for idx, track in enumerate(tracks):
            y0 = self._row_y(idx)
            selected = track.id == self.selected_track_id
            row = QtCore.QRectF(6, y0 + 4, TRACK_HEADER_W - 12, TRACK_H - 8)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(palette.qcolor(palette.BG_HEADER if selected else palette.BG_RAISED))
            painter.drawRoundedRect(row, 9, 9)
            if selected:
                painter.setPen(QtGui.QPen(palette.qcolor(track.color, 150), 1))
                painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(row, 9, 9)
            # colour tab
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(palette.qcolor(track.color))
            painter.drawRoundedRect(QtCore.QRectF(6, y0 + 14, 4, TRACK_H - 28), 2, 2)
            # name + info
            painter.setPen(palette.qcolor(palette.TEXT_PRIMARY if selected else palette.TEXT_SECONDARY))
            painter.setFont(QtGui.QFont("Segoe UI", 9, QtGui.QFont.Weight.Bold))
            name_rect = QtCore.QRect(16, y0 + 9, TRACK_HEADER_W - 30, 16)
            painter.drawText(name_rect, QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter,
                             painter.fontMetrics().elidedText(track.name, QtCore.Qt.TextElideMode.ElideRight, name_rect.width()))
            parts = [tr("guide") if track.is_guide else (tr("FX") if track.monitor_processed else tr("dry"))]
            if track.plugins:
                parts.append(tr("inserts: {n}", n=len([s for s in track.plugins if s.enabled])))
            if track.muted or (any_solo and not track.solo):
                parts.append(tr("silent"))
            painter.setPen(palette.qcolor(palette.TEXT_DIM))
            painter.setFont(QtGui.QFont("Segoe UI", 7))
            painter.drawText(16, y0 + 31, " · ".join(parts))
            # pills
            states = {
                "arm": (track.armed, palette.ACCENT_RECORD, "R"),
                "mute": (track.muted, palette.ACCENT_BLUE, "M"),
                "solo": (track.solo, palette.SYNC_CLOSE, "S"),
            }
            painter.setFont(QtGui.QFont("Segoe UI", 7, QtGui.QFont.Weight.Black))
            for key, rect in self._header_buttons(y0).items():
                if key == "arm" and track.is_guide:
                    continue
                on, color, text = states[key]
                painter.setPen(QtCore.Qt.PenStyle.NoPen if on else QtGui.QPen(palette.qcolor(palette.BORDER_LIGHT), 1))
                painter.setBrush(palette.qcolor(color) if on else palette.qcolor(palette.BG_DEEP))
                painter.drawRoundedRect(QtCore.QRectF(rect), 6, 6)
                painter.setPen(palette.qcolor("#0b0d12" if on else palette.TEXT_SECONDARY))
                painter.drawText(rect, QtCore.Qt.AlignmentFlag.AlignCenter, text)
            # fader: slim track + fill + thumb, dB on the right
            fr = self._fader_rect(y0)
            groove = QtCore.QRectF(fr.x(), fr.center().y() - 2, fr.width(), 4)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(palette.qcolor(palette.BG_DEEP))
            painter.drawRoundedRect(groove, 2, 2)
            pos = fader_db_to_pos(track.volume_db)
            painter.setBrush(palette.qcolor(track.color, 200))
            painter.drawRoundedRect(QtCore.QRectF(groove.x(), groove.y(), groove.width() * pos, 4), 2, 2)
            ux = fr.x() + fr.width() * fader_db_to_pos(0.0)
            painter.setPen(QtGui.QPen(palette.qcolor(palette.TEXT_DIM), 1))
            painter.drawLine(QtCore.QPointF(ux, groove.y() - 3), QtCore.QPointF(ux, groove.bottom() + 3))
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(palette.qcolor(palette.TEXT_PRIMARY))
            painter.drawEllipse(QtCore.QPointF(fr.x() + fr.width() * pos, groove.center().y()), 5, 5)
            painter.setPen(palette.qcolor(palette.TEXT_SECONDARY))
            painter.setFont(QtGui.QFont("Consolas", 7))
            label = "-inf" if track.volume_db <= FADER_MIN_DB else f"{track.volume_db:+.1f}"
            painter.drawText(QtCore.QRect(fr.right() + 6, fr.y(), 44, fr.height()),
                             QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter, label + tr(" dB"))
        painter.setPen(palette.qcolor(palette.BORDER))
        painter.drawLine(TRACK_HEADER_W - 1, 0, TRACK_HEADER_W - 1, self.height())
        painter.restore()

    def _header_x(self) -> int:
        scroll = self.parentWidget()
        area = scroll.parentWidget() if scroll is not None else None
        if isinstance(area, QtWidgets.QScrollArea):
            return area.horizontalScrollBar().value()
        return 0

    # ------------------------------------------------------------------ clips
    def _paint_clip(self, painter, track, clip, y0, selected, dimmed, vis_x0, vis_x1, sr) -> None:
        x_start = self._x_of(clip.start)
        clip_w = max(4.0, (clip.end - clip.start) * self.pps)
        box = self._clip_box(x_start, y0, clip_w)
        color = palette.qcolor(track.color)
        painter.setOpacity(0.45 if dimmed else 1.0)
        # body
        body = QtGui.QLinearGradient(0, box.top(), 0, box.bottom())
        body.setColorAt(0.0, palette.qcolor(track.color, 70 if selected else 48))
        body.setColorAt(1.0, palette.qcolor(track.color, 26 if selected else 16))
        painter.setPen(QtGui.QPen(palette.qcolor(track.color, 230 if selected else 120), 1.3 if selected else 1.0))
        painter.setBrush(QtGui.QBrush(body))
        painter.drawRoundedRect(box, 6, 6)
        # label strip
        takes = clip.takes
        active = clip.active_take()
        active_idx = takes.index(active) if active in takes else 0
        label_rect = QtCore.QRectF(box.x(), box.y(), box.width(), CLIP_LABEL_H)
        painter.save()
        clip_path = QtGui.QPainterPath()
        clip_path.addRoundedRect(box, 6, 6)
        painter.setClipPath(clip_path)
        painter.fillRect(label_rect, palette.qcolor(track.color, 110 if selected else 70))
        if box.width() > 36:
            painter.setPen(palette.qcolor("#0b0d12") if selected else palette.qcolor(palette.TEXT_PRIMARY))
            painter.setFont(QtGui.QFont("Segoe UI", 7, QtGui.QFont.Weight.Bold))
            letter = chr(ord('A') + active_idx % 26)
            text = (tr("{name} · take {letter} of {n}", name=track.name, letter=letter, n=len(takes)) if len(takes) > 1
                    else tr("{name} · take {letter}", name=track.name, letter=letter))
            painter.drawText(label_rect.adjusted(7, 0, -4, 0), QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft,
                             painter.fontMetrics().elidedText(text, QtCore.Qt.TextElideMode.ElideRight, int(label_rect.width() - 10)))
        # take lanes + waveforms
        take_count = max(1, len(takes))
        lanes_top = box.y() + CLIP_LABEL_H
        lane_h = (box.height() - CLIP_LABEL_H) / take_count
        spp = sr / self.pps
        for lane_idx, take in enumerate(takes):
            if not take.has_audio():
                continue
            lane = QtCore.QRectF(box.x(), lanes_top + lane_idx * lane_h, box.width(), lane_h)
            is_active = take.active
            if take_count > 1:
                if is_active:
                    painter.fillRect(lane, palette.qcolor(track.color, 30))
                painter.setPen(palette.qcolor(palette.TEXT_SECONDARY if is_active else palette.TEXT_DIM))
                painter.setFont(QtGui.QFont("Segoe UI", 7, QtGui.QFont.Weight.Bold))
                painter.drawText(int(lane.x()) + 4, int(lane.y()) + 10, chr(ord("A") + lane_idx % 26))
                if lane_idx:
                    painter.setPen(palette.qcolor(track.color, 50))
                    painter.drawLine(lane.topLeft(), lane.topRight())
            inner = lane.adjusted(0, 2, 0, -2)
            px0 = int(max(inner.left(), vis_x0))
            px1 = int(min(inner.right(), vis_x1))
            if px1 <= px0:
                continue
            peaks = column_peaks(take.data, spp, int(px0 - x_start), int(px1 - x_start))
            mid = inner.center().y()
            max_h = max(1.0, inner.height() / 2 - 1)
            hh = np.minimum(peaks, 1.0) * max_h
            xs = np.arange(px0, px0 + len(hh))
            lines = [QtCore.QLineF(float(x), mid - float(v), float(x), mid + float(v)) for x, v in zip(xs, hh) if v > 0.3]
            if lines:
                if is_active:
                    wave = QtGui.QLinearGradient(0, inner.top(), 0, inner.bottom())
                    c_hi = color.lighter(135)
                    wave.setColorAt(0.0, c_hi)
                    wave.setColorAt(0.5, color)
                    wave.setColorAt(1.0, c_hi)
                    painter.setPen(QtGui.QPen(QtGui.QBrush(wave), 1))
                else:
                    painter.setPen(QtGui.QPen(palette.qcolor(track.color, 70), 1))
                painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
                painter.drawLines(lines)
                painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        # sync grades along the bottom edge
        marks = self.sync_marks.get(clip.id)
        if marks:
            colors = {"good": palette.SYNC_GOOD, "close": palette.SYNC_CLOSE, "off": palette.SYNC_OFF}
            painter.setFont(QtGui.QFont("Segoe UI", 7, QtGui.QFont.Weight.Bold))
            for a, b, grade, off in marks:
                mx0, mx1 = self._x_of(a), self._x_of(b)
                bar = QtCore.QRectF(mx0, box.bottom() - 4, max(2.0, mx1 - mx0), 4)
                painter.fillRect(bar, palette.qcolor(colors.get(grade, palette.TEXT_DIM)))
                if mx1 - mx0 > 44 and grade != "good":
                    painter.setPen(palette.qcolor(colors.get(grade, palette.TEXT_DIM)))
                    painter.drawText(QtCore.QRectF(mx0 + 2, box.bottom() - 17, mx1 - mx0, 12),
                                     QtCore.Qt.AlignmentFlag.AlignLeft, tr("{off:+.0f} ms", off=off))
        painter.restore()
        painter.setOpacity(1.0)

    # ------------------------------------------------------------------ input
    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        x, y = event.position().x(), event.position().y()
        hx = self._header_x()
        if hx <= x < hx + TRACK_HEADER_W:
            track = self._track_at_y(y)
            if track is None:
                return
            idx = self._tracks().index(track)
            local = QtCore.QPoint(int(x - hx), int(y))
            fr = self._fader_rect(self._row_y(idx))
            if fr.adjusted(-2, -3, 2, 3).contains(local) and event.button() == QtCore.Qt.MouseButton.LeftButton:
                self._fader_drag = (track.id, track.volume_db, fr)
                self._fader_set(track, local.x(), fr)
                return
            for key, rect in self._header_buttons(self._row_y(idx)).items():
                if rect.contains(local):
                    if key == "arm" and not track.is_guide:
                        self.armToggled.emit(track.id)
                    elif key == "mute":
                        self.muteToggled.emit(track.id)
                    elif key == "solo":
                        self.soloToggled.emit(track.id)
                    self.update()
                    return
            self.selected_track_id = track.id
            self.trackSelected.emit(track.id)
            self.update()
            return

        cue = self._cue_hit(x, y)
        if cue is not None:
            self.selected_cue = cue.uid
            self.cueClicked.emit(cue.uid)
            self.update()
            return
        sec = self._sec_at_x(x)
        clip_id, take_id = self._clip_hit(x, y)
        if clip_id is not None and take_id is not None:
            self.takeSelected.emit(clip_id, take_id)
        self.set_playhead(sec)
        self.playheadMoved.emit(sec)
        track = self._track_at_y(y)
        if track is not None and track.id != self.selected_track_id:
            self.selected_track_id = track.id
            self.trackSelected.emit(track.id)
            self.update()

    def _fader_set(self, track: Track, local_x: int, fr: QtCore.QRect) -> None:
        db = round(fader_pos_to_db((local_x - fr.x()) / max(1, fr.width())) * 2.0) / 2.0  # 0.5 dB steps
        if abs(db) < 0.75:
            db = 0.0  # snap to unity
        if db != track.volume_db:
            track.volume_db = db
            self.volumeChanged.emit(track.id, db)
            self.update()

    def _fader_hit(self, x: float, y: float) -> Optional[Tuple[Track, QtCore.QRect, QtCore.QPoint]]:
        hx = self._header_x()
        if not (hx <= x < hx + TRACK_HEADER_W):
            return None
        track = self._track_at_y(y)
        if track is None:
            return None
        idx = self._tracks().index(track)
        fr = self._fader_rect(self._row_y(idx))
        local = QtCore.QPoint(int(x - hx), int(y))
        return (track, fr, local) if fr.adjusted(-2, -3, 2, 3).contains(local) else None

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        drag = getattr(self, "_fader_drag", None)
        if drag is None:
            return super().mouseMoveEvent(event)
        track = self.timeline.tracks.get(drag[0])
        if track is not None:
            self._fader_set(track, int(event.position().x() - self._header_x()), drag[2])

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        drag = getattr(self, "_fader_drag", None)
        self._fader_drag = None
        if drag is None:
            return super().mouseReleaseEvent(event)
        track = self.timeline.tracks.get(drag[0])
        if track is not None and track.volume_db != drag[1]:
            self.volumeCommitted.emit(track.id, drag[1], track.volume_db)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        cue = self._cue_hit(event.position().x(), event.position().y())
        if cue is not None:
            self.cueActivated.emit(cue.uid)
            return
        hit = self._fader_hit(event.position().x(), event.position().y())
        if hit is None:
            return super().mouseDoubleClickEvent(event)
        track = hit[0]
        old = track.volume_db
        self._fader_drag = None
        if old != 0.0:
            track.volume_db = 0.0
            self.volumeChanged.emit(track.id, 0.0)
            self.volumeCommitted.emit(track.id, old, 0.0)
            self.update()

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:  # noqa: N802
        hit = self._fader_hit(event.position().x(), event.position().y())
        if hit is not None:
            track = hit[0]
            old = track.volume_db
            step = 0.5 if event.angleDelta().y() > 0 else -0.5
            new = max(FADER_MIN_DB, min(FADER_MAX_DB, (old if old > FADER_MIN_DB else -40.0) + step))
            track.volume_db = new
            self.volumeChanged.emit(track.id, new)
            self.volumeCommitted.emit(track.id, old, new)
            self.update()
            event.accept()
            return
        if event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            self.set_zoom(1.0 if event.angleDelta().y() > 0 else -1.0)
            event.accept()
            return
        super().wheelEvent(event)


class ArrangeView(QtWidgets.QScrollArea):
    """Scrollable wrapper around the arrange canvas."""

    trackSelected = QtCore.Signal(int)
    playheadMoved = QtCore.Signal(float)
    armToggled = QtCore.Signal(int)
    muteToggled = QtCore.Signal(int)
    soloToggled = QtCore.Signal(int)
    takeSelected = QtCore.Signal(int, int)
    volumeChanged = QtCore.Signal(int, float)  # live while dragging
    volumeCommitted = QtCore.Signal(int, float, float)  # track, old dB, new dB (undo step)
    cueClicked = QtCore.Signal(str)
    cueActivated = QtCore.Signal(str)

    def __init__(self, timeline: Timeline, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.timeline = timeline
        self.selected_track_id: Optional[int] = None
        self.follow_playhead = True
        self.setWidgetResizable(False)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.viewport().setStyleSheet(f"background: {palette.BG_DEEP};")
        self.canvas = ArrangeCanvas(timeline, self)
        self.setWidget(self.canvas)
        self.canvas.trackSelected.connect(self._on_track_selected)
        self.canvas.playheadMoved.connect(self.playheadMoved.emit)
        self.canvas.armToggled.connect(self.armToggled.emit)
        self.canvas.muteToggled.connect(self.muteToggled.emit)
        self.canvas.soloToggled.connect(self.soloToggled.emit)
        self.canvas.takeSelected.connect(self.takeSelected.emit)
        self.canvas.volumeChanged.connect(self.volumeChanged.emit)
        self.canvas.volumeCommitted.connect(self.volumeCommitted.emit)
        self.canvas.cueClicked.connect(self.cueClicked.emit)
        self.canvas.cueActivated.connect(self.cueActivated.emit)
        # the sticky header column needs a repaint when scrolling horizontally
        self.horizontalScrollBar().valueChanged.connect(lambda _v: self.canvas.update())

    def _on_track_selected(self, track_id: int) -> None:
        self.selected_track_id = track_id
        self.trackSelected.emit(track_id)

    def refresh(self) -> None:
        self.canvas.timeline = self.timeline
        if self.selected_track_id is not None:
            self.canvas.selected_track_id = self.selected_track_id
        self.canvas.refresh()
        self.selected_track_id = self.canvas.selected_track_id

    def set_playhead(self, seconds: float, *, follow: bool = False) -> None:
        self.canvas.set_playhead(seconds)
        if follow and self.follow_playhead:
            x = int(self.canvas._x_of(seconds))
            bar = self.horizontalScrollBar()
            view_w = self.viewport().width()
            left = bar.value() + TRACK_HEADER_W
            if x > bar.value() + view_w - 40 or x < left:
                bar.setValue(max(0, x - TRACK_HEADER_W - int(view_w * 0.1)))

    def set_recording(self, rec: Optional[Tuple[int, float, float]]) -> None:
        self.canvas.set_recording(rec)

    def set_zoom(self, delta: float) -> None:
        self.canvas.set_zoom(delta)

    def set_loop_region(self, loop_in: Optional[float], loop_out: Optional[float]) -> None:
        self.canvas.set_loop_region(loop_in, loop_out)

    def set_lips(self, track) -> None:
        self.canvas.set_lips(track)

    def set_lips_visible(self, visible: bool) -> None:
        self.canvas.lips_visible = visible
        self.canvas._recompute_size()
        self.canvas.update()

    def set_sync_marks(self, clip_id: int, marks) -> None:
        self.canvas.set_sync_marks(clip_id, marks)

    def clear_sync_marks(self) -> None:
        self.canvas.sync_marks.clear()
        self.canvas.update()

    def set_fps(self, fps: float) -> None:
        self.canvas.fps = fps if fps and fps > 0 else 25.0
        self.canvas.update()

    def set_cues(self, cues) -> None:
        self.canvas.cues = cues if cues else None
        self.canvas._recompute_size()
        self.canvas.update()

    def set_cue_filter(self, character: Optional[str]) -> None:
        self.canvas.cue_filter = character
        self.canvas.update()

    def select_cue(self, uid: Optional[str]) -> None:
        self.canvas.selected_cue = uid
        self.canvas.update()

    def reveal(self, start: float, end: float) -> None:
        """Scroll so that [start, end] is in view."""
        bar = self.horizontalScrollBar()
        x0, x1 = int(self.canvas._x_of(start)), int(self.canvas._x_of(end))
        left = bar.value() + TRACK_HEADER_W
        right = bar.value() + self.viewport().width() - 30
        if x0 < left or x1 > right:
            bar.setValue(max(0, x0 - TRACK_HEADER_W - 80))


__all__ = ["ArrangeView", "DEFAULT_PPSS", "column_peaks"]
