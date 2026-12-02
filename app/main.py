"""Application entry point."""
from __future__ import annotations

import os
import sys
from pathlib import Path

# must be set before sounddevice is imported anywhere (enables the ASIO host API on Windows)
os.environ.setdefault("SD_ENABLE_ASIO", "1")

from PySide6 import QtCore, QtWidgets  # noqa: E402

from app import i18n  # noqa: E402
from app.dsp.workflows import get_workflow  # noqa: E402
from app.settings.storage import SettingsStorage  # noqa: E402
from app.timeline.model import TRACK_GUIDE  # noqa: E402
from app.ui.palette import TRACK_COLORS  # noqa: E402
# UI modules are imported in main(), after the interface language is set: some build texts at import time


def projects_dir() -> Path:
    """Projects live on the local disk (Documents/VOX), never in the app folder."""
    docs = QtCore.QStandardPaths.writableLocation(QtCore.QStandardPaths.StandardLocation.DocumentsLocation)
    base = Path(docs) if docs else Path.home()
    return base / "VOX"


def default_project_path() -> Path:
    return projects_dir() / "Default.voxproj"


def add_default_tracks(window, mode: str) -> None:
    tr = i18n.tr
    if mode == "adr":
        window.timeline.add_track(tr("Dialog"), TRACK_COLORS[0]).monitor_processed = True
        window.timeline.add_track(tr("Picture Lock"), TRACK_COLORS[2], kind=TRACK_GUIDE)
    else:
        window.timeline.add_track(tr("Voice"), TRACK_COLORS[0]).monitor_processed = True
        window.timeline.add_track(tr("Room Tone"), TRACK_COLORS[1])
    window.arrange_view.refresh()
    window._undo.reset(window.timeline)
    window._on_track_selected(next(iter(window.timeline.tracks)))


def main() -> int:
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("VOX")
    icon = Path(__file__).resolve().parent / "ui" / "vox.png"
    if icon.exists():
        from PySide6 import QtGui

        app.setWindowIcon(QtGui.QIcon(str(icon)))
    settings = SettingsStorage(Path.home() / ".vox")
    i18n.set_language(settings.get_option("ui", "language", "auto"))
    i18n.install_qt_translations(app)

    from app.ui.main_window import MainWindow
    from app.ui.quick_tour import maybe_show_tour
    from app.ui.start_screen import StartScreen, remember_project
    from app.ui.theme import ThemeManager

    ThemeManager().apply(app, font_point_size=10)
    start = StartScreen(settings, default_dir=projects_dir())
    if start.exec() != QtWidgets.QDialog.DialogCode.Accepted:
        return 0
    sel = start.selection
    project_path = sel.project_path or default_project_path()

    window = MainWindow(project_path, settings, mode=sel.mode)
    session = window.saved_session()
    if session and not sel.is_new:
        # an existing project restores its own workflow / preset / Magic mode
        window.restore_session(session)
    else:
        window.apply_workflow(sel.mode)
        if sel.preset_key != get_workflow(sel.mode).preset_key:
            window.apply_preset(sel.preset_key)
    if not window.timeline.tracks:
        add_default_tracks(window, window.mode)
    if sel.is_new:
        window.save_project(show_message=False)
    remember_project(settings, project_path)

    geometry_hex = settings.get_option("ui", "geometry")
    if isinstance(geometry_hex, str) and geometry_hex:
        try:
            geometry = QtCore.QByteArray.fromHex(geometry_hex.encode("ascii"))
            if not geometry.isEmpty():
                window.restoreGeometry(geometry)
        except (TypeError, ValueError):
            pass

    window.show()
    maybe_show_tour(settings, window)
    exit_code = app.exec()

    settings.set_option("ui", "geometry", bytes(window.saveGeometry().toHex()).decode("ascii"))
    return int(exit_code)


if __name__ == "__main__":
    sys.exit(main())
