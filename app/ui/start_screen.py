"""Start screen — recent projects, or a new project with name, folder, workflow and voice preset."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from PySide6 import QtCore, QtWidgets

from app.dsp.presets import PRESETS
from app.dsp.workflows import WORKFLOWS
from app.ui import palette

RECENT_MAX = 12


@dataclass
class StartSelection:
    mode: str
    preset_key: str
    project_path: Optional[Path] = None
    is_new: bool = True


def recent_projects(settings) -> List[Path]:
    out = []
    for item in settings.get_option("projects", "recent", []) or []:
        p = Path(item)
        if p.exists() and p not in out:
            out.append(p)
    return out


def remember_project(settings, path: Path) -> None:
    path = Path(path).resolve()
    items = [str(path)] + [p for p in (settings.get_option("projects", "recent", []) or []) if Path(p).resolve() != path]
    settings.set_option("projects", "recent", items[:RECENT_MAX])


def safe_name(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip().strip(".")
    return name or "Untitled"


class StartScreen(QtWidgets.QDialog):
    def __init__(self, settings=None, default_dir: Optional[Path] = None, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.default_dir = Path(default_dir) if default_dir else Path.home()
        self.setWindowTitle("VOX — VoiceOverXeaven")
        self.setModal(True)
        self.resize(860, 520)
        self.selection = StartSelection(mode="podcast", preset_key="male_low")
        self.setStyleSheet(f"background: {palette.BG_DEEP}; color: {palette.TEXT_PRIMARY};")
        self._build_ui()

    # ------------------------------------------------------------------ ui
    def _build_ui(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(36, 28, 36, 24)
        outer.setSpacing(14)

        head = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("VOX")
        title.setStyleSheet(f"font-size: 38px; font-weight: 800; color: {palette.ACCENT_ORANGE}; letter-spacing: 4px;")
        subtitle = QtWidgets.QLabel("VoiceOverXeaven")
        subtitle.setStyleSheet(f"font-size: 14px; color: {palette.TEXT_SECONDARY}; padding-top: 18px;")
        head.addWidget(title)
        head.addWidget(subtitle)
        head.addStretch(1)
        outer.addLayout(head)

        cols = QtWidgets.QHBoxLayout()
        cols.setSpacing(28)
        outer.addLayout(cols, stretch=1)

        # ---- recent
        left = QtWidgets.QVBoxLayout()
        left.addWidget(self._section_label("Recent projects"))
        self.list_recent = QtWidgets.QListWidget()
        self.list_recent.setStyleSheet(f"background: {palette.BG_PANEL}; border: 1px solid {palette.BORDER};")
        self.list_recent.itemDoubleClicked.connect(lambda _i: self._open_selected())
        self.list_recent.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_recent.setTextElideMode(QtCore.Qt.TextElideMode.ElideMiddle)
        self.list_recent.setSpacing(3)
        left.addWidget(self.list_recent, stretch=1)
        row = QtWidgets.QHBoxLayout()
        self.btn_open_recent = QtWidgets.QPushButton("Open")
        self.btn_open_recent.clicked.connect(self._open_selected)
        btn_browse = QtWidgets.QPushButton("Open other…")
        btn_browse.clicked.connect(self._open_other)
        row.addWidget(self.btn_open_recent)
        row.addWidget(btn_browse)
        row.addStretch(1)
        left.addLayout(row)
        cols.addLayout(left, stretch=6)

        # ---- new
        right = QtWidgets.QVBoxLayout()
        right.addWidget(self._section_label("New project"))
        form = QtWidgets.QFormLayout()
        self.edit_name = QtWidgets.QLineEdit(f"Session {time.strftime('%Y-%m-%d')}")
        form.addRow("Name", self.edit_name)
        folder_row = QtWidgets.QHBoxLayout()
        self.edit_folder = QtWidgets.QLineEdit(str(self.default_dir))
        btn_folder = QtWidgets.QPushButton("Browse")
        btn_folder.clicked.connect(self._choose_folder)
        folder_row.addWidget(self.edit_folder)
        folder_row.addWidget(btn_folder)
        form.addRow("Folder", folder_row)
        self.mode_combo = QtWidgets.QComboBox(self)
        self.mode_combo.addItem("Podcast — short takes", userData="podcast")
        self.mode_combo.addItem("Audiobook — long takes", userData="audiobook")
        self.mode_combo.addItem("ADR — dub to picture", userData="adr")
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        form.addRow("Workflow", self.mode_combo)
        self.preset_combo = QtWidgets.QComboBox(self)
        for key, preset in PRESETS.items():
            self.preset_combo.addItem(preset.name, userData=key)
        form.addRow("Voice preset", self.preset_combo)
        right.addLayout(form)
        self.hint = QtWidgets.QLabel("")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet(f"color: {palette.TEXT_DIM}; font-size: 11px;")
        right.addWidget(self.hint)
        self.path_preview = QtWidgets.QLabel("")
        self.path_preview.setWordWrap(True)
        self.path_preview.setStyleSheet(f"color: {palette.TEXT_DIM}; font-size: 10px;")
        right.addWidget(self.path_preview)
        right.addStretch(1)
        cols.addLayout(right, stretch=5)

        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch(1)
        cancel = QtWidgets.QPushButton("Quit")
        cancel.clicked.connect(self.reject)
        self.btn_create = QtWidgets.QPushButton("Create project")
        self.btn_create.setObjectName("primaryBtn")
        self.btn_create.clicked.connect(self._create)
        buttons.addWidget(cancel)
        buttons.addWidget(self.btn_create)
        outer.addLayout(buttons)

        self.edit_name.textChanged.connect(self._update_preview)
        self.edit_folder.textChanged.connect(self._update_preview)
        self._fill_recent()
        self._on_mode_changed()
        self._update_preview()
        self.btn_create.setDefault(True)

    def _section_label(self, text: str) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(text.upper())
        label.setObjectName("sectionTitle")
        return label

    def _fill_recent(self) -> None:
        self.list_recent.clear()
        paths = recent_projects(self.settings) if self.settings is not None else []
        for p in paths:
            when = time.strftime("%d.%m.%Y %H:%M", time.localtime(p.stat().st_mtime))
            item = QtWidgets.QListWidgetItem(f"{p.stem}\n{when} · {p.parent.name}")
            item.setData(QtCore.Qt.ItemDataRole.UserRole, str(p))
            item.setToolTip(str(p))
            self.list_recent.addItem(item)
        if paths:
            self.list_recent.setCurrentRow(0)
        else:
            self.list_recent.addItem("No recent projects yet")
            self.list_recent.item(0).setFlags(QtCore.Qt.ItemFlag.NoItemFlags)
        self.btn_open_recent.setEnabled(bool(paths))

    def _target_path(self) -> Path:
        name = safe_name(self.edit_name.text())
        folder = Path(self.edit_folder.text().strip() or str(self.default_dir))
        return folder / name / f"{name}.voxproj"

    def _update_preview(self) -> None:
        target = self._target_path()
        warn = "  — already exists, will be opened" if target.exists() else ""
        self.path_preview.setText(f"Will be saved as {target}{warn}\nRecorded takes go to {target.stem}_audio next to it.")

    def _choose_folder(self) -> None:
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, "Projects folder", self.edit_folder.text())
        if folder:
            self.edit_folder.setText(folder)

    def _on_mode_changed(self) -> None:
        mode = self.mode_combo.currentData()
        if mode == "adr":
            idx = self.preset_combo.findData("adr_dialog")
            if idx >= 0:
                self.preset_combo.setCurrentIndex(idx)
            self.hint.setText(
                "ADR: import the picture (Picture Lock panel). Dialog is your dub track. "
                "Capture the noise print in a pause between lines."
            )
        elif mode == "audiobook":
            self.hint.setText("Audiobook: long takes, gate and de-reverb on by default.")
        else:
            self.hint.setText("Podcast: short takes. Ctrl+wheel zooms the timeline.")
        workflow = WORKFLOWS.get(mode)
        if workflow and mode != "adr":
            idx = self.preset_combo.findData(workflow.preset_key)
            if idx >= 0:
                self.preset_combo.setCurrentIndex(idx)

    # ------------------------------------------------------------------ actions
    def _open_path(self, path: Path) -> None:
        self.selection = StartSelection(
            mode=self.mode_combo.currentData(), preset_key=self.preset_combo.currentData(),
            project_path=path, is_new=False,
        )
        super().accept()

    def _open_selected(self) -> None:
        item = self.list_recent.currentItem()
        data = item.data(QtCore.Qt.ItemDataRole.UserRole) if item is not None else None
        if data:
            self._open_path(Path(data))

    def _open_other(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Open project", str(self.default_dir), "VOX Project (*.voxproj)")
        if path:
            self._open_path(Path(path))

    def _create(self) -> None:
        target = self._target_path()
        self.selection = StartSelection(
            mode=self.mode_combo.currentData(), preset_key=self.preset_combo.currentData(),
            project_path=target, is_new=not target.exists(),
        )
        super().accept()

    def accept(self) -> None:  # Enter key
        self._create()


__all__ = ["StartScreen", "StartSelection", "recent_projects", "remember_project", "safe_name"]
