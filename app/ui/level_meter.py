"""Compact horizontal peak meter with peak-hold and a latching clip LED."""
from __future__ import annotations

import math
import time

from PySide6 import QtCore, QtGui, QtWidgets

from app.ui import palette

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
        self.setToolTip(f"{label} level (dBFS). Red LED = clipping — click to reset")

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
        r = self.rect()
        p.setFont(QtGui.QFont("Segoe UI", 7, QtGui.QFont.Weight.Bold))
        p.setPen(palette.qcolor(palette.TEXT_DIM))
        p.drawText(QtCore.QRect(0, 0, 24, r.height()), QtCore.Qt.AlignmentFlag.AlignVCenter, self._label)
        x0, w = 26, r.width() - 26 - 14
        bar = QtCore.QRect(x0, 3, w, r.height() - 6)
        p.fillRect(bar, palette.qcolor(palette.BG_DEEP))
        lvl_x = self._x(self._level_db, x0, w)
        grad = QtGui.QLinearGradient(x0, 0, x0 + w, 0)
        grad.setColorAt(0.0, QtGui.QColor("#3fbf6f"))
        grad.setColorAt(0.70, QtGui.QColor("#3fbf6f"))  # up to -18 dBFS: green
        grad.setColorAt(0.90, QtGui.QColor("#e8c547"))
        grad.setColorAt(1.0, QtGui.QColor("#e5484d"))
        p.fillRect(QtCore.QRect(x0, bar.y(), max(0, lvl_x - x0), bar.height()), QtGui.QBrush(grad))
        hold_x = self._x(self._hold_db, x0, w)
        if self._hold_db > MIN_DB:
            p.fillRect(QtCore.QRect(hold_x - 1, bar.y(), 2, bar.height()), QtGui.QColor("#ffffff"))
        # -18 / -6 dB ticks
        p.setPen(QtGui.QColor(255, 255, 255, 60))
        for db in (-18.0, -6.0):
            tx = self._x(db, x0, w)
            p.drawLine(tx, bar.y(), tx, bar.bottom())
        led = QtCore.QRect(r.width() - 10, 4, 8, r.height() - 8)
        p.fillRect(led, QtGui.QColor("#e5484d") if self._clipped else palette.qcolor(palette.BG_RAISED))
        p.end()


__all__ = ["LevelMeter"]
