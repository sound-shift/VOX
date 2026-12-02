"""Sync inspector: lip analysis, auto-align, sync check, frame nudges, streamers."""
from __future__ import annotations

from typing import List, Optional

from PySide6 import QtCore, QtWidgets

from app.ui import palette
from app.ui.icons import icon, pixmap
from app.ui.theme import tidy_form
from app.i18n import tr

MODE_SAME = "same"  # ADR: same words as the guide -> word-by-word alignment
MODE_OTHER = "other"  # translation: fit phrases to lips / original phrasing
REF_VOICE = "voice"
REF_LIPS = "lips"
REF_BOTH = "both"

GRADE_COLORS = {"good": palette.SYNC_GOOD, "close": palette.SYNC_CLOSE, "off": palette.SYNC_OFF}


def _card(title: str, icon_name: str) -> tuple[QtWidgets.QFrame, QtWidgets.QVBoxLayout]:
    card = QtWidgets.QFrame()
    card.setObjectName("card")
    card.setStyleSheet(
        f"QFrame#card {{ background: {palette.BG_PANEL}; border: 1px solid {palette.BORDER}; border-radius: 12px; }}"
    )
    lay = QtWidgets.QVBoxLayout(card)
    lay.setContentsMargins(12, 10, 12, 12)
    lay.setSpacing(8)
    head = QtWidgets.QHBoxLayout()
    ic = QtWidgets.QLabel()
    ic.setPixmap(pixmap(icon_name, palette.TEXT_SECONDARY, 16))
    lbl = QtWidgets.QLabel(title.upper())
    lbl.setObjectName("sectionTitle")
    head.addWidget(ic)
    head.addWidget(lbl)
    head.addStretch(1)
    lay.addLayout(head)
    return card, lay


def _hint(text: str) -> QtWidgets.QLabel:
    lbl = QtWidgets.QLabel(text)
    lbl.setObjectName("hint")
    lbl.setWordWrap(True)
    return lbl


