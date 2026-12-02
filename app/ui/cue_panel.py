"""Script inspector: the cue list the actor works through, line by line."""
from __future__ import annotations

from typing import Optional

from PySide6 import QtCore, QtGui, QtWidgets

from app.cues.model import (
    STATUS_APPROVED, STATUS_RECORDED, STATUS_TODO, Cue, CueList, character_color, format_timecode, parse_timecode,
)
from app.ui import palette
from app.ui.icons import icon, pixmap
from app.ui.theme import tidy_form
from app.i18n import tr

UID_ROLE = QtCore.Qt.ItemDataRole.UserRole + 1
ROW_H = 66

STATUS_LABEL = {STATUS_TODO: tr("To do"), STATUS_RECORDED: tr("Recorded"), STATUS_APPROVED: tr("Approved")}
STATUS_COLOR = {STATUS_TODO: palette.TEXT_DIM, STATUS_RECORDED: palette.SYNC_CLOSE, STATUS_APPROVED: palette.SYNC_GOOD}


class _CueDelegate(QtWidgets.QStyledItemDelegate):
    def __init__(self, panel: "CuePanel") -> None:
        super().__init__(panel)
        self.panel = panel

    def sizeHint(self, option, index) -> QtCore.QSize:  # noqa: N802
        return QtCore.QSize(option.rect.width(), ROW_H)

    def paint(self, p: QtGui.QPainter, option, index) -> None:
        cue = self.panel.cues.get(index.data(UID_ROLE)) if self.panel.cues else None
        if cue is None:
            return
        p.save()
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        r = QtCore.QRectF(option.rect).adjusted(2, 2, -4, -2)
        selected = bool(option.state & QtWidgets.QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QtWidgets.QStyle.StateFlag.State_MouseOver)
        current = cue.uid == self.panel.current_uid
        bg = palette.BG_HOVER if selected else (palette.BG_RAISED if hovered else palette.BG_PANEL)
        p.setPen(QtGui.QPen(palette.qcolor(palette.BRAND_A), 1.4) if current else QtCore.Qt.PenStyle.NoPen)
        p.setBrush(palette.qcolor(bg))
        p.drawRoundedRect(r, 8, 8)
        col = palette.qcolor(character_color(cue.character))
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(QtCore.QRectF(r.left() + 5, r.top() + 8, 3, r.height() - 16), 1.5, 1.5)

        x = r.left() + 16
        top = r.top() + 6
        fps = self.panel.cues.fps
        p.setFont(QtGui.QFont("Consolas", 8))
        p.setPen(palette.qcolor(palette.TEXT_DIM))
        num = f"#{cue.number}" if cue.number else ""
        fm = p.fontMetrics()
        p.drawText(QtCore.QPointF(x, top + 11), num)
        x_tc = x + max(30, fm.horizontalAdvance(num) + 8)
        p.drawText(QtCore.QPointF(x_tc, top + 11), format_timecode(cue.start, fps))
        x_ch = x_tc + fm.horizontalAdvance("00:00:00:00") + 10
        if cue.character:
            p.setFont(QtGui.QFont("Segoe UI", 8, QtGui.QFont.Weight.Bold))
            p.setPen(col)
            name = p.fontMetrics().elidedText(cue.character.upper(), QtCore.Qt.TextElideMode.ElideRight,
                                              int(r.right() - x_ch - 70))
            p.drawText(QtCore.QPointF(x_ch, top + 11), name)
        # status pill
        st = cue.status
        label = STATUS_LABEL[st] + (f" · {cue.takes}" if cue.takes else "")
        p.setFont(QtGui.QFont("Segoe UI", 7, QtGui.QFont.Weight.Bold))
        pw = p.fontMetrics().horizontalAdvance(label) + 14
        pill = QtCore.QRectF(r.right() - pw - 8, top + 1, pw, 15)
        sc = palette.qcolor(STATUS_COLOR[st])
        p.setPen(QtGui.QPen(sc, 1))
        p.setBrush(palette.qcolor(STATUS_COLOR[st], 40 if st != STATUS_TODO else 0))
        p.drawRoundedRect(pill, 7.5, 7.5)
        p.setPen(sc if st != STATUS_TODO else palette.qcolor(palette.TEXT_SECONDARY))
        p.drawText(pill, QtCore.Qt.AlignmentFlag.AlignCenter, label)
        # the line itself, two lines at most
        p.setFont(QtGui.QFont("Segoe UI", 9))
        p.setPen(palette.qcolor(palette.TEXT_PRIMARY if st != STATUS_APPROVED else palette.TEXT_SECONDARY))
        text_rect = QtCore.QRectF(x, top + 18, r.right() - x - 8, r.bottom() - top - 20)
        text = _elide_lines(p.fontMetrics(), cue.text, int(text_rect.width()), 2)
        p.drawText(text_rect, QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop, text)
        p.restore()


