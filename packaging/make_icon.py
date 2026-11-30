"""Draw the VOX icon (packaging/vox.ico + app/ui/vox.png). Run once; the results are committed."""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

ROOT = Path(__file__).resolve().parent.parent


def draw(size: int) -> QtGui.QImage:
    img = QtGui.QImage(size, size, QtGui.QImage.Format.Format_ARGB32)
    img.fill(QtCore.Qt.GlobalColor.transparent)
    p = QtGui.QPainter(img)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    r = QtCore.QRectF(0, 0, size, size).adjusted(size * 0.04, size * 0.04, -size * 0.04, -size * 0.04)
    grad = QtGui.QLinearGradient(r.topLeft(), r.bottomRight())
    grad.setColorAt(0.0, QtGui.QColor("#ff8a4c"))
    grad.setColorAt(1.0, QtGui.QColor("#e0482a"))
    p.setPen(QtCore.Qt.PenStyle.NoPen)
    p.setBrush(grad)
    p.drawRoundedRect(r, size * 0.22, size * 0.22)
    # a "V" made of waveform bars
    bars = [0.92, 0.80, 0.68, 0.56, 0.44, 0.32, 0.22, 0.32, 0.44, 0.56, 0.68, 0.80, 0.92]
    n = len(bars)
    bar_w = r.width() * 0.62 / n
    x0 = r.center().x() - bar_w * n / 2
    p.setBrush(QtGui.QColor("#ffffff"))
    for i, h in enumerate(bars):
        # bars descend toward the middle: the tops trace a V
        top = r.top() + r.height() * (0.80 - 0.62 * h)
        bottom = r.top() + r.height() * 0.80
        rect = QtCore.QRectF(x0 + i * bar_w + bar_w * 0.18, top, bar_w * 0.64, bottom - top)
        p.drawRoundedRect(rect, bar_w * 0.3, bar_w * 0.3)
    p.end()
    return img


def main() -> int:
    QtWidgets.QApplication(sys.argv)
    draw(256).save(str(ROOT / "packaging" / "vox.ico"), "ICO")
    draw(256).save(str(ROOT / "app" / "ui" / "vox.png"), "PNG")
    print("icon written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
