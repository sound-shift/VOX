"""First-run quick tour — a few screens, no code reading required."""
from __future__ import annotations

from PySide6 import QtCore, QtWidgets

from app.ui import palette
from app.i18n import tr

PAGES = [
    (
        "Welcome to VOX",
        "Record and polish voice-over: podcasts, audiobooks, and ADR (dub to picture).\n\n"
        "Pick a workflow on the start screen — ADR adds video preview and Dialog track.",
    ),
    (
        "Timeline & transport",
        "• Click the timeline to move the playhead\n"
        "• R = arm track (the IN meter shows your mic level)\n"
        "• * = record from the playhead, press again (or Space) to stop\n"
        "• Count-in beeps play in your headphones only, never in the take\n"
        "• M / S on a track = mute / solo, bar under the name = volume\n"
        "• [ and ] = loop in/out, \\ = toggle loop\n"
        "• Loop on + * = cycle recording: every pass becomes a take\n"
        "• B = blade · Ctrl+wheel = zoom",
    ),
    (
        "Channel Strip (right panel)",
        "• Magic = preset + one Clean-up knob · Advanced = every stage\n"
        "• Plug-ins (VST3) — your own inserts, Edit opens their window\n"
        "• Monitor Processed — hear the track through the chain live;\n"
        "  every knob acts immediately, export sounds exactly the same\n"
        "• Capture @ Playhead — noise print for denoise\n"
        "• Match EQ — set reference or use Picture Lock (ADR)\n"
        "• Isolate take → new take — offline HPSS or Demucs (ML)\n"
        "• Ctrl+Z / Ctrl+Shift+Z — undo / redo",
    ),
    (
        "Dubbing & ADR",
        "1. Import video — VOX builds a proxy and reads the lips\n"
        "   (pink lane = mouth opening, white ticks = lips closing)\n"
        "2. Set the line with [ and ], arm Dialog, press * for cycle takes;\n"
        "   a streamer sweeps across the picture before each line\n"
        "3. Sync tab → Align clip: same language = word by word,\n"
        "   other language = phrases fitted to the lips\n"
        "4. Check sync: every phrase graded in frames (green ≤ 1)\n"
        "5. Alt+← / Alt+→ nudge a clip by one frame",
    ),
    (
        "Script — line by line",
        "• File → Import Script: subtitles (SRT) or a cue sheet (Excel, CSV)\n"
        "• Script tab: pick the actor's character, PgUp / PgDown between lines\n"
        "• Double-click a line = loop and rehearse, Record line = one take\n"
        "• The text runs over the picture, the wipe follows the original voice\n"
        "• Takes mark lines as recorded; ✓ approves the one you keep\n"
        "• ← / → step one frame, Shift+← / → one second",
    ),
]


class QuickTour(QtWidgets.QDialog):
    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("VOX — Quick tour"))
        self.setMinimumWidth(480)
        self._index = 0
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setSpacing(16)
        self.title = QtWidgets.QLabel(tr(PAGES[0][0]))
        self.title.setStyleSheet(
            f"color: {palette.TEXT_PRIMARY}; font-size: 16px; font-weight: 700;"
        )
        self.body = QtWidgets.QLabel(tr(PAGES[0][1]))
        self.body.setWordWrap(True)
        self.body.setStyleSheet(f"color: {palette.TEXT_SECONDARY}; font-size: 12px;")
        self.dots = QtWidgets.QLabel(" ".join(["●"] + ["○"] * (len(PAGES) - 1)))
        self.dots.setStyleSheet(f"color: {palette.ACCENT_VIOLET};")
        self.dots.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

        layout.addWidget(self.title)
        layout.addWidget(self.body)
        layout.addStretch(1)
        layout.addWidget(self.dots)

        row = QtWidgets.QHBoxLayout()
        self.btn_skip = QtWidgets.QPushButton(tr("Skip"))
        self.btn_back = QtWidgets.QPushButton(tr("Back"))
        self.btn_next = QtWidgets.QPushButton(tr("Next"))
        self.btn_back.setEnabled(False)
        self.btn_skip.clicked.connect(self.reject)
        self.btn_back.clicked.connect(self._back)
        self.btn_next.clicked.connect(self._next)
        row.addWidget(self.btn_skip)
        row.addStretch(1)
        row.addWidget(self.btn_back)
        row.addWidget(self.btn_next)
        layout.addLayout(row)

    def _update_page(self) -> None:
        title, body = PAGES[self._index]
        self.title.setText(tr(title))
        self.body.setText(tr(body))
        dots = ["○"] * len(PAGES)
        dots[self._index] = "●"
        self.dots.setText(" ".join(dots))
        self.btn_back.setEnabled(self._index > 0)
        self.btn_next.setText(tr("Done") if self._index == len(PAGES) - 1 else tr("Next"))

    def _back(self) -> None:
        if self._index > 0:
            self._index -= 1
            self._update_page()

    def _next(self) -> None:
        if self._index >= len(PAGES) - 1:
            self.accept()
            return
        self._index += 1
        self._update_page()


def maybe_show_tour(settings, parent: QtWidgets.QWidget) -> None:
    if settings.get_option("ui", "tour_completed"):
        return
    tour = QuickTour(parent)
    if tour.exec() == QtWidgets.QDialog.DialogCode.Accepted:
        settings.set_option("ui", "tour_completed", True)
    else:
        settings.set_option("ui", "tour_completed", True)


__all__ = ["QuickTour", "maybe_show_tour"]
