"""Compact horizontal peak meter with peak-hold and a latching clip LED."""
from __future__ import annotations

import math
import time

from PySide6 import QtCore, QtGui, QtWidgets

from app.ui import palette
from app.i18n import tr

MIN_DB = -60.0


class LevelMeter(QtWidgets.QWidget):
    def __init__(self, label: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._label = label
        self._level_db = MIN_DB
        self._hold_db = MIN_DB
        self._hold_time = 0.0
        self._clipped = False
        self.setFixedSize(170, 16)
        self.setToolTip(tr("{label} level (dBFS). Red LED = clipping — click to reset", label=label))

    def set_peak(self, peak: float) -> None:
        db = 20.0 * math.log10(peak) if peak > 1e-6 else MIN_DB
        # fast attack, ~20 dB/s visual decay
        self._level_db = max(db, self._level_db - 0.7)
        now = time.monotonic()
        if db >= self._hold_db or now - self._hold_time > 1.5:
            self._hold_db = db
            self._hold_time = now
        if peak >= 0.989:  # ~ -0.1 dBFS
            self._clipped = True
        self.update()

    def reset(self) -> None:
        self._level_db = self._hold_db = MIN_DB
        self._clipped = False
        self.update()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        self._clipped = False
        self.update()

    def _x(self, db: float, x0: int, w: int) -> int:
        frac = (max(MIN_DB, min(0.0, db)) - MIN_DB) / -MIN_DB
        return x0 + int(frac * w)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:  # noqa: N802
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        r = self.rect()
        p.setFont(QtGui.QFont("Segoe UI", 7, QtGui.QFont.Weight.Bold))
        p.setPen(palette.qcolor(palette.TEXT_DIM))
        p.drawText(QtCore.QRect(0, 0, 26, r.height()), QtCore.Qt.AlignmentFlag.AlignVCenter, self._label)
        x0, w = 28, r.width() - 28 - 14
        bar = QtCore.QRectF(x0, 4, w, r.height() - 8)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(palette.qcolor(palette.BG_RAISED))
        p.drawRoundedRect(bar, 3, 3)
        lvl_x = self._x(self._level_db, x0, w)
        grad = QtGui.QLinearGradient(x0, 0, x0 + w, 0)
        grad.setColorAt(0.0, palette.qcolor(palette.SYNC_GOOD))
        grad.setColorAt(0.70, palette.qcolor(palette.SYNC_GOOD))  # up to -18 dBFS
        grad.setColorAt(0.88, palette.qcolor(palette.SYNC_CLOSE))
        grad.setColorAt(1.0, palette.qcolor(palette.SYNC_OFF))
        # segmented LED look: 3 px cells with 1 px gaps
        clip = QtGui.QPainterPath()
        for sx in range(x0, max(x0, lvl_x), 4):
            clip.addRect(QtCore.QRectF(sx, bar.y(), 3, bar.height()))
        p.setBrush(QtGui.QBrush(grad))
        p.drawPath(clip)
        hold_x = self._x(self._hold_db, x0, w)
        if self._hold_db > MIN_DB:
            p.fillRect(QtCore.QRectF(hold_x - 1, bar.y(), 2, bar.height()), QtGui.QColor("#ffffff"))
        led = QtCore.QRectF(r.width() - 10, r.height() / 2 - 4, 8, 8)
        p.setBrush(palette.qcolor(palette.SYNC_OFF) if self._clipped else palette.qcolor(palette.BG_HOVER))
        p.drawEllipse(led)
        p.end()


__all__ = ["LevelMeter"]