class SyncPanel(QtWidgets.QWidget):
    analyseRequested = QtCore.Signal()
    lipsVisibleToggled = QtCore.Signal(bool)
    alignRequested = QtCore.Signal(str, str, float)  # mode, reference, strength 0..1
    checkRequested = QtCore.Signal()
    nudgeRequested = QtCore.Signal(int)  # frames (+ later, - earlier)
    phraseActivated = QtCore.Signal(float)  # timeline seconds
    streamersToggled = QtCore.Signal(bool)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        scroll = QtWidgets.QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(body)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(12)

        # ---- picture lips
        card, c = _card(tr("Lips on screen"), "lips")
        self.lbl_lips = QtWidgets.QLabel(tr("Not analysed yet"))
        self.lbl_lips.setWordWrap(True)
        self.lbl_lips.setStyleSheet(f"color: {palette.TEXT_SECONDARY};")
        c.addWidget(self.lbl_lips)
        self.btn_analyse = QtWidgets.QPushButton(tr("Read lips from the picture"))
        self.btn_analyse.setIcon(icon("lips", palette.ACCENT_LIPS, 16))
        c.addWidget(self.btn_analyse)
        self.chk_lips = QtWidgets.QCheckBox(tr("Show lip flaps on the timeline"))
        self.chk_lips.setChecked(True)
        c.addWidget(self.chk_lips)
        self.chk_streamers = QtWidgets.QCheckBox(tr("Streamers before every take"))
        self.chk_streamers.setChecked(True)
        self.chk_streamers.setToolTip(tr("A white band sweeps across the picture and flashes on the frame where the line starts"))
        c.addWidget(self.chk_streamers)
        c.addWidget(_hint(tr("Runs on this computer (Google MediaPipe). White ticks on the timeline = lips closing (p, b, m) — the hardest sync points.")))
        lay.addWidget(card)

        # ---- align
        card, c = _card(tr("Auto-align take"), "align")
        seg = QtWidgets.QHBoxLayout()
        seg.setSpacing(0)
        self.btn_same = QtWidgets.QPushButton(tr("Same language"))
        self.btn_other = QtWidgets.QPushButton(tr("Other language"))
        self.btn_same.setObjectName("segLeft")
        self.btn_other.setObjectName("segRight")
        self._mode = QtWidgets.QButtonGroup(self)
        for b in (self.btn_same, self.btn_other):
            b.setCheckable(True)
            self._mode.addButton(b)
            seg.addWidget(b)
        self.btn_same.setChecked(True)
        self.btn_same.setToolTip(tr("ADR: the actor says the same words as the guide — every syllable is matched (like VocALign)"))
        self.btn_other.setToolTip(tr("Dubbing from another language: phrases are moved and gently stretched (0.75x–1.33x) to start and stop with the mouths"))
        c.addLayout(seg)
        form = QtWidgets.QFormLayout()
        form.setSpacing(6)
        self.combo_ref = QtWidgets.QComboBox()
        self.combo_ref.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_ref.setMinimumContentsLength(8)
        self.combo_ref.addItem(tr("Original voice (guide track)"), REF_VOICE)
        self.combo_ref.addItem(tr("Lips on screen"), REF_LIPS)
        self.combo_ref.addItem(tr("Voice + lips"), REF_BOTH)
        form.addRow(tr("Follow"), self.combo_ref)
        self.slider_strength = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
        self.slider_strength.setRange(30, 100)
        self.slider_strength.setValue(100)
        self.lbl_strength = QtWidgets.QLabel("100%")
        srow = QtWidgets.QHBoxLayout()
        srow.addWidget(self.slider_strength, 1)
        srow.addWidget(self.lbl_strength)
        form.addRow(tr("Strength"), srow)
        c.addLayout(tidy_form(form))
        self.btn_align = QtWidgets.QPushButton(tr("Align clip at playhead"))
        self.btn_align.setObjectName("primaryBtn")
        self.btn_align.setIcon(icon("align", "#ffffff", 16))
        c.addWidget(self.btn_align)
        c.addWidget(_hint(tr("Creates a new take; the original stays in the take lanes. Pitch and voice are untouched — only timing changes.")))
        lay.addWidget(card)

        # ---- check
        card, c = _card(tr("Sync check"), "check")
        row = QtWidgets.QHBoxLayout()
        self.btn_check = QtWidgets.QPushButton(tr("Check clip at playhead"))
        self.btn_check.setIcon(icon("check", palette.SYNC_GOOD, 16))
        row.addWidget(self.btn_check, 1)
        c.addLayout(row)
        self.lbl_summary = QtWidgets.QLabel("")
        self.lbl_summary.setStyleSheet(f"color: {palette.TEXT_SECONDARY};")
        c.addWidget(self.lbl_summary)
        self.list_phrases = QtWidgets.QListWidget()
        self.list_phrases.setMinimumHeight(140)
        c.addWidget(self.list_phrases)
        legend = QtWidgets.QLabel(
            tr("<span style='color:{SYNC_GOOD}'>●</span> ≤ 1 frame &nbsp; <span style='color:{SYNC_CLOSE}'>●</span> ≤ 3 frames &nbsp; <span style='color:{SYNC_OFF}'>●</span> off", SYNC_GOOD=palette.SYNC_GOOD, SYNC_CLOSE=palette.SYNC_CLOSE, SYNC_OFF=palette.SYNC_OFF)
        )
        legend.setStyleSheet(f"color: {palette.TEXT_DIM}; font-size: 10px;")
        c.addWidget(legend)
        lay.addWidget(card)

        # ---- nudge
        card, c = _card(tr("Nudge clip"), "nudge_right")
        row = QtWidgets.QHBoxLayout()
        self.btn_back = QtWidgets.QPushButton(tr(" 1 frame"))
        self.btn_back.setIcon(icon("nudge_left", palette.TEXT_PRIMARY, 16))
        self.btn_fwd = QtWidgets.QPushButton(tr("1 frame "))
        self.btn_fwd.setIcon(icon("nudge_right", palette.TEXT_PRIMARY, 16))
        self.btn_fwd.setLayoutDirection(QtCore.Qt.LayoutDirection.RightToLeft)
        row.addWidget(self.btn_back)
        row.addWidget(self.btn_fwd)
        c.addLayout(row)
        c.addWidget(_hint(tr("Moves the clip at the playhead on the selected track by one video frame. Alt+← / Alt+→")))
        lay.addWidget(card)
        lay.addStretch(1)

        scroll.setWidget(body)
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        self.btn_analyse.clicked.connect(self.analyseRequested.emit)
        self.chk_lips.toggled.connect(self.lipsVisibleToggled.emit)
        self.chk_streamers.toggled.connect(self.streamersToggled.emit)
        self.slider_strength.valueChanged.connect(lambda v: self.lbl_strength.setText(f"{v}%"))
        self.btn_align.clicked.connect(self._emit_align)
        self.btn_check.clicked.connect(self.checkRequested.emit)
        self.btn_back.clicked.connect(lambda: self.nudgeRequested.emit(-1))
        self.btn_fwd.clicked.connect(lambda: self.nudgeRequested.emit(1))
        self.list_phrases.itemClicked.connect(
            lambda it: self.phraseActivated.emit(float(it.data(QtCore.Qt.ItemDataRole.UserRole)))
        )
        self.btn_same.toggled.connect(self._on_mode)

    def _on_mode(self, same: bool) -> None:
        # word-by-word alignment needs the original voice; other languages usually follow the lips
        if same:
            self.combo_ref.setCurrentIndex(self.combo_ref.findData(REF_VOICE))
        elif self.combo_ref.currentData() == REF_VOICE:
            self.combo_ref.setCurrentIndex(self.combo_ref.findData(REF_BOTH))

    def _emit_align(self) -> None:
        mode = MODE_SAME if self.btn_same.isChecked() else MODE_OTHER
        self.alignRequested.emit(mode, self.combo_ref.currentData(), self.slider_strength.value() / 100.0)

    # ------------------------------------------------------------------ state
    def set_lips_status(self, text: str, ready: bool) -> None:
        self.lbl_lips.setText(text)
        self.btn_analyse.setText(tr("Read lips again") if ready else tr("Read lips from the picture"))

    def set_phrases(self, rows: List[tuple], fps: float) -> None:
        """rows: [(abs_start_sec, offset_ms, frames, grade, timecode_text)]"""
        self.list_phrases.clear()
        counts = {"good": 0, "close": 0, "off": 0}
        for start, off, frames, grade, tc in rows:
            counts[grade] = counts.get(grade, 0) + 1
            direction = tr("late") if off > 0 else tr("early")
            text = (tr("{tc}   {off:+.0f} ms  ({frames:.1f} fr {direction})", tc=tc, off=off, frames=frames, direction=direction)
                    if grade != "good" else tr("{tc}   in sync  ({off:+.0f} ms)", tc=tc, off=off))
            item = QtWidgets.QListWidgetItem(text)
            item.setIcon(icon("record", GRADE_COLORS.get(grade, palette.TEXT_DIM), 10))
            item.setData(QtCore.Qt.ItemDataRole.UserRole, float(start))
            item.setToolTip(tr("Click to jump there"))
            self.list_phrases.addItem(item)
        total = sum(counts.values())
        if total:
            self.lbl_summary.setText(
                tr("<b style='color:{SYNC_GOOD}'>{v3}</b> in sync · <b style='color:{SYNC_CLOSE}'>{v7}</b> close · <b style='color:{SYNC_OFF}'>{v11}</b> off  of {total} phrases", SYNC_GOOD=palette.SYNC_GOOD, v3=counts['good'], SYNC_CLOSE=palette.SYNC_CLOSE, v7=counts['close'], SYNC_OFF=palette.SYNC_OFF, v11=counts['off'], total=total)
            )
        else:
            self.lbl_summary.setText(tr("No phrases found in this clip"))

    def clear_phrases(self) -> None:
        self.list_phrases.clear()
        self.lbl_summary.setText("")


class Inspector(QtWidgets.QTabWidget):
    """Right-hand inspector: Sound (channel strip + inserts), Sync and Script (cue list)."""

    def __init__(self, sound: QtWidgets.QWidget, sync: SyncPanel, parent: QtWidgets.QWidget | None = None,
                 script: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumWidth(300)
        self.setMaximumWidth(380)
        self.setDocumentMode(True)
        self.setStyleSheet(f"QTabWidget {{ background: {palette.BG_PANEL}; border-left: 1px solid {palette.BORDER}; }}")
        self.addTab(sound, icon("sliders", palette.TEXT_SECONDARY, 16), tr("Sound"))
        self.addTab(sync, icon("lips", palette.TEXT_SECONDARY, 16), tr("Sync"))
        if script is not None:
            self.addTab(script, icon("script", palette.TEXT_SECONDARY, 16), tr("Script"))


__all__ = ["SyncPanel", "Inspector", "MODE_SAME", "MODE_OTHER", "REF_VOICE", "REF_LIPS", "REF_BOTH"]
