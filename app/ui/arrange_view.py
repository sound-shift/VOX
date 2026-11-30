"""Arrange view — track lanes, waveforms, ruler, playhead.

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

TRACK_HEADER_W = 148
RULER_H = 34
TRACK_H = 76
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

    def __init__(self, timeline: Timeline, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.timeline = timeline
        self.selected_track_id: Optional[int] = None
        self.playhead_sec = 0.0
        self.pps = DEFAULT_PPSS
        self.loop_in: Optional[float] = None
        self.loop_out: Optional[float] = None
        self.recording: Optional[Tuple[int, float, float]] = None  # (track_id, start, end)
        self.setMouseTracking(True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._recompute_size()

    # ------------------------------------------------------------------ state
    def refresh(self) -> None:
        if self.selected_track_id is None and self.timeline.tracks:
            self.selected_track_id = next(iter(self.timeline.tracks))
        self._recompute_size()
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
        self.update(QtCore.QRect(old_x - 8, 0, 16, h))
        self.update(QtCore.QRect(new_x - 8, 0, 16, h))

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
        if self.recording is not None:
            end = max(end, self.recording[2] + 10.0)
        return end

    def _recompute_size(self) -> None:
        track_count = max(1, len(self.timeline.tracks))
        width = TRACK_HEADER_W + int(self._content_duration() * self.pps) + 200
        height = RULER_H + track_count * TRACK_H + 12
        self.setMinimumSize(width, height)
        self.resize(max(width, self.width() if self.width() < width else width), height)

    # ------------------------------------------------------------------ geometry
    def _tracks(self) -> List[Track]:
        return list(self.timeline.tracks.values())

    def _track_at_y(self, y: float) -> Optional[Track]:
        if y < RULER_H:
            return None
        idx = int((y - RULER_H) // TRACK_H)
        tracks = self._tracks()
        return tracks[idx] if 0 <= idx < len(tracks) else None

    def _sec_at_x(self, x: float) -> float:
        return max(0.0, (x - TRACK_HEADER_W) / self.pps)

    @staticmethod
    def _fader_rect(y0: int) -> QtCore.QRect:
        return QtCore.QRect(80, y0 + 52, TRACK_HEADER_W - 90, 14)

    @staticmethod
    def _header_buttons(y0: int) -> Dict[str, QtCore.QRect]:
        return {
            "arm": QtCore.QRect(10, y0 + 10, 26, 22),
            "mute": QtCore.QRect(10, y0 + 36, 26, 22),
            "solo": QtCore.QRect(40, y0 + 36, 26, 22),
        }

    def _clip_hit(self, x: float, y: float) -> tuple[Optional[int], Optional[int]]:
        track = self._track_at_y(y)
        if track is None or x < TRACK_HEADER_W:
            return None, None
        sec = self._sec_at_x(x)
        idx = self._tracks().index(track)
        y0 = RULER_H + idx * TRACK_H
        rel_y = y - (y0 + 8)
        lane_h = TRACK_H - 16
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
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        exposed = event.rect()
        painter.fillRect(exposed, palette.qcolor(palette.BG_DEEP))
        vis_x0, vis_x1 = exposed.left(), exposed.right() + 1
        sec0 = max(0.0, (vis_x0 - TRACK_HEADER_W) / self.pps)
        sec1 = max(0.0, (vis_x1 - TRACK_HEADER_W) / self.pps)
        h = self.height()
        sr = self.timeline.sample_rate

        tracks = self._tracks()
        any_solo = any(t.solo for t in tracks)
        # 1) lane backgrounds
        for idx, track in enumerate(tracks):
            y0 = RULER_H + idx * TRACK_H
            if y0 > exposed.bottom() or y0 + TRACK_H < exposed.top():
                continue
            painter.fillRect(
                max(TRACK_HEADER_W, vis_x0), y0, vis_x1 - max(TRACK_HEADER_W, vis_x0), TRACK_H,
                palette.qcolor(palette.BG_PANEL if idx % 2 == 0 else palette.BG_DEEP),
            )
        # 2) grid under the clips
        step = self._grid_step()
        grid_t = int(sec0 // step) * step
        grid_marks = []
        while grid_t <= sec1 + step:
            major = abs((grid_t / (step * 5)) - round(grid_t / (step * 5))) < 1e-6
            grid_marks.append((grid_t, major))
            x = int(self._x_of(grid_t))
            painter.setPen(palette.qcolor(palette.GRID_MAJOR if major else palette.GRID_MINOR))
            painter.drawLine(x, RULER_H, x, h)
            grid_t += step
        # 3) clips
        for idx, track in enumerate(tracks):
            y0 = RULER_H + idx * TRACK_H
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
                y0 = RULER_H + ids.index(rec_track) * TRACK_H
                rx0, rx1 = self._x_of(rs), self._x_of(max(rs, re_))
                painter.fillRect(QtCore.QRectF(rx0, y0 + 8, max(2.0, rx1 - rx0), TRACK_H - 16), QtGui.QColor(229, 72, 77, 90))
                painter.setPen(QtGui.QPen(QtGui.QColor("#e5484d"), 1))
                painter.drawRect(QtCore.QRectF(rx0, y0 + 8, max(2.0, rx1 - rx0), TRACK_H - 16))

        # ruler
        painter.fillRect(vis_x0, 0, vis_x1 - vis_x0, RULER_H, palette.qcolor(palette.BG_HEADER))
        painter.setFont(QtGui.QFont("Segoe UI", 8))
        for grid_t, major in grid_marks:
            x = int(self._x_of(grid_t))
            painter.setPen(palette.qcolor(palette.GRID_MAJOR if major else palette.GRID_MINOR))
            painter.drawLine(x, RULER_H - (10 if major else 5), x, RULER_H)
            if major:
                painter.setPen(palette.qcolor(palette.TEXT_DIM))
                painter.drawText(x + 4, 20, self._fmt_time(grid_t))
        painter.setPen(palette.qcolor(palette.BORDER))
        painter.drawLine(vis_x0, RULER_H, vis_x1, RULER_H)

        if self.loop_in is not None and self.loop_out is not None and self.loop_out > self.loop_in:
            lx0, lx1 = self._x_of(self.loop_in), self._x_of(self.loop_out)
            painter.fillRect(int(lx0), RULER_H, int(lx1 - lx0), h - RULER_H, QtGui.QColor(255, 180, 60, 28))
            painter.fillRect(int(lx0), RULER_H - 6, int(lx1 - lx0), 6, QtGui.QColor(255, 180, 60, 160))
            painter.setPen(QtGui.QPen(palette.qcolor(palette.ACCENT_ORANGE), 1))
            painter.drawLine(int(lx0), RULER_H, int(lx0), h)
            painter.drawLine(int(lx1), RULER_H, int(lx1), h)

        painter.setPen(QtGui.QPen(palette.qcolor(palette.ACCENT_VIOLET), 1, QtCore.Qt.PenStyle.DashLine))
        for marker in self.timeline.markers.values():
            mx = self._x_of(marker.position)
            if vis_x0 - 60 <= mx <= vis_x1:
                painter.drawLine(int(mx), RULER_H, int(mx), h)
                painter.drawText(int(mx) + 3, RULER_H - 8, marker.name)

        # headers last so they cover anything scrolled underneath
        self._paint_headers(painter, tracks, exposed)

        ph_x = self._x_of(self.playhead_sec)
        if vis_x0 - 8 <= ph_x <= vis_x1 + 8:
            painter.setPen(QtGui.QPen(palette.qcolor(palette.ACCENT_ORANGE), 2))
            painter.drawLine(int(ph_x), 0, int(ph_x), h)
            painter.setBrush(palette.qcolor(palette.ACCENT_ORANGE))
            painter.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(ph_x - 6, 0), QtCore.QPointF(ph_x + 6, 0), QtCore.QPointF(ph_x, 10)]))

        if not tracks:
            painter.setPen(palette.qcolor(palette.TEXT_DIM))
            painter.drawText(TRACK_HEADER_W + 20, RULER_H + 40, "Arm a track (R) and hit Record — or Import audio")
        painter.end()

    def _grid_step(self) -> float:
        for step in (0.1, 0.5, 1.0, 5.0, 10.0, 30.0, 60.0, 300.0, 600.0):
            if step * self.pps >= 40:
                return step
        return 1800.0

    @staticmethod
    def _fmt_time(t: float) -> str:
        if t >= 60:
            return f"{int(t // 60)}:{int(t % 60):02d}"
        return f"{t:g}s"

    def _paint_headers(self, painter: QtGui.QPainter, tracks: List[Track], exposed: QtCore.QRect) -> None:
        # The header column is drawn at the left of the *viewport*, so it stays visible while scrolling.
        hx = self._header_x()
        if exposed.right() < hx or exposed.left() > hx + TRACK_HEADER_W:
            return
        painter.save()
        painter.translate(hx, 0)
        painter.fillRect(0, 0, TRACK_HEADER_W, RULER_H, palette.qcolor(palette.BG_HEADER))
        any_solo = any(t.solo for t in tracks)
        for idx, track in enumerate(tracks):
            y0 = RULER_H + idx * TRACK_H
            selected = track.id == self.selected_track_id
            painter.fillRect(0, y0, TRACK_HEADER_W, TRACK_H, palette.qcolor(palette.BG_RAISED if selected else palette.BG_TRACK))
            painter.setPen(palette.qcolor(palette.BORDER))
            painter.drawLine(0, y0 + TRACK_H - 1, TRACK_HEADER_W, y0 + TRACK_H - 1)
            btns = self._header_buttons(y0)
            states = {
                "arm": (track.armed, palette.ACCENT_ARM if not track.is_guide else palette.BG_HEADER, "R"),
                "mute": (track.muted, "#4a8fe7", "M"),
                "solo": (track.solo, "#e8c547", "S"),
            }
            for key, rect in btns.items():
                on, color, text = states[key]
                if key == "arm" and track.is_guide:
                    continue
                painter.setPen(QtCore.Qt.PenStyle.NoPen)
                painter.setBrush(palette.qcolor(color if on else palette.BG_HEADER))
                painter.drawRoundedRect(rect, 5, 5)
                painter.setPen(palette.qcolor("#000" if on else palette.TEXT_SECONDARY))
                painter.setFont(QtGui.QFont("Segoe UI", 8, QtGui.QFont.Weight.Bold))
                painter.drawText(rect, QtCore.Qt.AlignmentFlag.AlignCenter, text)
            painter.fillRect(72, y0 + 12, 3, TRACK_H - 24, palette.qcolor(track.color))
            painter.setPen(palette.qcolor(palette.TEXT_PRIMARY if selected else palette.TEXT_SECONDARY))
            painter.setFont(QtGui.QFont("Segoe UI", 9, QtGui.QFont.Weight.DemiBold if selected else QtGui.QFont.Weight.Normal))
            name_rect = QtCore.QRect(80, y0 + 10, TRACK_HEADER_W - 84, 18)
            painter.drawText(name_rect, QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter,
                             painter.fontMetrics().elidedText(track.name, QtCore.Qt.TextElideMode.ElideRight, name_rect.width()))
            painter.setPen(palette.qcolor(palette.TEXT_DIM))
            painter.setFont(QtGui.QFont("Segoe UI", 7))
            info = "guide · dry" if track.is_guide else ("FX on" if track.monitor_processed else "dry")
            if track.muted or (any_solo and not track.solo):
                info += " · silent"
            painter.drawText(80, y0 + 44, info)
            # volume fader
            fr = self._fader_rect(y0)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(palette.qcolor(palette.BG_HEADER))
            painter.drawRoundedRect(fr, 3, 3)
            pos = fader_db_to_pos(track.volume_db)
            fill = QtCore.QRect(fr.x(), fr.y(), int(fr.width() * pos), fr.height())
            painter.setBrush(palette.qcolor(track.color))
            painter.setOpacity(0.55)
            painter.drawRoundedRect(fill, 3, 3)
            painter.setOpacity(1.0)
            unity_x = fr.x() + int(fr.width() * fader_db_to_pos(0.0))
            painter.setPen(palette.qcolor(palette.TEXT_DIM))
            painter.drawLine(unity_x, fr.y() + 1, unity_x, fr.bottom() - 1)
            painter.setPen(palette.qcolor(palette.TEXT_PRIMARY))
            painter.setFont(QtGui.QFont("Segoe UI", 7))
            label = "-inf" if track.volume_db <= FADER_MIN_DB else f"{track.volume_db:+.1f} dB"
            painter.drawText(fr, QtCore.Qt.AlignmentFlag.AlignCenter, label)
        painter.setPen(palette.qcolor(palette.BORDER))
        painter.drawLine(TRACK_HEADER_W - 1, 0, TRACK_HEADER_W - 1, self.height())
        painter.restore()

    def _header_x(self) -> int:
        scroll = self.parentWidget()
        area = scroll.parentWidget() if scroll is not None else None
        if isinstance(area, QtWidgets.QScrollArea):
            return area.horizontalScrollBar().value()
        return 0

    def _paint_clip(self, painter, track, clip, y0, selected, dimmed, vis_x0, vis_x1, sr) -> None:
        x_start = self._x_of(clip.start)
        clip_w = max(4.0, (clip.end - clip.start) * self.pps)
        clip_rect = QtCore.QRectF(x_start, y0 + 8, clip_w, TRACK_H - 16)
        takes = clip.takes
        take_count = max(1, len(takes))
        lane_h = clip_rect.height() / take_count
        spp = sr / self.pps
        for lane_idx, take in enumerate(takes):
            if not take.has_audio():
                continue
            lane_rect = QtCore.QRectF(clip_rect.x(), clip_rect.y() + lane_idx * lane_h, clip_rect.width(), lane_h - 1)
            is_active = take.active
            wave_color = palette.WAVE_ARMED if track.armed else palette.WAVE_FILL
            fill = wave_color if (is_active and selected) else palette.WAVE_FILL_DIM
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(palette.qcolor(fill))
            painter.setOpacity((0.35 if is_active else 0.15) * (0.5 if dimmed else 1.0))
            painter.drawRoundedRect(lane_rect, 3, 3)
            painter.setOpacity(0.45 if dimmed else 1.0)
            if take_count > 1:
                painter.setPen(palette.qcolor(palette.TEXT_DIM))
                painter.setFont(QtGui.QFont("Segoe UI", 7, QtGui.QFont.Weight.Bold))
                painter.drawText(int(lane_rect.x()) + 3, int(lane_rect.y()) + 10, chr(ord("A") + lane_idx % 26))
            inner = lane_rect.adjusted(0, 2, 0, -2)
            px0 = int(max(inner.left(), vis_x0))
            px1 = int(min(inner.right(), vis_x1))
            if px1 > px0:
                col0 = int(px0 - x_start)
                col1 = int(px1 - x_start)
                peaks = column_peaks(take.data, spp, col0, col1)
                mid = inner.center().y()
                max_h = max(1.0, inner.height() / 2 - 1)
                hh = np.minimum(peaks, 1.0) * max_h
                xs = np.arange(px0, px0 + len(hh))
                lines = [QtCore.QLineF(float(x), mid - float(v), float(x), mid + float(v)) for x, v in zip(xs, hh) if v > 0.3]
                painter.setPen(QtGui.QPen(palette.qcolor(wave_color if is_active else palette.WAVE_FILL_DIM), 1))
                if lines:
                    painter.drawLines(lines)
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
            fr = self._fader_rect(RULER_H + idx * TRACK_H)
            if fr.adjusted(-2, -3, 2, 3).contains(local) and event.button() == QtCore.Qt.MouseButton.LeftButton:
                self._fader_drag = (track.id, track.volume_db, fr)
                self._fader_set(track, local.x(), fr)
                return
            for key, rect in self._header_buttons(RULER_H + idx * TRACK_H).items():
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
        fr = self._fader_rect(RULER_H + idx * TRACK_H)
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


__all__ = ["ArrangeView", "DEFAULT_PPSS", "column_peaks"]
