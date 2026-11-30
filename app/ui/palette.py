"""VOX colour palette — deep blue-graphite surfaces, warm brand accent, clear status colours."""
from __future__ import annotations

from PySide6 import QtGui

# Surfaces (darkest -> lightest)
BG_DEEP = "#0b0d12"
BG_PANEL = "#11141b"
BG_TRACK = "#141821"
BG_RAISED = "#1a1f29"
BG_HEADER = "#1f2530"
BG_HOVER = "#262d3a"
BG_TRANSPORT = "#0d1016"

# Lines & grid
GRID_MAJOR = "#232936"
GRID_MINOR = "#1a1f29"
BORDER = "#252b37"
BORDER_LIGHT = "#343b4a"

# Brand
BRAND_A = "#ff8a4c"
BRAND_B = "#e0482a"
ACCENT_ORANGE = "#ff6b3d"

# Status / transport
ACCENT_RECORD = "#ff375f"
ACCENT_PLAY = "#30d158"
ACCENT_BLUE = "#5b8cff"
ACCENT_VIOLET = "#b48cff"
ACCENT_ARM = "#ffb020"
ACCENT_LIPS = "#f472b6"
SYNC_GOOD = "#2dd4bf"
SYNC_CLOSE = "#fbbf24"
SYNC_OFF = "#f43f5e"

# Text
TEXT_PRIMARY = "#eef1f6"
TEXT_SECONDARY = "#9aa3b2"
TEXT_DIM = "#5b6475"

# Waveforms (clips are tinted with their track colour; these are fallbacks)
WAVE_FILL = "#5b8cff"
WAVE_FILL_DIM = "#3a4a6b"
WAVE_ARMED = "#ffb020"

TRACK_COLORS = ("#60a5fa", "#34d399", "#fbbf24", "#c084fc", "#fb7185", "#22d3ee")


def qcolor(hex_color: str, alpha: int | None = None) -> QtGui.QColor:
    c = QtGui.QColor(hex_color)
    if alpha is not None:
        c.setAlpha(alpha)
    return c


def brand_gradient(x0: float, y0: float, x1: float, y1: float) -> QtGui.QLinearGradient:
    g = QtGui.QLinearGradient(x0, y0, x1, y1)
    g.setColorAt(0.0, QtGui.QColor(BRAND_A))
    g.setColorAt(1.0, QtGui.QColor(BRAND_B))
    return g
