"""Deliver to the mix: what to write (lines / clips / stems), how it sounds, handles, timecode, session files."""
from __future__ import annotations

from pathlib import Path
from typing import Callable, List, Optional

from PySide6 import QtWidgets

from app.cues.model import format_timecode, parse_timecode
from app.export.delivery import MODE_CLIPS, MODE_LINES, MODE_STEMS, DeliveryItem, DeliveryOptions
from app.ui import palette
from app.ui.script_import_dialog import FPS_CHOICES
from app.ui.theme import tidy_form
from app.i18n import tr


class DeliveryDialog(QtWidgets.QDialog):
    def __init__(self, parent, *, project: str, folder: Path, fps: float, tc_start: float, has_script: bool,
                 preview: Callable[[DeliveryOptions], List[DeliveryItem]], last: Optional[dict] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Deliver to the mix"))
        self.setMinimumWidth(680)
        self.project = project
        self.preview = preview
        self.options: Optional[DeliveryOptions] = None
        last = last or {}

        lay = QtWidgets.QVBoxLayout(self)
        lay.setSpacing(12)
        intro = QtWidgets.QLabel(
            tr("Time-stamped Broadcast WAVs (24-bit, no normalisation) and a session for Pro Tools, Nuendo, "
            "Reaper, Resolve or Media Composer. Every file lands at its timecode.")
        )
        intro.setWordWrap(True)
        intro.setStyleSheet(f"color: {palette.TEXT_SECONDARY};")
        lay.addWidget(intro)

        form = QtWidgets.QFormLayout()
        what = QtWidgets.QVBoxLayout()
        what.setContentsMargins(0, 7, 0, 4)
        what.setSpacing(8)
        self.rb_lines = QtWidgets.QRadioButton(tr("One file per line, with handles") if has_script
                                               else tr("One file per line (import a script first)"))
        self.rb_clips = QtWidgets.QRadioButton(tr("One file per recorded clip"))
        self.rb_stems = QtWidgets.QRadioButton(tr("One full-length file per track (stems from the picture start)"))
        self.rb_lines.setEnabled(has_script)
        mode = last.get("mode", MODE_LINES)
        if mode == MODE_LINES and not has_script:
            mode = MODE_CLIPS
        {MODE_LINES: self.rb_lines, MODE_CLIPS: self.rb_clips, MODE_STEMS: self.rb_stems}.get(
            mode, self.rb_clips).setChecked(True)
        for rb in (self.rb_lines, self.rb_clips, self.rb_stems):
            what.addWidget(rb)
            rb.toggled.connect(self._update)
        form.addRow(tr("Files"), what)

        self.combo_sound = QtWidgets.QComboBox()
        self.combo_sound.addItem(tr("As heard — channel strip, plug-ins, fader"), True)
        self.combo_sound.addItem(tr("Dry takes — the mixer processes everything"), False)
        self.combo_sound.setCurrentIndex(0 if last.get("processed", True) else 1)
        form.addRow(tr("Sound"), self.combo_sound)

        self.spin_handle = QtWidgets.QDoubleSpinBox()
        self.spin_handle.setRange(0.0, 10.0)
        self.spin_handle.setSingleStep(0.5)
        self.spin_handle.setDecimals(1)
        self.spin_handle.setSuffix(tr(" sec"))
        self.spin_handle.setValue(float(last.get("handle", 1.0)))
        self.spin_handle.setToolTip(tr("Extra audio kept in the file before and after the line,\n"
                                    "so the mixer can extend the edit. Only the line is placed in the session."))
        self.spin_handle.valueChanged.connect(self._update)
        form.addRow(tr("Handles"), self.spin_handle)

        tc_row = QtWidgets.QHBoxLayout()
        self.edit_tc = QtWidgets.QLineEdit(format_timecode(tc_start, fps))
        self.edit_tc.setToolTip(tr("The timecode of the timeline's zero — usually the picture's start\n"
                                "(01:00:00:00 or 10:00:00:00). Taken from the script import."))
        self.combo_fps = QtWidgets.QComboBox()
        for f in FPS_CHOICES:
            self.combo_fps.addItem(tr("{f:g} fps", f=f), f)
        self.combo_fps.setCurrentIndex(min(range(len(FPS_CHOICES)), key=lambda i: abs(FPS_CHOICES[i] - fps)))
        tc_row.addWidget(self.edit_tc, 1)
        tc_row.addWidget(self.combo_fps)
        form.addRow(tr("Picture start"), tc_row)

        sess = QtWidgets.QHBoxLayout()
        sess.setSpacing(16)
        sess.setContentsMargins(0, 7, 0, 7)
        self.chk_aaf = QtWidgets.QCheckBox(tr("AAF"))
        self.chk_aaf.setToolTip(tr("Pro Tools, Nuendo, Resolve, Media Composer: File → Import → Session Data / AAF.\n"
                                "Audio is embedded, every track on its own track."))
        self.chk_edl = QtWidgets.QCheckBox(tr("EDL per track"))
        self.chk_csv = QtWidgets.QCheckBox(tr("Line list (CSV)"))
        self.chk_aaf.setChecked(bool(last.get("aaf", True)))
        self.chk_edl.setChecked(bool(last.get("edl", True)))
        self.chk_csv.setChecked(bool(last.get("report", True)))
        for c in (self.chk_aaf, self.chk_edl, self.chk_csv):
            sess.addWidget(c)
        sess.addStretch(1)
        form.addRow(tr("Session"), sess)

        path_row = QtWidgets.QHBoxLayout()
        self.edit_folder = QtWidgets.QLineEdit(str(folder))
        browse = QtWidgets.QPushButton(tr("Browse"))
        browse.clicked.connect(self._browse)
        path_row.addWidget(self.edit_folder, 1)
        path_row.addWidget(browse)
        form.addRow(tr("Folder"), path_row)
        tidy_form(form)
        lay.addLayout(form)

        self.lbl_summary = QtWidgets.QLabel("")
        self.lbl_summary.setWordWrap(True)
        self.lbl_summary.setStyleSheet(
            f"background: {palette.BG_PANEL}; border: 1px solid {palette.BORDER}; border-radius: 10px; padding: 10px 12px;"
        )
        lay.addWidget(self.lbl_summary)

        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.btn_ok = buttons.addButton(tr("Deliver"), QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        self.btn_ok.setObjectName("primaryBtn")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

        self.edit_tc.editingFinished.connect(self._update)
        self.combo_fps.currentIndexChanged.connect(self._update)
        self._update()

    # ------------------------------------------------------------------ logic
    def _mode(self) -> str:
        if self.rb_lines.isChecked():
            return MODE_LINES
        if self.rb_stems.isChecked():
            return MODE_STEMS
        return MODE_CLIPS

    def _options(self) -> DeliveryOptions:
        fps = float(self.combo_fps.currentData())
        return DeliveryOptions(
            folder=Path(self.edit_folder.text().strip() or "."),
            project=self.project,
            mode=self._mode(),
            processed=bool(self.combo_sound.currentData()),
            handle=float(self.spin_handle.value()),
            tc_start=parse_timecode(self.edit_tc.text(), fps) or 0.0,
            fps=fps,
            aaf=self.chk_aaf.isChecked(),
            edl=self.chk_edl.isChecked(),
            report=self.chk_csv.isChecked(),
        )

    def _update(self) -> None:
        self.spin_handle.setEnabled(self._mode() != MODE_STEMS)
        opts = self._options()
        items = self.preview(opts)
        self.btn_ok.setEnabled(bool(items))
        if not items:
            self.lbl_summary.setText(tr("Nothing to deliver: no audio on the voice tracks")
                                     + (tr(" inside the script's lines.") if opts.mode == MODE_LINES else "."))
            return
        tracks = []
        for it in items:
            if it.track_name not in tracks:
                tracks.append(it.track_name)
        sample = ", ".join(f"{it.name}.wav" for it in items[:3]) + (" …" if len(items) > 3 else "")
        first = format_timecode(opts.tc_start + min(i.body_start for i in items), opts.fps)
        self.lbl_summary.setText(
            tr("<b>{v1} files</b> on {v3} track(s): {v5}<br><span style='color:{TEXT_DIM}'>{sample}<br>first at {first}</span>", v1=len(items), v3=len(tracks), v5=', '.join(tracks[:6]), TEXT_DIM=palette.TEXT_DIM, sample=sample, first=first)
        )
        self.btn_ok.setText(tr("Deliver {v1} files", v1=len(items)))

    def _browse(self) -> None:
        path = QtWidgets.QFileDialog.getExistingDirectory(self, tr("Deliver into"), self.edit_folder.text())
        if path:
            self.edit_folder.setText(path)

    def _accept(self) -> None:
        opts = self._options()
        if not self.preview(opts):
            return
        self.options = opts
        self.accept()

    def remember(self) -> dict:
        o = self.options or self._options()
        return {"mode": o.mode, "processed": o.processed, "handle": o.handle, "aaf": o.aaf, "edl": o.edl,
                "report": o.report}


__all__ = ["DeliveryDialog"]
