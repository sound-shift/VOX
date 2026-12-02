"""Dubbing-script workflow of the main window: cue list, line-by-line recording, text over the picture,
frame-accurate stepping. Kept apart from main_window.py, which mixes it in."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6 import QtWidgets

from app.cues import importers, karaoke
from app.cues.model import STATUS_RECORDED, STATUS_TODO, Cue, CueList, character_color
from app.ui.cue_panel import CueEditDialog
from app.ui.video_panel import STREAMER_SEC
from app.i18n import tr

CUE_HANDLE_SEC = 0.5  # the loop around a line starts / ends this much before / after it
UPCOMING_SEC = 2.5  # the next line appears (dimmed, with a countdown) this long before it starts


class ScriptMixin:
    # state lives on the window: self.cues, self._cue_curves, self._cue_overlay, self._cue_shown_uid

    def _init_script(self) -> None:
        self.cues = CueList()
        self._cue_curves: dict = {}
        self._cue_overlay = True
        self._cue_shown_uid: Optional[str] = None

    def _wire_script(self) -> None:
        cp = self.cue_panel
        cp.importRequested.connect(self.import_script)
        cp.cueSelected.connect(self.select_cue)
        cp.cueActivated.connect(self.rehearse_cue)
        cp.recordRequested.connect(self.record_cue)
        cp.statusRequested.connect(self.set_cue_status)
        cp.editRequested.connect(self.edit_cue)
        cp.deleteRequested.connect(self.delete_cue)
        cp.addRequested.connect(self.add_cue)
        cp.reportRequested.connect(self.export_cue_report)
        cp.clearRequested.connect(self.clear_script)
        cp.stepRequested.connect(self.step_cue)
        cp.overlayToggled.connect(self._set_cue_overlay)
        cp.combo_char.currentIndexChanged.connect(
            lambda _i: self.arrange_view.set_cue_filter(self.cue_panel.character_filter())
        )
        self.arrange_view.cueClicked.connect(self.select_cue)
        self.arrange_view.cueActivated.connect(self.rehearse_cue)

    # ------------------------------------------------------------------ persistence
    def _load_cues(self, db) -> None:
        try:
            data = db.load_setting("cues") if db else None
        except Exception:
            data = None
        self._set_cues(CueList.from_json(data) if data else CueList(), dirty=False)

    def _save_cues(self) -> None:
        if self.database:
            self.database.save_setting("cues", self.cues.to_json() if self.cues else None)

    def _set_cues(self, cues: CueList, *, dirty: bool = True) -> None:
        self.cues = cues
        self._cue_curves.clear()
        self._cue_shown_uid = None
        self.cue_panel.set_cues(cues if cues else None)
        self.arrange_view.set_cues(cues if cues else None)
        self.arrange_view.set_cue_filter(self.cue_panel.character_filter())
        self._update_cue_display(self.transport.position)
        if dirty:
            self._mark_dirty()

    def _cues_changed(self) -> None:
        self.cues.sort()
        self.cue_panel.refresh()
        self.arrange_view.set_cues(self.cues if self.cues else None)
        self._cue_shown_uid = None
        self._update_cue_display(self.transport.position)
        self._mark_dirty()

    # ------------------------------------------------------------------ import / export
    def import_script(self) -> None:
        from app.ui.script_import_dialog import ScriptImportDialog

        start_dir = str(self.project_path.parent) if self.project_path else str(Path.home())
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, tr("Import dubbing script"), start_dir, importers.SCRIPT_FILTER)
        if not path:
            return
        path = Path(path)
        try:
            table = importers.read_script(path)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, tr("Import script"), tr("Could not read {name}:\n{exc}", name=path.name, exc=exc))
            return
        if not table.rows:
            QtWidgets.QMessageBox.information(self, tr("Import script"), tr("{name} has no lines", name=path.name))
            return
        duration = self._picture_duration()
        dlg = ScriptImportDialog(path, table, self._video_fps, duration, has_existing=bool(self.cues), parent=self)
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        if dlg.replace or not self.cues:
            new = CueList(dlg.result_cues, fps=dlg.fps(), source=str(path), tc_start=dlg.offset())
        else:
            new = CueList(list(self.cues.cues) + dlg.result_cues, fps=self.cues.fps, source=self.cues.source,
                          tc_start=self.cues.tc_start)
        self._set_cues(new)
        self.inspector.setCurrentWidget(self.cue_panel)
        chars = len(new.characters())
        self._set_status(tr("Script: {v1} lines, {chars} characters — double-click a line to rehearse it", v1=len(new), chars=chars))

    def _picture_duration(self) -> Optional[float]:
        for track in self.timeline.tracks.values():
            if track.is_guide and track.clips:
                return max(c.end for c in track.clips)
        return None

    def export_cue_report(self) -> None:
        if not self.cues:
            return
        default = (self.project_path.parent / f"{self.project_path.stem}_lines.csv") if self.project_path else Path("lines.csv")
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, tr("Export status report"), str(default), "CSV (*.csv)")
        if not path:
            return
        importers.export_report(self.cues, Path(path))
        self._set_status(tr("Report saved: {name}", name=Path(path).name))

    def clear_script(self) -> None:
        if not self.cues:
            return
        if QtWidgets.QMessageBox.question(
            self, tr("Remove script"), tr("Remove the script and every line status from this project?\n(Recorded audio stays.)")
        ) != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        self._set_cues(CueList())

    # ------------------------------------------------------------------ navigation
    def select_cue(self, uid: str) -> None:
        cue = self.cues.get(uid)
        if cue is None:
            return
        self.cue_panel.select(uid)
        self.arrange_view.select_cue(uid)
        if self.engine.is_recording:
            return
        self._seek_to(cue.start)
        self.arrange_view.reveal(cue.start, cue.end)
        if self._loop_enabled:
            self._loop_cue(cue)

    def _loop_cue(self, cue: Cue) -> None:
        self._loop_in = max(0.0, cue.start - CUE_HANDLE_SEC)
        self._loop_out = cue.end + CUE_HANDLE_SEC
        self._update_loop_ui()
        if self.engine.is_playing and not self.engine.is_recording:
            self.engine.set_loop(self._loop_tuple())

    def rehearse_cue(self, uid: str) -> None:
        """Loop the line and play it (the actor rehearses with the original)."""
        cue = self.cues.get(uid)
        if cue is None or self.engine.is_recording:
            return
        self.cue_panel.select(uid)
        self.arrange_view.select_cue(uid)
        self._loop_cue(cue)
        if not self._loop_enabled:
            self.transport_bar.btn_loop.setChecked(True)
            self.toggle_loop()
        if self.engine.is_playing:
            self._stop_transport()
        self._seek_to(self._loop_in)
        self.arrange_view.reveal(self._loop_in, self._loop_out)
        self.toggle_playback()
        self._set_status(tr("Rehearsing line {number} — * records it in cycle, P once", number=cue.number))

    def record_cue(self, uid: str) -> None:
        cue = self.cues.get(uid)
        if cue is None:
            return
        if self.engine.is_recording:
            self._stop_transport()
            return
        self.cue_panel.select(uid)
        self.arrange_view.select_cue(uid)
        if self.engine.is_playing:
            self._stop_transport()
        self._loop_cue(cue)
        self.arrange_view.reveal(self._loop_in, self._loop_out)
        self.punch_record()

    def step_cue(self, direction: int) -> None:
        if not self.cues or self.engine.is_recording:
            return
        allowed = set(self.cue_panel.visible_uids())
        pos = self.transport.position
        sel = self.cue_panel.selected_uid()
        cur = self.cues.get(sel) if sel else None
        ref = cur.start if cur is not None and abs(cur.start - pos) < 0.05 else pos
        seq = [c for c in self.cues if c.uid in allowed]
        if direction > 0:
            target = next((c for c in seq if c.start > ref + 1e-3), None)
        else:
            earlier = [c for c in seq if c.start < ref - 1e-3]
            target = earlier[-1] if earlier else None
        if target is not None:
            self.select_cue(target.uid)

    def step_frames(self, frames: int) -> None:
        """Frame-accurate stepping through the picture (stops playback first)."""
        if self.engine.is_recording:
            return
        if self.engine.is_playing:
            self._stop_transport()
        fps = self._video_fps if self._video_fps and self._video_fps > 0 else 25.0
        frame = int(round(self.transport.position * fps)) + frames
        self._seek_to(max(0, frame) / fps)

    def step_seconds(self, seconds: float) -> None:
        if self.engine.is_recording:
            return
        fps = self._video_fps if self._video_fps and self._video_fps > 0 else 25.0
        frame = int(round((self.transport.position + seconds) * fps))
        self._seek_to(max(0, frame) / fps)

    # ------------------------------------------------------------------ editing
    def set_cue_status(self, uid: str, status: str) -> None:
        cue = self.cues.get(uid)
        if cue is None:
            return
        cue.status = status
        self._cues_changed()

    def edit_cue(self, uid: str) -> None:
        cue = self.cues.get(uid)
        if cue is None:
            return
        dlg = CueEditDialog(cue, self.cues.fps, self.cues.characters(), self)
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted and dlg.result_values:
            for k, v in dlg.result_values.items():
                setattr(cue, k, v)
            self._cue_curves.pop(uid, None)
            self._cues_changed()
            self.cue_panel.set_cues(self.cues)  # characters may have changed

    def delete_cue(self, uid: str) -> None:
        cue = self.cues.get(uid)
        if cue is None:
            return
        if QtWidgets.QMessageBox.question(self, tr("Delete line"), tr("Delete line {number}?\n“{v3}”", number=cue.number, v3=cue.text[:80])) \
                != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        self.cues.remove(uid)
        self.cue_panel.set_cues(self.cues if self.cues else None)
        self._cues_changed()

    def add_cue(self) -> None:
        if self._loop_in is not None and self._loop_out is not None and self._loop_out > self._loop_in:
            start, end = self._loop_in, self._loop_out
        else:
            start = self.transport.position
            end = start + 2.0
        cue = Cue(start=start, end=end, text="", number=str(len(self.cues) + 1))
        dlg = CueEditDialog(cue, self.cues.fps or self._video_fps, self.cues.characters(), self)
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted or not dlg.result_values:
            return
        for k, v in dlg.result_values.items():
            setattr(cue, k, v)
        if not self.cues:
            self.cues = CueList([], fps=self._video_fps)
        self.cues.add(cue)
        self._set_cues(self.cues)
        self.select_cue(cue.uid)

    def _cues_mark_recorded(self, start: float, end: float, takes: int = 1) -> None:
        """A take was recorded over [start, end): the lines it covers count as recorded."""
        if not self.cues:
            return
        touched = 0
        for cue in self.cues.overlapping(start, end):
            covered = min(end, cue.end) - max(start, cue.start)
            if covered >= 0.5 * cue.duration:
                cue.takes += takes
                if cue.status == STATUS_TODO:
                    cue.status = STATUS_RECORDED
                touched += 1
        if touched:
            self._cues_changed()

    # ------------------------------------------------------------------ display
    def _set_cue_overlay(self, on: bool) -> None:
        self._cue_overlay = on
        self._cue_shown_uid = None
        self._update_cue_display(self.transport.position)

    def _cue_curve(self, cue: Cue):
        if cue.uid not in self._cue_curves:
            curve = None
            try:
                guide = self._guide_audio(cue.start, cue.end)
                if len(guide):
                    curve = karaoke.speech_curve(guide, self.timeline.sample_rate, cue.start, cue.end)
            except Exception:
                curve = None
            self._cue_curves[cue.uid] = curve
        return self._cue_curves[cue.uid]

    def _update_cue_display(self, t: float) -> None:
        if not self.cues:
            self.video_panel.set_cue(None)
            return
        cur = self.cues.at(t)
        self.cue_panel.set_current(cur.uid if cur else None)
        playing = self.engine.is_playing
        # streamers before every line while playing / recording
        if playing and self._streamers and self.video_panel.has_video():
            up = self.cues.upcoming(t, STREAMER_SEC)
            if up is not None:
                self.video_panel.set_streamer(up.start)
            elif not self.engine.is_recording:
                self.video_panel.set_streamer(None)
        if not self._cue_overlay:
            self.video_panel.set_cue(None)
            return
        if cur is not None:
            frac = karaoke.progress(cur.start, cur.end, t, self._cue_curve(cur))
            self.video_panel.set_cue({
                "text": cur.text, "character": cur.character, "color": character_color(cur.character),
                "fraction": max(0.001, frac), "countdown": None,
            })
            return
        up = self.cues.upcoming(t, UPCOMING_SEC)
        if up is not None:
            self.video_panel.set_cue({
                "text": up.text, "character": up.character, "color": character_color(up.character),
                "fraction": None, "countdown": round(max(0.0, up.start - t), 1),
            })
        else:
            self.video_panel.set_cue(None)


__all__ = ["ScriptMixin", "CUE_HANDLE_SEC"]
