"""Bottom transport bar: timecode, transport cluster, meters."""
from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from app.ui import palette
from app.ui.icons import icon
from app.ui.level_meter import LevelMeter
from app.i18n import tr


def timecode(seconds: float, fps: float) -> str:
    """HH:MM:SS:FF (non-drop-frame)."""
    seconds = max(0.0, seconds)
    fps_i = max(1, int(round(fps)))
    total_frames = int(seconds * fps + 1e-6)
    ff = total_frames % fps_i
    s = total_frames // fps_i
    return f"{s // 3600:02d}:{(s // 60) % 60:02d}:{s % 60:02d}:{ff:02d}"


class TimecodeDisplay(QtWidgets.QWidget):
    """Big timecode readout. Click: timecode <-> minutes:seconds."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(212, 54)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tr("Click to switch between timecode (frames) and seconds"))
        self._seconds = 0.0
        self.fps = 25.0
        self.show_tc = True
        self.recording = False

    def set_seconds(self, seconds: float) -> None:
        if abs(seconds - self._seconds) > 1e-4:
            self._seconds = seconds
            self.update()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        self.show_tc = not self.show_tc
        self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:  # noqa: N802
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        r = QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QtGui.QPen(palette.qcolor(palette.ACCENT_RECORD if self.recording else palette.BORDER), 1.2))
        p.setBrush(palette.qcolor(palette.BG_DEEP))
        p.drawRoundedRect(r, 10, 10)
        if self.show_tc:
            text = timecode(self._seconds, self.fps)
            sub = tr("TC · {fps:g} fps", fps=self.fps)
        else:
            m, s = divmod(max(0.0, self._seconds), 60.0)
            text = f"{int(m):02d}:{s:06.3f}"
            sub = tr("min : sec")
        f = QtGui.QFont("Consolas", 19, QtGui.QFont.Weight.Bold)
        p.setFont(f)
        p.setPen(palette.qcolor(palette.ACCENT_RECORD if self.recording else palette.BRAND_A))
        p.drawText(QtCore.QRectF(0, 4, r.width(), 32), QtCore.Qt.AlignmentFlag.AlignCenter, text)
        p.setFont(QtGui.QFont("Segoe UI", 7, QtGui.QFont.Weight.Bold))
        p.setPen(palette.qcolor(palette.TEXT_DIM))
        p.drawText(QtCore.QRectF(0, 34, r.width(), 14), QtCore.Qt.AlignmentFlag.AlignCenter, sub.upper())
        p.end()


class _Cluster(QtWidgets.QFrame):
    """Rounded container that groups transport buttons."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("cluster")
        self.setStyleSheet(
            f"QFrame#cluster {{ background: {palette.BG_PANEL}; border: 1px solid {palette.BORDER}; border-radius: 26px; }}"
        )
        self.lay = QtWidgets.QHBoxLayout(self)
        self.lay.setContentsMargins(8, 5, 8, 5)
        self.lay.setSpacing(4)

    def sep(self) -> None:
        line = QtWidgets.QFrame()
        line.setFixedSize(1, 24)
        line.setStyleSheet(f"background: {palette.BORDER_LIGHT};")
        self.lay.addSpacing(4)
        self.lay.addWidget(line)
        self.lay.addSpacing(4)


