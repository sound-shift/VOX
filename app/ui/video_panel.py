"""Picture panel for ADR / dubbing: video with timecode burn-in, REC badge, lip meter, ADR streamers
and the line being dubbed, with a wipe that shows where in the line the actor should be."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Optional

from PySide6 import QtCore, QtGui, QtWidgets

from app.ui import palette
from app.ui.icons import icon, pixmap
from app.ui.transport_bar import timecode
from app.i18n import tr

STREAMER_SEC = 2.0  # a streamer crosses the picture in the 2 s before the line starts


class _Overlay(QtWidgets.QGraphicsObject):
    """Everything drawn over the picture, in view coordinates of the video rect."""

    def __init__(self) -> None:
        super().__init__()
        self.rect = QtCore.QRectF(0, 0, 640, 360)
        self.seconds = 0.0
        self.fps = 25.0
        self.recording = False
        self.lip: Optional[float] = None
        self.streamer_target: Optional[float] = None
        self.show_tc = True
        # the line on screen: dict(text, character, color, fraction (None = coming up), countdown)
        self.cue: Optional[dict] = None
        self.setZValue(10)

    def boundingRect(self) -> QtCore.QRectF:  # noqa: N802
        return self.rect.adjusted(-2, -2, 2, 2)

    def paint(self, p: QtGui.QPainter, option, widget=None) -> None:
        r = self.rect
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        # ADR streamer: a vertical band sweeping left -> right, white flash at the cue
        if self.streamer_target is not None:
            dt = self.streamer_target - self.seconds
            if 0.0 < dt <= STREAMER_SEC:
                x = r.left() + r.width() * (1.0 - dt / STREAMER_SEC)
                g = QtGui.QLinearGradient(x - 26, 0, x, 0)
                g.setColorAt(0.0, QtGui.QColor(255, 255, 255, 0))
                g.setColorAt(1.0, QtGui.QColor(255, 255, 255, 200))
                p.fillRect(QtCore.QRectF(x - 26, r.top(), 26, r.height()), QtGui.QBrush(g))
                p.fillRect(QtCore.QRectF(x - 2, r.top(), 4, r.height()), QtGui.QColor(255, 255, 255, 235))
            elif -1.0 / max(self.fps, 1.0) < dt <= 0.0:
                p.fillRect(r, QtGui.QColor(255, 255, 255, 110))  # punch flash on the cue frame
        if self.show_tc:
            tc = timecode(self.seconds, self.fps)
            p.setFont(QtGui.QFont("Consolas", 11, QtGui.QFont.Weight.Bold))
            w = p.fontMetrics().horizontalAdvance(tc) + 16
            box = QtCore.QRectF(r.left() + 10, r.top() + 10, w, 24)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(QtGui.QColor(0, 0, 0, 150))
            p.drawRoundedRect(box, 6, 6)
            p.setPen(QtGui.QColor("#ffffff"))
            p.drawText(box, QtCore.Qt.AlignmentFlag.AlignCenter, tc)
        if self.recording:
            box = QtCore.QRectF(r.right() - 74, r.top() + 10, 64, 24)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(palette.qcolor(palette.ACCENT_RECORD))
            p.drawRoundedRect(box, 12, 12)
            p.setBrush(QtGui.QColor("#ffffff"))
            p.drawEllipse(QtCore.QPointF(box.left() + 14, box.center().y()), 4, 4)
            p.setPen(QtGui.QColor("#ffffff"))
            p.setFont(QtGui.QFont("Segoe UI", 8, QtGui.QFont.Weight.Black))
            p.drawText(box.adjusted(18, 0, 0, 0), QtCore.Qt.AlignmentFlag.AlignCenter, tr("REC"))
        if self.cue is not None:
            self._paint_cue(p, r)
        if self.lip is not None:
            # lip meter: how open the on-screen mouth is right now
            bw = min(180.0, r.width() * 0.3)
            track = QtCore.QRectF(r.left() + 10, r.bottom() - 22, bw, 8)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(QtGui.QColor(0, 0, 0, 140))
            p.drawRoundedRect(track.adjusted(-30, -6, 6, 6), 8, 8)
            p.drawPixmap(QtCore.QPointF(track.left() - 26, track.top() - 4), pixmap("lips", palette.ACCENT_LIPS, 16))
            p.setBrush(QtGui.QColor(255, 255, 255, 40))
            p.drawRoundedRect(track, 4, 4)
            p.setBrush(palette.qcolor(palette.ACCENT_LIPS))
            p.drawRoundedRect(QtCore.QRectF(track.left(), track.top(), track.width() * max(0.02, min(1.0, self.lip)), track.height()), 4, 4)


    def _paint_cue(self, p: QtGui.QPainter, r: QtCore.QRectF) -> None:
        from app.cues.karaoke import chars_spoken

        cue = self.cue
        text = cue.get("text") or ""
        if not text:
            return
        upcoming = cue.get("fraction") is None
        font = QtGui.QFont("Segoe UI")
        font.setPixelSize(int(max(13, min(30, r.height() / 17))))
        font.setWeight(QtGui.QFont.Weight.DemiBold)
        max_w = r.width() * 0.84
        layout = QtGui.QTextLayout(text, font)
        opt = QtGui.QTextOption()
        opt.setWrapMode(QtGui.QTextOption.WrapMode.WordWrap)
        opt.setAlignment(QtCore.Qt.AlignmentFlag.AlignHCenter)
        layout.setTextOption(opt)
        layout.beginLayout()
        lines, y = [], 0.0
        while len(lines) < 3:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(max_w)
            line.setPosition(QtCore.QPointF(0, y))
            y += line.height()
            lines.append(line)
        layout.endLayout()
        if not lines:
            return
        text_w = max(ln.naturalTextWidth() for ln in lines)
        name = (cue.get("character") or "").upper()
        name_font = QtGui.QFont("Segoe UI")
        name_font.setPixelSize(int(max(10, font.pixelSize() * 0.55)))
        name_font.setWeight(QtGui.QFont.Weight.Black)
        name_font.setLetterSpacing(QtGui.QFont.SpacingType.AbsoluteSpacing, 1.2)
        name_h = (QtGui.QFontMetricsF(name_font).height() + 4) if (name or upcoming) else 0
        pad = max(10.0, font.pixelSize() * 0.55)
        box_w = min(r.width() - 20, text_w + pad * 2 + 8)
        box_h = y + name_h + pad * 1.4
        bottom = r.bottom() - (40 if self.lip is not None else 14)
        box = QtCore.QRectF(r.center().x() - box_w / 2, bottom - box_h, box_w, box_h)
        color = QtGui.QColor(cue.get("color") or "#ffffff")

        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(QtGui.QColor(8, 10, 14, 150 if upcoming else 185))
        p.drawRoundedRect(box, 10, 10)
        p.setBrush(color)
        p.drawRoundedRect(QtCore.QRectF(box.left() + 5, box.top() + 9, 3, box.height() - 18), 1.5, 1.5)

        ty = box.top() + pad * 0.7
        if name_h:
            p.setFont(name_font)
            label = name
            if upcoming and cue.get("countdown") is not None:
                label = (name + "   " if name else "") + tr("IN {t:.1f} s", t=cue['countdown'])
            p.setPen(color if not upcoming else QtGui.QColor(255, 255, 255, 150))
            p.drawText(QtCore.QRectF(box.left() + pad, ty - 2, box.width() - pad * 2, name_h),
                       QtCore.Qt.AlignmentFlag.AlignHCenter | QtCore.Qt.AlignmentFlag.AlignTop, label)
            ty += name_h
        origin = QtCore.QPointF(r.center().x() - max_w / 2, ty)
        p.setPen(QtGui.QColor(255, 255, 255, 140 if upcoming else 235))
        layout.draw(p, origin)
        frac = cue.get("fraction")
        if frac:
            k = chars_spoken(text, frac)
            p.save()
            p.setPen(palette.qcolor(palette.BRAND_A))
            for ln in lines:
                start, end = ln.textStart(), ln.textStart() + ln.textLength()
                if k <= start:
                    break
                xr = ln.cursorToX(min(k, end))
                x_end = xr[0] if isinstance(xr, tuple) else xr
                x_beg = ln.cursorToX(start)
                x_beg = x_beg[0] if isinstance(x_beg, tuple) else x_beg
                clip = QtCore.QRectF(origin.x() + x_beg, origin.y() + ln.y(), max(0.0, x_end - x_beg), ln.height())
                p.setClipRect(clip)
                layout.draw(p, origin)
            p.restore()


class _View(QtWidgets.QGraphicsView):
    clicked = QtCore.Signal(float)  # fraction of the width
    resized = QtCore.Signal()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        self.clicked.emit(event.position().x() / max(1.0, self.viewport().width()))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.resized.emit()


class VideoPanel(QtWidgets.QFrame):
    """Picture lock preview synced with the transport."""

    importRequested = QtCore.Signal()
    seekRequested = QtCore.Signal(float)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("videoPanel")
        self.setStyleSheet(f"QFrame#videoPanel {{ background: {palette.BG_DEEP}; border-bottom: 1px solid {palette.BORDER}; }}")
        self._path: Optional[Path] = None
        self._adr_mode = False
        self._player = None
        self._item = None
        self._build_ui()
        self.setVisible(False)

    def _build_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(8)

        header = QtWidgets.QHBoxLayout()
        ic = QtWidgets.QLabel()
        ic.setPixmap(pixmap("film", palette.TEXT_DIM, 16))
        title = QtWidgets.QLabel(tr("PICTURE"))
        title.setObjectName("sectionTitle")
        self.lbl_time = QtWidgets.QLabel("")
        self.lbl_time.setStyleSheet(f"color: {palette.TEXT_DIM}; font-family: Consolas, monospace; font-size: 11px;")
        self.lbl_file = QtWidgets.QLabel(tr("No video loaded"))
        self.lbl_file.setStyleSheet(
            f"color: {palette.TEXT_SECONDARY}; font-size: 11px; background: {palette.BG_RAISED};"
            f" border: 1px solid {palette.BORDER}; border-radius: 10px; padding: 2px 10px;"
        )
        header.addWidget(ic)
        header.addWidget(title)
        header.addSpacing(10)
        header.addWidget(self.lbl_time)
        header.addStretch(1)
        header.addWidget(self.lbl_file)
        self.btn_import = QtWidgets.QPushButton(tr("Import video"))
        self.btn_import.setIcon(icon("film", "#ffffff", 16))
        self.btn_import.setObjectName("primaryBtn")
        self.btn_import.clicked.connect(self.importRequested.emit)
        header.addWidget(self.btn_import)
        layout.addLayout(header)

        self._stack = QtWidgets.QStackedWidget(self)
        self._placeholder = QtWidgets.QFrame()
        self._placeholder.setStyleSheet(
            f"QFrame {{ background: {palette.BG_PANEL}; border: 1px dashed {palette.BORDER_LIGHT}; border-radius: 14px; }}"
        )
        ph_layout = QtWidgets.QVBoxLayout(self._placeholder)
        ph_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        ph_icon = QtWidgets.QLabel()
        ph_icon.setPixmap(pixmap("film", palette.TEXT_DIM, 40))
        ph_icon.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        ph_icon.setStyleSheet("border: none; background: transparent;")
        ph_text = QtWidgets.QLabel(
            tr("Drop in the picture you are dubbing\n"
            "VOX plays it in sync, reads the lips and shows streamers before every line.")
        )
        ph_text.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        ph_text.setWordWrap(True)
        ph_text.setStyleSheet(f"color: {palette.TEXT_SECONDARY}; font-size: 12px; border: none; background: transparent;")
        ph_layout.addWidget(ph_icon)
        ph_layout.addWidget(ph_text)
        self._stack.addWidget(self._placeholder)

        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
            from PySide6.QtMultimediaWidgets import QGraphicsVideoItem

            self._scene = QtWidgets.QGraphicsScene(self)
            self._view = _View(self._scene)
            self._view.setBackgroundBrush(QtGui.QColor("#000000"))
            self._view.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
            self._view.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self._view.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self._view.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
            self._view.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            self._view.setMinimumHeight(220)
            self._view.setStyleSheet("border-radius: 12px;")
            self._item = QGraphicsVideoItem()
            self._scene.addItem(self._item)
            self.overlay = _Overlay()
            self._scene.addItem(self.overlay)
            self._player = QMediaPlayer(self)
            self._audio = QAudioOutput(self)
            self._player.setAudioOutput(self._audio)
            self._player.setVideoOutput(self._item)
            self._item.nativeSizeChanged.connect(lambda _s: self._fit())
            self._view.resized.connect(self._fit)
            self._view.clicked.connect(self._on_click)
            self._stack.addWidget(self._view)
        except Exception:
            self.overlay = _Overlay()
            fallback = QtWidgets.QLabel(tr("Video preview needs PySide6 QtMultimedia.\nADR audio still works via the Picture Lock track."))
            fallback.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            self._stack.addWidget(fallback)

        layout.addWidget(self._stack, stretch=1)
        self.setMinimumHeight(270)

    # ------------------------------------------------------------------ layout
    def _fit(self) -> None:
        if self._item is None:
            return
        vw, vh = self._view.viewport().width(), self._view.viewport().height()
        native = self._item.nativeSize()
        if native.isEmpty():
            native = QtCore.QSizeF(16, 9)
        scale = min(vw / native.width(), vh / native.height())
        w, h = native.width() * scale, native.height() * scale
        x, y = (vw - w) / 2, (vh - h) / 2
        self._item.setSize(QtCore.QSizeF(w, h))
        self._item.setPos(x, y)
        self._scene.setSceneRect(0, 0, vw, vh)
        self.overlay.prepareGeometryChange()
        self.overlay.rect = QtCore.QRectF(x, y, w, h)
        self.overlay.update()

    def _on_click(self, frac: float) -> None:
        if self._player is not None and self._path is not None:
            duration_ms = self._player.duration()
            if duration_ms > 0:
                self.seekRequested.emit(max(0.0, min(duration_ms / 1000.0, frac * duration_ms / 1000.0)))

    # ------------------------------------------------------------------ API
    def set_adr_mode(self, enabled: bool) -> None:
        self._adr_mode = enabled
        if enabled and self._path is None:
            self.setVisible(True)
            self._stack.setCurrentWidget(self._placeholder)
        elif not enabled and self._path is None:
            self.setVisible(False)

    def load(self, path: Path) -> None:
        self._path = path.resolve()
        self.lbl_file.setText(self._path.name)
        self.setVisible(True)
        if self._player is not None:
            self._player.setSource(QtCore.QUrl.fromLocalFile(str(self._path)))
            self._stack.setCurrentWidget(self._view)
            QtCore.QTimer.singleShot(0, self._fit)

    def clear(self) -> None:
        self._path = None
        self.lbl_file.setText(tr("No video loaded"))
        self.set_lip(None)
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QtCore.QUrl())
            self._stack.setCurrentWidget(self._placeholder)
        if not self._adr_mode:
            self.setVisible(False)

    def seek(self, seconds: float) -> None:
        if self._player is not None:
            # round up: a frame at 41.7 ms (23.976 fps) must not show the frame before it
            self._player.setPosition(int(math.ceil(max(0.0, seconds) * 1000 - 1e-6)))
        self.set_time_label(seconds)

    def position_sec(self) -> float:
        if self._player is None:
            return 0.0
        return self._player.position() / 1000.0

    def has_video(self) -> bool:
        return self._player is not None and self._path is not None

    def set_fps(self, fps: float) -> None:
        self.overlay.fps = fps if fps and fps > 0 else 25.0

    def set_time_label(self, seconds: float) -> None:
        seconds = max(0.0, seconds)
        self.lbl_time.setText(timecode(seconds, self.overlay.fps))
        if abs(self.overlay.seconds - seconds) > 1e-4:
            self.overlay.seconds = seconds
            self.overlay.update()

    def set_recording(self, recording: bool) -> None:
        self.overlay.recording = recording
        self.overlay.update()

    def set_lip(self, value: Optional[float]) -> None:
        self.overlay.lip = value
        self.overlay.update()

    def set_cue(self, cue: Optional[dict]) -> None:
        """The line shown over the picture (see _Overlay.cue); None hides it."""
        if cue != self.overlay.cue:
            self.overlay.cue = cue
            self.overlay.update()

    def streamer_target(self) -> Optional[float]:
        return self.overlay.streamer_target

    def set_streamer(self, target_sec: Optional[float]) -> None:
        """Show a streamer that ends (with a flash) exactly at *target_sec*; None = off."""
        self.overlay.streamer_target = target_sec
        self.overlay.update()

    def play(self) -> None:
        if self._player is not None:
            self._player.play()

    def pause(self) -> None:
        if self._player is not None:
            self._player.pause()

    def stop(self) -> None:
        if self._player is not None:
            self._player.stop()

    def set_muted(self, muted: bool) -> None:
        if self._player is not None and hasattr(self, "_audio"):
            self._audio.setMuted(muted)

    @property
    def path(self) -> Optional[Path]:
        return self._path


__all__ = ["VideoPanel", "STREAMER_SEC"]