def _elide_lines(fm: QtGui.QFontMetrics, text: str, width: int, max_lines: int) -> str:
    words = text.split()
    lines, cur, i = [], "", 0
    while i < len(words):
        trial = f"{cur} {words[i]}".strip()
        if fm.horizontalAdvance(trial) <= width or not cur:
            cur = trial
            i += 1
            continue
        lines.append(cur)
        cur = ""
        if len(lines) == max_lines - 1:
            rest = " ".join(words[i:])
            lines.append(fm.elidedText(rest, QtCore.Qt.TextElideMode.ElideRight, width))
            return "\n".join(lines)
    if cur:
        lines.append(fm.elidedText(cur, QtCore.Qt.TextElideMode.ElideRight, width))
    return "\n".join(lines[:max_lines])


class CuePanel(QtWidgets.QWidget):
    importRequested = QtCore.Signal()
    cueSelected = QtCore.Signal(str)  # click: put the playhead on the line
    cueActivated = QtCore.Signal(str)  # double click / Enter: loop the line and rehearse it
    recordRequested = QtCore.Signal(str)
    statusRequested = QtCore.Signal(str, str)
    editRequested = QtCore.Signal(str)
    deleteRequested = QtCore.Signal(str)
    addRequested = QtCore.Signal()
    reportRequested = QtCore.Signal()
    clearRequested = QtCore.Signal()
    stepRequested = QtCore.Signal(int)  # -1 previous line, +1 next line
    overlayToggled = QtCore.Signal(bool)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.cues: Optional[CueList] = None
        self.current_uid: Optional[str] = None
        self._build_ui()
        self.set_cues(None)

    # ------------------------------------------------------------------ ui
    def _build_ui(self) -> None:
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)

        head = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel(tr("SCRIPT"))
        title.setObjectName("sectionTitle")
        self.lbl_source = QtWidgets.QLabel("")
        self.lbl_source.setObjectName("hint")
        head.addWidget(title)
        head.addWidget(self.lbl_source, 1)
        self.btn_more = QtWidgets.QToolButton()
        self.btn_more.setText("⋯")
        self.btn_more.setToolTip(tr("More"))
        self.btn_more.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_more.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        self.btn_more.setFixedSize(32, 26)
        menu = QtWidgets.QMenu(self.btn_more)
        menu.addAction(tr("Import script…"), self.importRequested.emit)
        menu.addAction(tr("Add line at loop / playhead"), self.addRequested.emit)
        menu.addSeparator()
        menu.addAction(tr("Export status report (CSV)…"), self.reportRequested.emit)
        menu.addSeparator()
        menu.addAction(tr("Remove script…"), self.clearRequested.emit)
        self.btn_more.setMenu(menu)
        head.addWidget(self.btn_more)
        lay.addLayout(head)

        # empty state
        self.empty = QtWidgets.QFrame()
        self.empty.setObjectName("emptyCard")
        self.empty.setStyleSheet(
            f"QFrame#emptyCard {{ background: {palette.BG_PANEL}; border: 1px dashed {palette.BORDER_LIGHT}; border-radius: 12px; }}"
        )
        el = QtWidgets.QVBoxLayout(self.empty)
        el.setContentsMargins(16, 22, 16, 22)
        el.setSpacing(10)
        ic = QtWidgets.QLabel()
        ic.setPixmap(pixmap("script", palette.TEXT_DIM, 34))
        ic.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        ic.setStyleSheet("border: none;")
        msg = QtWidgets.QLabel(
            tr("Load the dubbing script: subtitles (SRT, VTT) or a cue sheet (Excel, CSV).\n\n"
            "Every line gets its place on the timeline, its text runs over the picture, "
            "and you record the film line by line.")
        )
        msg.setWordWrap(True)
        msg.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        msg.setStyleSheet(f"color: {palette.TEXT_SECONDARY}; border: none;")
        self.btn_import = QtWidgets.QPushButton(tr(" Import script"))
        self.btn_import.setObjectName("primaryBtn")
        self.btn_import.setIcon(icon("import", "#ffffff", 16))
        self.btn_import.clicked.connect(self.importRequested.emit)
        el.addWidget(ic)
        el.addWidget(msg)
        el.addWidget(self.btn_import)
        lay.addWidget(self.empty)

        # filled state
        self.body = QtWidgets.QWidget()
        bl = QtWidgets.QVBoxLayout(self.body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(8)
        self.progress = QtWidgets.QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.progress.setStyleSheet(
            f"QProgressBar {{ background: {palette.BG_RAISED}; border: none; border-radius: 3px; }}"
            f" QProgressBar::chunk {{ background: {palette.SYNC_GOOD}; border-radius: 3px; }}"
        )
        self.lbl_stats = QtWidgets.QLabel("")
        self.lbl_stats.setObjectName("hint")
        bl.addWidget(self.lbl_stats)
        bl.addWidget(self.progress)

        filt = QtWidgets.QHBoxLayout()
        filt.setSpacing(6)
        self.combo_char = QtWidgets.QComboBox()
        self.combo_char.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_char.setMinimumContentsLength(8)
        self.combo_char.setToolTip(tr("Show the lines of one character (the actor in the booth)"))
        self.combo_char.currentIndexChanged.connect(self._apply_filter)
        self.chk_todo = QtWidgets.QCheckBox(tr("To do"))
        self.chk_todo.setToolTip(tr("Hide lines that are already approved"))
        self.chk_todo.toggled.connect(self._apply_filter)
        filt.addWidget(self.combo_char, 1)
        filt.addWidget(self.chk_todo)
        bl.addLayout(filt)
        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText(tr("Search the script…"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        bl.addWidget(self.search)

        self.list = QtWidgets.QListWidget()
        self.list.setItemDelegate(_CueDelegate(self))
        self.list.setMouseTracking(True)
        self.list.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setUniformItemSizes(True)
        self.list.setStyleSheet(
            "QListWidget { background: transparent; border: none; }"
            " QListWidget::item { background: transparent; border: none; }"
        )
        self.list.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._context_menu)
        self.list.itemClicked.connect(lambda it: self.cueSelected.emit(it.data(UID_ROLE)))
        self.list.itemActivated.connect(lambda it: self.cueActivated.emit(it.data(UID_ROLE)))
        bl.addWidget(self.list, 1)

        nav = QtWidgets.QHBoxLayout()
        nav.setSpacing(6)
        self.btn_prev = QtWidgets.QPushButton()
        self.btn_prev.setIcon(icon("nudge_left", palette.TEXT_PRIMARY, 16))
        self.btn_prev.setToolTip(tr("Previous line (Page Up)"))
        self.btn_prev.clicked.connect(lambda: self.stepRequested.emit(-1))
        self.btn_next = QtWidgets.QPushButton()
        self.btn_next.setIcon(icon("nudge_right", palette.TEXT_PRIMARY, 16))
        self.btn_next.setToolTip(tr("Next line (Page Down)"))
        self.btn_next.clicked.connect(lambda: self.stepRequested.emit(1))
        for b in (self.btn_prev, self.btn_next):
            b.setFixedWidth(40)
        self.btn_record = QtWidgets.QPushButton(tr(" Record line"))
        self.btn_record.setObjectName("primaryBtn")
        self.btn_record.setIcon(icon("record!", "#ffffff", 14))
        self.btn_record.setToolTip(tr("Loop the selected line and record it once with pre-roll (like P)"))
        self.btn_record.clicked.connect(self._record_selected)
        self.btn_ok = QtWidgets.QPushButton()
        self.btn_ok.setIcon(icon("check", palette.SYNC_GOOD, 16))
        self.btn_ok.setToolTip(tr("Approve the selected line"))
        self.btn_ok.setFixedWidth(40)
        self.btn_ok.clicked.connect(self._approve_selected)
        nav.addWidget(self.btn_prev)
        nav.addWidget(self.btn_record, 1)
        nav.addWidget(self.btn_ok)
        nav.addWidget(self.btn_next)
        bl.addLayout(nav)
        self.chk_overlay = QtWidgets.QCheckBox(tr("Text over the picture"))
        self.chk_overlay.setChecked(True)
        self.chk_overlay.toggled.connect(self.overlayToggled.emit)
        bl.addWidget(self.chk_overlay)
        lay.addWidget(self.body, 1)

    # ------------------------------------------------------------------ data
    def set_cues(self, cues: Optional[CueList]) -> None:
        self.cues = cues if cues else None
        has = self.cues is not None
        self.empty.setVisible(not has)
        self.body.setVisible(has)
        if not has:
            self.lbl_source.setText("")
            self.list.clear()
            return
        from pathlib import Path

        self.lbl_source.setText(Path(self.cues.source).name if self.cues.source else "")
        self.combo_char.blockSignals(True)
        keep = self.combo_char.currentData()
        self.combo_char.clear()
        self.combo_char.addItem(tr("All characters"), None)
        for name in self.cues.characters():
            n = sum(1 for c in self.cues if c.character == name)
            self.combo_char.addItem(pixmap_dot(character_color(name)), f"{name}  ({n})", name)
        i = self.combo_char.findData(keep)
        self.combo_char.setCurrentIndex(max(0, i))
        self.combo_char.blockSignals(False)
        self._rebuild()

    def _rebuild(self) -> None:
        sel = self.selected_uid()
        self.list.clear()
        if not self.cues:
            return
        for cue in self.cues:
            it = QtWidgets.QListWidgetItem()
            it.setData(UID_ROLE, cue.uid)
            it.setSizeHint(QtCore.QSize(10, ROW_H))
            self.list.addItem(it)
        self._apply_filter()
        if sel:
            self.select(sel, scroll=False)
        self.update_stats()

    def update_stats(self) -> None:
        if not self.cues:
            return
        s = self.cues.stats()
        self.lbl_stats.setText(tr("{v0} lines · {v2} recorded · {v4} approved", v0=s['total'], v2=s['recorded'], v4=s['approved']))
        self.progress.setMaximum(max(1, s["total"]))
        self.progress.setValue(s["approved"])
        self.list.viewport().update()

    def refresh(self) -> None:
        """Statuses or text changed (same lines)."""
        if self.cues and self.list.count() != len(self.cues):
            self.set_cues(self.cues)
            return
        self.update_stats()
        self._apply_filter()

    def _apply_filter(self) -> None:
        if not self.cues:
            return
        who = self.combo_char.currentData()
        needle = self.search.text().strip().lower()
        todo = self.chk_todo.isChecked()
        for row in range(self.list.count()):
            it = self.list.item(row)
            cue = self.cues.get(it.data(UID_ROLE))
            hide = cue is None
            if cue is not None:
                if who and cue.character != who:
                    hide = True
                if todo and cue.status == STATUS_APPROVED:
                    hide = True
                if needle and needle not in cue.text.lower() and needle not in cue.character.lower() \
                        and needle != cue.number.lower():
                    hide = True
            it.setHidden(hide)

    def character_filter(self) -> Optional[str]:
        return self.combo_char.currentData()

    def visible_uids(self) -> list:
        return [self.list.item(r).data(UID_ROLE) for r in range(self.list.count()) if not self.list.item(r).isHidden()]

    def selected_uid(self) -> Optional[str]:
        it = self.list.currentItem()
        return it.data(UID_ROLE) if it is not None and it.isSelected() else None

    def select(self, uid: Optional[str], *, scroll: bool = True) -> None:
        for row in range(self.list.count()):
            it = self.list.item(row)
            if it.data(UID_ROLE) == uid:
                self.list.setCurrentItem(it)
                if scroll:
                    self.list.scrollToItem(it, QtWidgets.QAbstractItemView.ScrollHint.EnsureVisible)
                return

    def set_current(self, uid: Optional[str]) -> None:
        """The line under the playhead (outlined, kept in view)."""
        if uid == self.current_uid:
            return
        self.current_uid = uid
        if uid is not None:
            for row in range(self.list.count()):
                it = self.list.item(row)
                if it.data(UID_ROLE) == uid and not it.isHidden():
                    self.list.scrollToItem(it, QtWidgets.QAbstractItemView.ScrollHint.EnsureVisible)
                    break
        self.list.viewport().update()

    # ------------------------------------------------------------------ actions
    def _record_selected(self) -> None:
        uid = self.selected_uid() or self.current_uid
        if uid:
            self.recordRequested.emit(uid)

    def _approve_selected(self) -> None:
        uid = self.selected_uid() or self.current_uid
        if uid:
            cue = self.cues.get(uid)
            new = STATUS_RECORDED if cue and cue.status == STATUS_APPROVED else STATUS_APPROVED
            self.statusRequested.emit(uid, new)

    def _context_menu(self, pos: QtCore.QPoint) -> None:
        it = self.list.itemAt(pos)
        if it is None:
            return
        uid = it.data(UID_ROLE)
        cue = self.cues.get(uid)
        menu = QtWidgets.QMenu(self)
        menu.addAction(icon("loop", palette.TEXT_SECONDARY, 16), tr("Loop and rehearse"), lambda: self.cueActivated.emit(uid))
        menu.addAction(icon("record!", palette.ACCENT_RECORD, 14), tr("Record this line"), lambda: self.recordRequested.emit(uid))
        menu.addSeparator()
        for st in (STATUS_APPROVED, STATUS_RECORDED, STATUS_TODO):
            act = menu.addAction(tr("Mark as {v1}", v1=STATUS_LABEL[st].lower()), lambda s=st: self.statusRequested.emit(uid, s))
            act.setCheckable(True)
            act.setChecked(cue is not None and cue.status == st)
        menu.addSeparator()
        menu.addAction(tr("Edit line…"), lambda: self.editRequested.emit(uid))
        menu.addAction(tr("Delete line"), lambda: self.deleteRequested.emit(uid))
        menu.exec(self.list.viewport().mapToGlobal(pos))


def pixmap_dot(color: str) -> QtGui.QIcon:
    pm = QtGui.QPixmap(12, 12)
    pm.fill(QtCore.Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    p.setPen(QtCore.Qt.PenStyle.NoPen)
    p.setBrush(QtGui.QColor(color))
    p.drawEllipse(QtCore.QRectF(2, 2, 8, 8))
    p.end()
    return QtGui.QIcon(pm)


class CueEditDialog(QtWidgets.QDialog):
    """Edit one line: timecodes, character, text, note, status."""

    def __init__(self, cue: Cue, fps: float, characters: list, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Line #{n}", n=cue.number) if cue.number else tr("Line"))
        self.setMinimumWidth(460)
        self.fps = fps
        form = QtWidgets.QFormLayout(self)
        self.edit_in = QtWidgets.QLineEdit(format_timecode(cue.start, fps))
        self.edit_out = QtWidgets.QLineEdit(format_timecode(cue.end, fps))
        tc = QtWidgets.QHBoxLayout()
        tc.addWidget(self.edit_in)
        tc.addWidget(QtWidgets.QLabel("→"))
        tc.addWidget(self.edit_out)
        self.combo_char = QtWidgets.QComboBox()
        self.combo_char.setEditable(True)
        self.combo_char.addItems(characters)
        self.combo_char.setCurrentText(cue.character)
        self.edit_text = QtWidgets.QPlainTextEdit(cue.text)
        self.edit_text.setFixedHeight(90)
        self.edit_note = QtWidgets.QLineEdit(cue.note)
        self.combo_status = QtWidgets.QComboBox()
        for st in (STATUS_TODO, STATUS_RECORDED, STATUS_APPROVED):
            self.combo_status.addItem(STATUS_LABEL[st], st)
        self.combo_status.setCurrentIndex(self.combo_status.findData(cue.status))
        self.edit_number = QtWidgets.QLineEdit(cue.number)
        form.addRow(tr("Cue #"), self.edit_number)
        form.addRow(tr("TC in / out"), tc)
        form.addRow(tr("Character"), self.combo_char)
        form.addRow(tr("Line"), self.edit_text)
        form.addRow(tr("Note"), self.edit_note)
        form.addRow(tr("Status"), self.combo_status)
        self.lbl_err = QtWidgets.QLabel("")
        self.lbl_err.setStyleSheet(f"color: {palette.SYNC_OFF};")
        form.addRow(self.lbl_err)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._ok)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        tidy_form(form)
        self.result_values: Optional[dict] = None

    def _ok(self) -> None:
        a = parse_timecode(self.edit_in.text(), self.fps)
        b = parse_timecode(self.edit_out.text(), self.fps)
        if a is None or b is None or b <= a:
            self.lbl_err.setText(tr("Timecodes: HH:MM:SS:FF, and TC out after TC in"))
            return
        self.result_values = {
            "start": a, "end": b, "character": self.combo_char.currentText().strip(),
            "text": " ".join(self.edit_text.toPlainText().split()), "note": self.edit_note.text().strip(),
            "status": self.combo_status.currentData(), "number": self.edit_number.text().strip(),
        }
        self.accept()


__all__ = ["CuePanel", "CueEditDialog", "pixmap_dot"]