class TransportBar(QtWidgets.QFrame):
    playClicked = QtCore.Signal()
    stopClicked = QtCore.Signal()
    recordClicked = QtCore.Signal()
    armClicked = QtCore.Signal()
    bladeClicked = QtCore.Signal()
    markerClicked = QtCore.Signal()
    loopInClicked = QtCore.Signal()
    loopOutClicked = QtCore.Signal()
    loopToggleClicked = QtCore.Signal()
    punchClicked = QtCore.Signal()

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("transportBar")
        self.setFixedHeight(80)
        self.setStyleSheet(
            f"QFrame#transportBar {{ background: {palette.BG_TRANSPORT}; border-top: 1px solid {palette.BORDER}; }}"
        )
        self.tc = TimecodeDisplay(self)
        self._status = QtWidgets.QLabel(tr("Ready"))
        self._status.setStyleSheet(f"color: {palette.TEXT_DIM}; font-size: 10px;")
        self._status.setMaximumWidth(260)

        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(14, 10, 16, 10)
        layout.setSpacing(14)
        layout.addWidget(self.tc)
        layout.addStretch(1)

        cluster = _Cluster(self)
        self.btn_loop_in = self._icon_btn("bracket_l", tr("Loop in at the playhead  ["))
        self.btn_loop_out = self._icon_btn("bracket_r", tr("Loop out at the playhead  ]"))
        self.btn_loop = self._icon_btn("loop", tr("Loop on/off  \\"), checkable=True, active=palette.BRAND_A)
        self.btn_stop = self._icon_btn("stop", tr("Stop (press again: back to start)"))
        self.btn_play = self._round_btn("play", tr("Play / Pause  (Space)"), palette.ACCENT_PLAY)
        self.btn_record = self._round_btn("record", tr("Record from the playhead  (*)\nLoop on: cycle recording"), palette.ACCENT_RECORD, checkable=True)
        self.btn_punch = self._icon_btn("punch", tr("Punch-in: record the loop region once, with pre-roll  (P)"))
        self.btn_arm = self._icon_btn("mic", tr("Arm the selected track  (R)"), checkable=True, active=palette.ACCENT_ARM)
        self.btn_blade = self._icon_btn("blade", tr("Split the clip at the playhead  (B)"))
        self.btn_marker = self._icon_btn("marker", tr("Add a marker  (M)"))
        for w in (self.btn_loop_in, self.btn_loop_out, self.btn_loop):
            cluster.lay.addWidget(w)
        cluster.sep()
        for w in (self.btn_stop, self.btn_play, self.btn_record):
            cluster.lay.addWidget(w)
        cluster.sep()
        for w in (self.btn_punch, self.btn_arm, self.btn_blade, self.btn_marker):
            cluster.lay.addWidget(w)
        layout.addWidget(cluster)
        layout.addStretch(1)

        right = QtWidgets.QVBoxLayout()
        right.setSpacing(3)
        self.meter_in = LevelMeter("IN", self)
        self.meter_out = LevelMeter("OUT", self)
        right.addWidget(self.meter_in)
        right.addWidget(self.meter_out)
        self._status.hide()  # status lives in the status bar
        layout.addLayout(right)

        self.btn_play.clicked.connect(self.playClicked.emit)
        self.btn_stop.clicked.connect(self.stopClicked.emit)
        self.btn_record.clicked.connect(self.recordClicked.emit)
        self.btn_arm.clicked.connect(self.armClicked.emit)
        self.btn_blade.clicked.connect(self.bladeClicked.emit)
        self.btn_marker.clicked.connect(self.markerClicked.emit)
        self.btn_loop_in.clicked.connect(self.loopInClicked.emit)
        self.btn_loop_out.clicked.connect(self.loopOutClicked.emit)
        self.btn_loop.clicked.connect(self.loopToggleClicked.emit)
        self.btn_punch.clicked.connect(self.punchClicked.emit)

    # ------------------------------------------------------------------ buttons
    def _icon_btn(self, name: str, tooltip: str, *, checkable: bool = False, active: str | None = None) -> QtWidgets.QToolButton:
        btn = QtWidgets.QToolButton()
        btn.setIcon(icon(name, palette.TEXT_PRIMARY, 22, active_color=active))
        btn.setIconSize(QtCore.QSize(22, 22))
        btn.setToolTip(tooltip)
        btn.setCheckable(checkable)
        btn.setFixedSize(38, 38)
        btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(
            f"""
            QToolButton {{ background: transparent; border: none; border-radius: 19px; padding: 0px; }}
            QToolButton:hover {{ background: {palette.BG_HOVER}; }}
            QToolButton:checked {{ background: rgba(255, 138, 76, 0.14); }}
            """
        )
        return btn

    def _round_btn(self, name: str, tooltip: str, color: str, *, checkable: bool = False) -> QtWidgets.QToolButton:
        btn = QtWidgets.QToolButton()
        btn.setIcon(icon(name, "#ffffff", 22))
        btn.setIconSize(QtCore.QSize(22, 22))
        btn.setToolTip(tooltip)
        btn.setCheckable(checkable)
        btn.setFixedSize(46, 46)
        btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        c = QtGui.QColor(color)
        hover = c.lighter(115).name()
        btn.setStyleSheet(
            f"""
            QToolButton {{ background: {color}; border: none; border-radius: 23px; padding: 0px; }}
            QToolButton:hover {{ background: {hover}; }}
            QToolButton:checked {{ background: {color}; border: 3px solid #ffffff; }}
            """
        )
        return btn

    # ------------------------------------------------------------------ state
    def set_fps(self, fps: float) -> None:
        self.tc.fps = fps if fps and fps > 0 else 25.0
        self.tc.update()

    def set_time(self, seconds: float) -> None:
        self.tc.set_seconds(max(0.0, seconds))

    def set_recording(self, recording: bool) -> None:
        self.btn_record.blockSignals(True)
        self.btn_record.setChecked(recording)
        self.btn_record.blockSignals(False)
        self.tc.recording = recording
        self.tc.update()

    def set_playing(self, playing: bool) -> None:
        self.btn_play.setIcon(icon("pause" if playing else "play", "#ffffff", 22))

    def set_status(self, text: str) -> None:
        self._status.setText(self._status.fontMetrics().elidedText(text, QtCore.Qt.TextElideMode.ElideRight, 260))
        self._status.setToolTip(text)

    def set_armed(self, armed: bool) -> None:
        self.btn_arm.setChecked(armed)

    def set_loop_enabled(self, enabled: bool) -> None:
        self.btn_loop.setChecked(enabled)

    def set_loop_region(self, loop_in: float | None, loop_out: float | None) -> None:
        if loop_in is not None and loop_out is not None:
            self.btn_loop.setToolTip(tr("Loop {loop_in:.2f}s – {loop_out:.2f}s (toggle with \\)", loop_in=loop_in, loop_out=loop_out))
        else:
            self.btn_loop.setToolTip(tr("Loop on/off (set [ and ] first)"))


__all__ = ["TransportBar", "TimecodeDisplay", "timecode"]
