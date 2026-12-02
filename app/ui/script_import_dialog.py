"""Import a dubbing script: check the guessed columns, frame rate and timecode offset, see the result."""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from PySide6 import QtWidgets

from app.cues import importers
from app.cues.model import Cue, format_timecode, parse_timecode
from app.ui import palette
from app.ui.theme import tidy_form
from app.i18n import tr

FPS_CHOICES = (23.976, 24.0, 25.0, 29.97, 30.0, 50.0, 59.94, 60.0)


class ScriptImportDialog(QtWidgets.QDialog):
    def __init__(self, path: Path, table: importers.ScriptTable, fps: float, video_duration: Optional[float],
                 has_existing: bool, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Import script — {name}", name=path.name))
        self.resize(820, 600)
        self.path = path
        self.table = table
        self.video_duration = video_duration
        self.result_cues: List[Cue] = []
        self.replace = True
        self._offset_touched = False

        lay = QtWidgets.QVBoxLayout(self)
        lay.setSpacing(10)
        kind = tr("Subtitles") if table.kind == "subtitles" else tr("Cue sheet · {rows} rows · {cols} columns", rows=len(table.rows), cols=table.n_cols)
        head = QtWidgets.QLabel(tr("<b>{name}</b> &nbsp; <span style='color:{TEXT_DIM}'>{kind}</span>", name=path.name, TEXT_DIM=palette.TEXT_DIM, kind=kind))
        lay.addWidget(head)

        top = QtWidgets.QHBoxLayout()
        top.setSpacing(16)
        # columns (cue sheets only)
        self.col_box = QtWidgets.QGroupBox(tr("Columns"))
        cform = QtWidgets.QFormLayout(self.col_box)
        self.col_combos = {}
        header = table.rows[0] if table.rows else []
        for fld in importers.FIELDS:
            cb = QtWidgets.QComboBox()
            cb.addItem("—", None)
            for i in range(table.n_cols):
                name = str(header[i]).strip() if table.has_header and i < len(header) else ""
                sample = "" if table.has_header else (str(header[i])[:18] if i < len(header) else "")
                label = f"{i + 1}: {name}" if name else tr("Column {n}", n=i + 1) + (f"  ({sample})" if sample else "")
                cb.addItem(label, i)
            cb.setCurrentIndex(max(0, cb.findData(table.mapping.get(fld))))
            cb.currentIndexChanged.connect(self._update)
            self.col_combos[fld] = cb
            cform.addRow(importers.FIELD_LABELS[fld], cb)
        self.chk_header = QtWidgets.QCheckBox(tr("First row is a header"))
        self.chk_header.setChecked(table.has_header)
        self.chk_header.toggled.connect(self._update)
        cform.addRow(self.chk_header)
        tidy_form(cform)
        self.col_box.setVisible(table.kind != "subtitles")
        top.addWidget(self.col_box, 1)

        # timing
        tbox = QtWidgets.QGroupBox(tr("Timing"))
        tform = QtWidgets.QFormLayout(tbox)
        self.combo_fps = QtWidgets.QComboBox()
        for f in FPS_CHOICES:
            self.combo_fps.addItem(tr("{f:g} fps", f=f), f)
        best = min(range(len(FPS_CHOICES)), key=lambda i: abs(FPS_CHOICES[i] - fps))
        self.combo_fps.setCurrentIndex(best)
        self.combo_fps.currentIndexChanged.connect(self._update)
        self.edit_offset = QtWidgets.QLineEdit("00:00:00:00")
        self.edit_offset.setToolTip(tr("Scripts often count from the programme start (01:00:00:00 or 10:00:00:00)\n"
                                    "while the video file starts at zero: this much is subtracted from every line."))
        self.edit_offset.textEdited.connect(self._offset_edited)
        self.edit_offset.editingFinished.connect(self._update)
        tform.addRow(tr("Frame rate"), self.combo_fps)
        tform.addRow(tr("Programme start"), self.edit_offset)
        self.lbl_offset_hint = QtWidgets.QLabel("")
        self.lbl_offset_hint.setObjectName("hint")
        self.lbl_offset_hint.setWordWrap(True)
        tform.addRow(self.lbl_offset_hint)
        if has_existing:
            self.rb_replace = QtWidgets.QRadioButton(tr("Replace the current script"))
            self.rb_add = QtWidgets.QRadioButton(tr("Add to it"))
            self.rb_replace.setChecked(True)
            tform.addRow(self.rb_replace)
            tform.addRow(self.rb_add)
        else:
            self.rb_replace = self.rb_add = None
        tidy_form(tform)
        top.addWidget(tbox, 1)
        lay.addLayout(top)

        self.preview = QtWidgets.QTableWidget(0, 5)
        self.preview.setHorizontalHeaderLabels(["#", tr("TC in"), tr("TC out"), tr("Character"), tr("Line")])
        self.preview.verticalHeader().setVisible(False)
        self.preview.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.preview.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.NoSelection)
        self.preview.horizontalHeader().setStretchLastSection(True)
        self.preview.setStyleSheet(
            f"QTableWidget {{ background: {palette.BG_PANEL}; border: 1px solid {palette.BORDER}; border-radius: 10px;"
            f" gridline-color: {palette.BORDER}; }}"
            f" QHeaderView::section {{ background: {palette.BG_RAISED}; color: {palette.TEXT_SECONDARY};"
            f" border: none; padding: 5px 8px; font-weight: 600; }}"
        )
        lay.addWidget(self.preview, 1)
        self.lbl_status = QtWidgets.QLabel("")
        lay.addWidget(self.lbl_status)

        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.btn_ok = buttons.addButton(tr("Import"), QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        self.btn_ok.setObjectName("primaryBtn")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

        self._suggest_offset()
        self._update()

    # ------------------------------------------------------------------ logic
    def _fps(self) -> float:
        return float(self.combo_fps.currentData())

    def _offset_edited(self, _text: str) -> None:
        self._offset_touched = True

    def _raw_cues(self) -> List[Cue]:
        self.table.has_header = self.chk_header.isChecked()
        self.table.mapping = {f: cb.currentData() for f, cb in self.col_combos.items() if cb.currentData() is not None}
        return importers.cues_from_table(self.table, self._fps())

    def _suggest_offset(self) -> None:
        try:
            raw = self._raw_cues()
        except ValueError:
            return
        off = importers.suggest_offset(raw, self.video_duration, self._fps())
        self.edit_offset.setText(format_timecode(off, self._fps()))
        if off:
            self.lbl_offset_hint.setText(
                tr("The script starts at {v1}, after the end of the picture: the programme start is subtracted.", v1=format_timecode(min(c.start for c in raw), self._fps()))
            )

    def _update(self) -> None:
        try:
            cues = self._raw_cues()
            err = ""
        except ValueError as exc:
            cues, err = [], str(exc)
        off = parse_timecode(self.edit_offset.text(), self._fps()) or 0.0
        importers.apply_offset(cues, off)
        importers.number_cues(cues)
        self.result_cues = cues
        fps = self._fps()
        self.preview.setRowCount(min(len(cues), 200))
        for r, c in enumerate(cues[:200]):
            vals = [c.number, format_timecode(c.start, fps), format_timecode(c.end, fps), c.character, c.text]
            for col, v in enumerate(vals):
                self.preview.setItem(r, col, QtWidgets.QTableWidgetItem(v))
        self.preview.resizeColumnsToContents()
        self.preview.horizontalHeader().setStretchLastSection(True)
        if err:
            self.lbl_status.setText(err)
            self.lbl_status.setStyleSheet(f"color: {palette.SYNC_OFF};")
        else:
            chars = len({c.character for c in cues if c.character})
            late = sum(1 for c in cues if self.video_duration and c.start > self.video_duration)
            msg = tr("{n} lines · {chars} characters", n=len(cues), chars=chars)
            if late:
                msg += tr(" · {n} start after the end of the picture — check the programme start", n=late)
            self.lbl_status.setText(msg)
            self.lbl_status.setStyleSheet(f"color: {palette.SYNC_CLOSE if late else palette.TEXT_SECONDARY};")
        self.btn_ok.setEnabled(bool(cues))
        self.btn_ok.setText(tr("Import {v1} lines", v1=len(cues)) if cues else tr("Import"))

    def _accept(self) -> None:
        self._update()
        if not self.result_cues:
            return
        self.replace = self.rb_replace is None or self.rb_replace.isChecked()
        self.accept()

    def fps(self) -> float:
        return self._fps()

    def offset(self) -> float:
        return parse_timecode(self.edit_offset.text(), self._fps()) or 0.0


__all__ = ["ScriptImportDialog"]
