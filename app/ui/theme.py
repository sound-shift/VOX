"""VOX global theme."""
from __future__ import annotations

from typing import Optional

from PySide6 import QtCore, QtGui, QtWidgets

from app.ui import palette
from app.ui.styles import APP_STYLESHEET


class _RoundPopups(QtCore.QObject):
    """Menus and combo-box lists have rounded corners in the stylesheet; without a translucent
    window the square corners behind them show up as dark notches."""

    def eventFilter(self, obj, event):  # noqa: N802 (Qt name)
        if event.type() == QtCore.QEvent.Type.Polish and isinstance(obj, QtWidgets.QWidget):
            if isinstance(obj, QtWidgets.QMenu) or obj.metaObject().className() == "QComboBoxPrivateContainer":
                if not obj.testAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground):
                    obj.setWindowFlag(QtCore.Qt.WindowType.FramelessWindowHint, True)
                    obj.setWindowFlag(QtCore.Qt.WindowType.NoDropShadowWindowHint, True)
                    obj.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        elif event.type() == QtCore.QEvent.Type.Show and isinstance(obj, QtWidgets.QMenu):
            # a menu with check marks gets its indicator column from the style; give it less padding
            # so its text starts exactly where it does in the other menus
            checkable = any(a.isCheckable() for a in obj.actions())
            if obj.property("checks") != checkable:
                obj.setProperty("checks", checkable)
                obj.style().unpolish(obj)
                obj.style().polish(obj)
        return False


FIELD_H = 34  # height of a combo box / line edit in the stylesheet


def tidy_form(form: QtWidgets.QFormLayout) -> QtWidgets.QFormLayout:
    """Labels in line with their fields: vertically centred on the first line of the field,
    instead of glued to the top of a taller combo box or spin box."""
    form.setLabelAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
    form.setFormAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop)
    form.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.setHorizontalSpacing(max(form.horizontalSpacing(), 14))
    form.setVerticalSpacing(max(form.verticalSpacing(), 8))
    for row in range(form.rowCount()):
        item = form.itemAt(row, QtWidgets.QFormLayout.ItemRole.LabelRole)
        label = item.widget() if item else None
        if isinstance(label, QtWidgets.QLabel):
            label.setMinimumHeight(FIELD_H)
            label.setAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
            label.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Fixed)
    return form


class ThemeManager:
    def __init__(self, base_font_point_size: int = 10) -> None:
        self._font_size = base_font_point_size

    def apply(self, app: QtWidgets.QApplication, font_point_size: Optional[int] = None) -> None:
        size = font_point_size if font_point_size is not None else self._font_size
        app.setStyle("Fusion")

        pal = QtGui.QPalette()
        pal.setColor(QtGui.QPalette.Window, palette.qcolor(palette.BG_DEEP))
        pal.setColor(QtGui.QPalette.WindowText, palette.qcolor(palette.TEXT_PRIMARY))
        pal.setColor(QtGui.QPalette.Base, palette.qcolor(palette.BG_PANEL))
        pal.setColor(QtGui.QPalette.AlternateBase, palette.qcolor(palette.BG_RAISED))
        pal.setColor(QtGui.QPalette.Text, palette.qcolor(palette.TEXT_PRIMARY))
        pal.setColor(QtGui.QPalette.Button, palette.qcolor(palette.BG_RAISED))
        pal.setColor(QtGui.QPalette.ButtonText, palette.qcolor(palette.TEXT_PRIMARY))
        pal.setColor(QtGui.QPalette.Highlight, palette.qcolor(palette.ACCENT_BLUE))
        pal.setColor(QtGui.QPalette.HighlightedText, QtGui.QColor("#000000"))
        app.setPalette(pal)

        font = QtGui.QFont("Segoe UI", size)
        font.setStyleHint(QtGui.QFont.SansSerif)
        app.setFont(font)
        app.setStyleSheet(APP_STYLESHEET)
        if not hasattr(app, "_vox_round_popups"):
            app._vox_round_popups = _RoundPopups(app)
            app.installEventFilter(app._vox_round_popups)


__all__ = ["ThemeManager", "tidy_form"]
