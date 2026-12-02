"""Export dialog — what to export, where, in which format and to which loudness target."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from PySide6 import QtWidgets

from app.ui.start_screen import safe_name
from app.ui.theme import tidy_form
from app.i18n import tr

LOUDNESS_TARGETS = [
    (tr("Broadcast / EBU R128 (−23 LUFS)"), -23.0),
    (tr("Audiobook / ACX (−20 LUFS, peaks ≤ −3 dB)"), -20.0),
    (tr("Podcast (−16 LUFS)"), -16.0),
    (tr("Streaming / YouTube (−14 LUFS)"), -14.0),
]

SCOPE_PROJECT = "project"
SCOPE_LOOP = "loop"
SCOPE_MARKERS = "markers"


@dataclass
class ExportJob:
    start: float
    end: float
    path: Path
    label: str


@dataclass
class ExportPlan:
    jobs: List[ExportJob]
    fmt: str
    target_lufs: float
    scope: str


def marker_regions(markers: List[Tuple[float, str]], content_end: float) -> List[Tuple[float, float, str]]:
    """Each marker starts a region that ends at the next marker (the last one at *content_end*)."""
    ordered = sorted(markers, key=lambda m: m[0])
    out = []
    for i, (pos, name) in enumerate(ordered):
        end = ordered[i + 1][0] if i + 1 < len(ordered) else content_end
        if end - pos >= 0.05:
            out.append((pos, end, name))
    return out


class ExportDialog(QtWidgets.QDialog):
    def __init__(
        self,
        parent,
        *,
        content: Tuple[float, float],
        loop: Optional[Tuple[float, float]],
        markers: List[Tuple[float, str]],
        default_dir: Path,
        default_name: str,
        last_target: float = -23.0,
        last_format: str = "wav",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Export"))
        self.setMinimumWidth(520)
        self.content = content
        self.loop = loop
        self.regions = marker_regions(markers, content[1])
        self.plan: Optional[ExportPlan] = None

        form = QtWidgets.QFormLayout(self)
        self.rb_project = QtWidgets.QRadioButton(tr("Whole project ({v1:.1f}–{v3:.1f} s)", v1=content[0], v3=content[1]))
        self.rb_loop = QtWidgets.QRadioButton(
            tr("Loop region ({v1:.1f}–{v3:.1f} s)", v1=loop[0], v3=loop[1]) if loop else tr("Loop region (set [ and ] first)")
        )
        self.rb_markers = QtWidgets.QRadioButton(
            tr("One file per marker region ({v1} files)", v1=len(self.regions)) if self.regions else tr("One file per marker (add markers with M)")
        )
        self.rb_loop.setEnabled(loop is not None)
        self.rb_markers.setEnabled(bool(self.regions))
        (self.rb_loop if loop else self.rb_project).setChecked(True)
        scope_box = QtWidgets.QVBoxLayout()
        scope_box.setContentsMargins(0, 7, 0, 4)
        scope_box.setSpacing(8)
        for rb in (self.rb_project, self.rb_loop, self.rb_markers):
            scope_box.addWidget(rb)
        form.addRow(tr("Export"), scope_box)

        self.combo_fmt = QtWidgets.QComboBox()
        self.combo_fmt.addItem(tr("WAV 24-bit"), "wav")
        self.combo_fmt.addItem(tr("FLAC 24-bit"), "flac")
        self.combo_fmt.addItem(tr("MP3"), "mp3")
        self.combo_fmt.setCurrentIndex(max(0, self.combo_fmt.findData(last_format)))
        form.addRow(tr("Format"), self.combo_fmt)

        self.combo_target = QtWidgets.QComboBox()
        for label, value in LOUDNESS_TARGETS:
            self.combo_target.addItem(label, value)
        idx = next((i for i, (_l, v) in enumerate(LOUDNESS_TARGETS) if abs(v - last_target) < 0.01), 0)
        self.combo_target.setCurrentIndex(idx)
        form.addRow(tr("Loudness"), self.combo_target)

        path_row = QtWidgets.QHBoxLayout()
        self.edit_path = QtWidgets.QLineEdit(str(Path(default_dir) / f"{default_name}.wav"))
        browse = QtWidgets.QPushButton(tr("Browse"))
        browse.clicked.connect(self._browse)
        path_row.addWidget(self.edit_path)
        path_row.addWidget(browse)
        form.addRow(tr("File"), path_row)
        self.lbl_note = QtWidgets.QLabel("")
        self.lbl_note.setWordWrap(True)
        self.lbl_note.setStyleSheet("color: #8a8f98; font-size: 10px;")
        form.addRow(self.lbl_note)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).setText(tr("Export"))
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        tidy_form(form)

        for w in (self.rb_project, self.rb_loop, self.rb_markers):
            w.toggled.connect(self._update_note)
        self.combo_fmt.currentIndexChanged.connect(self._sync_suffix)
        self._update_note()

    def _scope(self) -> str:
        if self.rb_markers.isChecked():
            return SCOPE_MARKERS
        if self.rb_loop.isChecked():
            return SCOPE_LOOP
        return SCOPE_PROJECT

    def _sync_suffix(self) -> None:
        p = Path(self.edit_path.text())
        self.edit_path.setText(str(p.with_suffix("." + self.combo_fmt.currentData())))

    def _update_note(self) -> None:
        if self._scope() == SCOPE_MARKERS:
            stem = Path(self.edit_path.text()).stem
            names = [f"{stem} - {i + 1:02d} - {safe_name(n)}" for i, (_a, _b, n) in enumerate(self.regions[:3])]
            self.lbl_note.setText(tr("Files: ") + ", ".join(names) + (" …" if len(self.regions) > 3 else ""))
        else:
            self.lbl_note.setText(tr("Guide tracks (Picture Lock) are never exported. Each file is normalised on its own."))

    def _browse(self) -> None:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, tr("Export to"), self.edit_path.text(), tr("Audio") + " (*.wav *.flac *.mp3)")
        if path:
            self.edit_path.setText(path)
            self._sync_suffix()
            self._update_note()

    def _accept(self) -> None:
        fmt = self.combo_fmt.currentData()
        base = Path(self.edit_path.text().strip()).with_suffix("." + fmt)
        scope = self._scope()
        if scope == SCOPE_MARKERS:
            jobs = [
                ExportJob(a, b, base.with_name(f"{base.stem} - {i + 1:02d} - {safe_name(name)}{base.suffix}"), name)
                for i, (a, b, name) in enumerate(self.regions)
            ]
        elif scope == SCOPE_LOOP and self.loop:
            jobs = [ExportJob(self.loop[0], self.loop[1], base, "loop")]
        else:
            jobs = [ExportJob(self.content[0], self.content[1], base, "project")]
        self.plan = ExportPlan(jobs=jobs, fmt=fmt, target_lufs=float(self.combo_target.currentData()), scope=scope)
        self.accept()


__all__ = ["ExportDialog", "ExportPlan", "ExportJob", "marker_regions", "LOUDNESS_TARGETS"]
