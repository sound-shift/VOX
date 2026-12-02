"""Start screen — recent projects, or a new project with name, folder, workflow and voice preset."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from PySide6 import QtCore, QtGui, QtWidgets

from app.dsp.presets import PRESETS
from app.dsp.workflows import WORKFLOWS
from app.ui import palette
from app.ui.icons import icon, pixmap
from app.ui.theme import tidy_form
from app.i18n import tr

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


def _card() -> tuple[QtWidgets.QFrame, QtWidgets.QVBoxLayout]:
    card = QtWidgets.QFrame()
    card.setObjectName("card")
    card.setStyleSheet(f"QFrame#card {{ background: {palette.BG_PANEL}; border: 1px solid {palette.BORDER}; border-radius: 14px; }}")
    lay = QtWidgets.QVBoxLayout(card)
    lay.setContentsMargins(16, 14, 16, 16)
    lay.setSpacing(10)
    return card, lay


class _Hero(QtWidgets.QWidget):
    """Left brand panel: gradient, logo, tagline, what VOX does."""

    FEATURES = (
        ("film", tr("Dub to picture"), tr("streamers, timecode, cycle recording")),
        ("lips", tr("Lip sync"), tr("reads the lips, aligns takes, checks every phrase")),
        ("wand", tr("Clean voice live"), tr("denoise, de-reverb, EQ and loudness as you listen")),
    )

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedWidth(320)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        r = QtCore.QRectF(self.rect())
        g = QtGui.QLinearGradient(r.topLeft(), r.bottomRight())
        g.setColorAt(0.0, QtGui.QColor("#2a1410"))
        g.setColorAt(0.55, QtGui.QColor("#160d0c"))
        g.setColorAt(1.0, QtGui.QColor(palette.BG_DEEP))
        p.fillRect(r, QtGui.QBrush(g))
        glow = QtGui.QRadialGradient(QtCore.QPointF(60, 40), 260)
        glow.setColorAt(0.0, QtGui.QColor(255, 120, 70, 90))
        glow.setColorAt(1.0, QtGui.QColor(255, 120, 70, 0))
        p.fillRect(r, QtGui.QBrush(glow))
        # waveform motif
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(QtGui.QColor(255, 140, 90, 38))
        import math
        for i in range(48):
            h = 18 + 60 * abs(math.sin(i * 0.42) * math.cos(i * 0.13))
            p.drawRoundedRect(QtCore.QRectF(20 + i * 6, r.height() - 70 - h / 2, 3, h), 1.5, 1.5)
        icon_path = Path(__file__).resolve().parent / "vox.png"
        if icon_path.exists():
            p.drawPixmap(QtCore.QRectF(32, 40, 52, 52), QtGui.QPixmap(str(icon_path)), QtCore.QRectF(0, 0, 256, 256))
        p.setPen(QtGui.QColor("#ffffff"))
        p.setFont(QtGui.QFont("Segoe UI", 30, QtGui.QFont.Weight.Black))
        p.drawText(QtCore.QPointF(96, 82), tr("VOX"))
        p.setPen(QtGui.QColor(255, 255, 255, 170))
        p.setFont(QtGui.QFont("Segoe UI", 10))
        p.drawText(QtCore.QRectF(32, 104, r.width() - 56, 44), QtCore.Qt.TextFlag.TextWordWrap,
                   tr("Voice-over and dubbing studio for small teams and freelancers"))
        y = 172
        for ic, title, sub in self.FEATURES:
            p.setBrush(QtGui.QColor(255, 255, 255, 18))
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.drawRoundedRect(QtCore.QRectF(32, y, 34, 34), 9, 9)
            p.drawPixmap(QtCore.QPointF(41, y + 9), pixmap(ic, palette.BRAND_A, 16))
            p.setPen(QtGui.QColor("#ffffff"))
            p.setFont(QtGui.QFont("Segoe UI", 10, QtGui.QFont.Weight.Bold))
            p.drawText(QtCore.QPointF(78, y + 15), title)
            p.setPen(QtGui.QColor(255, 255, 255, 140))
            p.setFont(QtGui.QFont("Segoe UI", 8))
            p.drawText(QtCore.QRectF(78, y + 19, r.width() - 100, 30), QtCore.Qt.TextFlag.TextWordWrap, sub)
            y += 62
        p.setPen(QtGui.QColor(255, 255, 255, 90))
        p.setFont(QtGui.QFont("Segoe UI", 8))
        from app import __version__
        p.drawText(QtCore.QPointF(32, r.height() - 18), f"v{__version__}")
        p.end()


class StartScreen(QtWidgets.QDialog):
    def __init__(self, settings=None, default_dir: Optional[Path] = None, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.default_dir = Path(default_dir) if default_dir else Path.home()
        self.setWindowTitle(tr("VOX — VoiceOverXeaven"))
        self.setModal(True)
        self.resize(860, 520)
        self.selection = StartSelection(mode="podcast", preset_key="male_low")
        self.setStyleSheet(f"QDialog {{ background: {palette.BG_DEEP}; }}")
        self._build_ui()

    # ------------------------------------------------------------------ ui
    def _build_ui(self) -> None:
        self.resize(1000, 600)
        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(_Hero(self))

        content = QtWidgets.QVBoxLayout()
        content.setContentsMargins(28, 26, 28, 22)
        content.setSpacing(16)
        outer.addLayout(content, stretch=1)

        cols = QtWidgets.QHBoxLayout()
        cols.setSpacing(18)
        content.addLayout(cols, stretch=1)

        # ---- recent
        recent_card, left = _card()
        left.addWidget(self._section_label(tr("Recent projects")))
        self.list_recent = QtWidgets.QListWidget()
        self.list_recent.itemDoubleClicked.connect(lambda _i: self._open_selected())
        self.list_recent.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_recent.setTextElideMode(QtCore.Qt.TextElideMode.ElideMiddle)
        self.list_recent.setSpacing(2)
        self.list_recent.setIconSize(QtCore.QSize(18, 18))
        left.addWidget(self.list_recent, stretch=1)
        row = QtWidgets.QHBoxLayout()
        self.btn_open_recent = QtWidgets.QPushButton(tr("Open"))
        self.btn_open_recent.clicked.connect(self._open_selected)
        btn_browse = QtWidgets.QPushButton(tr("Open other…"))
        btn_browse.setIcon(icon("folder", palette.TEXT_SECONDARY, 16))
        btn_browse.clicked.connect(self._open_other)
        row.addWidget(self.btn_open_recent)
        row.addWidget(btn_browse)
        row.addStretch(1)
        left.addLayout(row)
        cols.addWidget(recent_card, stretch=5)

        # ---- new
        new_card, right = _card()
        right.addWidget(self._section_label(tr("New project")))
        tiles = QtWidgets.QHBoxLayout()
        tiles.setSpacing(8)
        self.mode_combo = QtWidgets.QComboBox(self)  # source of truth for the mode (kept for the API)
        self.mode_combo.addItem(tr("Podcast — short takes"), userData="podcast")
        self.mode_combo.addItem(tr("Audiobook — long takes"), userData="audiobook")
        self.mode_combo.addItem(tr("Dubbing / ADR — to picture"), userData="adr")
        self.mode_combo.hide()
        self._tiles = QtWidgets.QButtonGroup(self)
        for i, (label, ic) in enumerate(((tr("Podcast"), "mic"), (tr("Audiobook"), "wave"), (tr("Dubbing"), "film"))):
            b = QtWidgets.QToolButton()
            b.setText(label)
            b.setIcon(icon(ic, palette.TEXT_SECONDARY, 24, active_color=palette.BRAND_A))
            b.setIconSize(QtCore.QSize(24, 24))
            b.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            b.setCheckable(True)
            b.setMinimumSize(92, 70)
            b.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
            b.setStyleSheet(
                f"QToolButton {{ background: {palette.BG_RAISED}; border: 1px solid {palette.BORDER}; border-radius: 12px;"
                f" color: {palette.TEXT_SECONDARY}; font-weight: 700; padding: 8px; }}"
                f" QToolButton:hover {{ border-color: {palette.BORDER_LIGHT}; }}"
                f" QToolButton:checked {{ background: rgba(255,138,76,0.12); border-color: {palette.ACCENT_ORANGE}; color: {palette.TEXT_PRIMARY}; }}"
            )
            self._tiles.addButton(b, i)
            tiles.addWidget(b)
        self._tiles.idClicked.connect(self.mode_combo.setCurrentIndex)
        self._tiles.button(0).setChecked(True)
        right.addLayout(tiles)
        form = QtWidgets.QFormLayout()
        form.setSpacing(8)
        self.edit_name = QtWidgets.QLineEdit(tr("Session {date}", date=time.strftime('%Y-%m-%d')))
        form.addRow(tr("Name"), self.edit_name)
        folder_row = QtWidgets.QHBoxLayout()
        self.edit_folder = QtWidgets.QLineEdit(str(self.default_dir))
        btn_folder = QtWidgets.QPushButton(tr("Browse"))
        btn_folder.clicked.connect(self._choose_folder)
        folder_row.addWidget(self.edit_folder)
        folder_row.addWidget(btn_folder)
        form.addRow(tr("Folder"), folder_row)
        self.preset_combo = QtWidgets.QComboBox(self)
        for key, preset in PRESETS.items():
            self.preset_combo.addItem(tr(preset.name), userData=key)
        form.addRow(tr("Voice preset"), self.preset_combo)
        right.addLayout(tidy_form(form))
        self.hint = QtWidgets.QLabel("")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet(f"color: {palette.TEXT_SECONDARY}; font-size: 11px;")
        right.addWidget(self.hint)
        self.path_preview = QtWidgets.QLabel("")
        self.path_preview.setWordWrap(True)
        self.path_preview.setStyleSheet(f"color: {palette.TEXT_DIM}; font-size: 10px;")
        right.addWidget(self.path_preview)
        right.addStretch(1)
        cols.addWidget(new_card, stretch=6)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self.mode_combo.currentIndexChanged.connect(lambda i: self._tiles.button(i).setChecked(True))

        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch(1)
        cancel = QtWidgets.QPushButton(tr("Quit"))
        cancel.setObjectName("ghostBtn")
        cancel.clicked.connect(self.reject)
        self.btn_create = QtWidgets.QPushButton(tr("Create project"))
        self.btn_create.setObjectName("primaryBtn")
        self.btn_create.setIcon(icon("plus", "#ffffff", 16))
        self.btn_create.clicked.connect(self._create)
        buttons.addWidget(cancel)
        buttons.addWidget(self.btn_create)
        content.addLayout(buttons)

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
            item = QtWidgets.QListWidgetItem(icon("folder", palette.BRAND_A, 18), f"{p.stem}\n{when} · {p.parent.name}")
            item.setData(QtCore.Qt.ItemDataRole.UserRole, str(p))
            item.setToolTip(str(p))
            self.list_recent.addItem(item)
        if paths:
            self.list_recent.setCurrentRow(0)
        else:
            self.list_recent.addItem(tr("No recent projects yet"))
            self.list_recent.item(0).setFlags(QtCore.Qt.ItemFlag.NoItemFlags)
        self.btn_open_recent.setEnabled(bool(paths))

    def _target_path(self) -> Path:
        name = safe_name(self.edit_name.text())
        folder = Path(self.edit_folder.text().strip() or str(self.default_dir))
        return folder / name / f"{name}.voxproj"

    def _update_preview(self) -> None:
        target = self._target_path()
        warn = tr("  — already exists, will be opened") if target.exists() else ""
        self.path_preview.setText(tr("Will be saved as {target}{warn}\nRecorded takes go to {stem}_audio next to it.", target=target, warn=warn, stem=target.stem))

    def _choose_folder(self) -> None:
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, tr("Projects folder"), self.edit_folder.text())
        if folder:
            self.edit_folder.setText(folder)

    def _on_mode_changed(self) -> None:
        mode = self.mode_combo.currentData()
        if mode == "adr":
            idx = self.preset_combo.findData("adr_dialog")
            if idx >= 0:
                self.preset_combo.setCurrentIndex(idx)
            self.hint.setText(
                tr("Dubbing / ADR: import the picture, VOX reads the lips. Record lines in cycles, "
                "align takes to the original and check sync phrase by phrase.")
            )
        elif mode == "audiobook":
            self.hint.setText(tr("Audiobook: long takes, gate and de-reverb on by default."))
        else:
            self.hint.setText(tr("Podcast: short takes. Ctrl+wheel zooms the timeline."))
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
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, tr("Open project"), str(self.default_dir), tr("VOX project") + " (*.voxproj)")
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
