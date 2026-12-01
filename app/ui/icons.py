"""Vector icon set (24x24 line icons, drawn for VOX) rendered to tinted QIcons."""
from __future__ import annotations

from functools import lru_cache

from PySide6 import QtCore, QtGui

try:
    from PySide6 import QtSvg
except Exception:  # pragma: no cover - QtSvg missing in a stripped build
    QtSvg = None

# stroke paths (fill="none", stroke = currentColor) unless the key ends with "!" (filled)
_PATHS = {
    "play!": '<path d="M7 4.5v15a1 1 0 0 0 1.5.86l12.5-7.5a1 1 0 0 0 0-1.72L8.5 3.64A1 1 0 0 0 7 4.5z"/>',
    "pause!": '<rect x="6" y="4" width="4.5" height="16" rx="1.2"/><rect x="13.5" y="4" width="4.5" height="16" rx="1.2"/>',
    "stop!": '<rect x="5.5" y="5.5" width="13" height="13" rx="2"/>',
    "record!": '<circle cx="12" cy="12" r="7"/>',
    "loop": '<path d="M17 2l3 3-3 3"/><path d="M4 11V9a4 4 0 0 1 4-4h12"/><path d="M7 22l-3-3 3-3"/><path d="M20 13v2a4 4 0 0 1-4 4H4"/>',
    "punch": '<path d="M4 12h4"/><path d="M16 12h4"/><rect x="8" y="7" width="8" height="10" rx="1.5"/><circle cx="12" cy="12" r="1.6"/>',
    "blade": '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M20 4L8.12 15.88"/><path d="M14.47 14.48L20 20"/><path d="M8.12 8.12L12 12"/>',
    "marker": '<path d="M5 22V3"/><path d="M5 4h11l-2.5 4L16 12H5"/>',
    "mic": '<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10a7 7 0 0 0 14 0"/><path d="M12 17v5"/><path d="M8 22h8"/>',
    "undo": '<path d="M9 14L4 9l5-5"/><path d="M4 9h11a5 5 0 0 1 0 10h-3"/>',
    "redo": '<path d="M15 14l5-5-5-5"/><path d="M20 9H9a5 5 0 0 0 0 10h3"/>',
    "import": '<path d="M12 3v12"/><path d="M7 10l5 5 5-5"/><path d="M5 21h14"/>',
    "export": '<path d="M12 15V3"/><path d="M7 8l5-5 5 5"/><path d="M5 21h14"/>',
    "film": '<rect x="2.5" y="4" width="19" height="16" rx="2"/><path d="M7 4v16"/><path d="M17 4v16"/><path d="M2.5 9H7"/><path d="M2.5 15H7"/><path d="M17 9h4.5"/><path d="M17 15h4.5"/>',
    "wand": '<path d="M15 4V2"/><path d="M15 16v-2"/><path d="M8 9h2"/><path d="M20 9h2"/><path d="M17.8 11.8l1.4 1.4"/><path d="M17.8 6.2l1.4-1.4"/><path d="M3 21l9-9"/><path d="M12.2 6.2L10.8 4.8"/>',
    "sliders": '<path d="M4 21v-7"/><path d="M4 10V3"/><path d="M12 21v-9"/><path d="M12 8V3"/><path d="M20 21v-5"/><path d="M20 12V3"/><path d="M1 14h6"/><path d="M9 8h6"/><path d="M17 16h6"/>',
    "plug": '<path d="M12 22v-5"/><path d="M9 8V2"/><path d="M15 8V2"/><path d="M18 8v5a6 6 0 0 1-12 0V8z"/>',
    "lips": '<path d="M2 12c2.5-3.5 5-5 7-5 1.2 0 2.2.8 3 1.6.8-.8 1.8-1.6 3-1.6 2 0 4.5 1.5 7 5-2.5 3.5-5.5 5.5-10 5.5S4.5 15.5 2 12z"/><path d="M2 12h20"/>',
    "align": '<path d="M3 6h7"/><path d="M14 6h7"/><path d="M3 12h11"/><path d="M18 12h3"/><path d="M3 18h5"/><path d="M12 18h9"/><path d="M12 3v18" stroke-dasharray="2 2"/>',
    "gear": '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>',
    "folder": '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    "script": '<path d="M6 2h9l5 5v13a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2z"/><path d="M14 2v6h6"/><path d="M8 13h8"/><path d="M8 17h5"/>',
    "plus": '<path d="M12 5v14"/><path d="M5 12h14"/>',
    "minus": '<path d="M5 12h14"/>',
    "up": '<path d="M12 19V5"/><path d="M5 12l7-7 7 7"/>',
    "down": '<path d="M12 5v14"/><path d="M19 12l-7 7-7-7"/>',
    "check": '<path d="M4 12l5 5L20 6"/>',
    "wave": '<path d="M2 12h2"/><path d="M6 8v8"/><path d="M10 4v16"/><path d="M14 7v10"/><path d="M18 10v4"/><path d="M22 12h-2"/>',
    "bracket_l": '<path d="M10 4H6v16h4"/><path d="M14 12h5"/>',
    "bracket_r": '<path d="M14 4h4v16h-4"/><path d="M5 12h5"/>',
    "nudge_left": '<path d="M15 18l-6-6 6-6"/>',
    "nudge_right": '<path d="M9 18l6-6-6-6"/>',
    "headphones": '<path d="M3 18v-6a9 9 0 0 1 18 0v6"/><path d="M21 19a2 2 0 0 1-2 2h-1v-6h3z"/><path d="M3 19a2 2 0 0 0 2 2h1v-6H3z"/>',
    "save": '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><path d="M17 21v-8H7v8"/><path d="M7 3v5h8"/>',
}


def svg(name: str, color: str = "#f2f2f7", stroke: float = 2.0) -> str:
    filled = name + "!" in _PATHS
    body = _PATHS.get(name + "!") or _PATHS[name]
    if filled:
        attrs = f'fill="{color}" stroke="none"'
    else:
        attrs = f'fill="none" stroke="{color}" stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round"'
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" {attrs}>{body}</svg>'


def pixmap(name: str, color: str = "#f2f2f7", size: int = 20, stroke: float = 2.0) -> QtGui.QPixmap:
    ratio = 2.0  # crisp on HiDPI
    pm = QtGui.QPixmap(int(size * ratio), int(size * ratio))
    pm.fill(QtCore.Qt.GlobalColor.transparent)
    if QtSvg is not None:
        renderer = QtSvg.QSvgRenderer(QtCore.QByteArray(svg(name, color, stroke).encode("utf-8")))
        p = QtGui.QPainter(pm)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        renderer.render(p)
        p.end()
    pm.setDevicePixelRatio(ratio)
    return pm


@lru_cache(maxsize=256)
def icon(name: str, color: str = "#f2f2f7", size: int = 20, active_color: str | None = None) -> QtGui.QIcon:
    ic = QtGui.QIcon()
    ic.addPixmap(pixmap(name, color, size), QtGui.QIcon.Mode.Normal, QtGui.QIcon.State.Off)
    if active_color:
        ic.addPixmap(pixmap(name, active_color, size), QtGui.QIcon.Mode.Normal, QtGui.QIcon.State.On)
    ic.addPixmap(pixmap(name, "#5b5f6b", size), QtGui.QIcon.Mode.Disabled, QtGui.QIcon.State.Off)
    return ic


NAMES = sorted({k.rstrip("!") for k in _PATHS})

__all__ = ["icon", "pixmap", "svg", "NAMES"]
