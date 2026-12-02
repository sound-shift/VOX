"""File → Deliver to the Mix: time-stamped BWFs per line / clip / track plus AAF, EDL and a line list."""
from __future__ import annotations

from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from app.export import delivery
from app.ui.start_screen import safe_name
from app.i18n import tr

_KEYS = ("mode", "processed", "handle", "aaf", "edl", "report")


class DeliveryMixin:
    def _delivery_snapshot(self):
        snapshot = self._build_snapshot(for_export=True)  # fresh plug-in instances, loaded on this thread
        muted = {t.id for t in self.timeline.tracks.values() if t.muted}
        for tv in snapshot.tracks:
            tv.audible = not tv.is_guide and tv.id not in muted  # solo is a listening aid, not a delivery choice
        return snapshot

    def export_for_mix(self) -> None:
        from app.ui.delivery_dialog import DeliveryDialog

        if self.engine.is_playing:
            self._stop_transport()
        if not any(t.clips for t in self.timeline.tracks.values() if not t.is_guide and not t.muted):
            QtWidgets.QMessageBox.warning(self, tr("Deliver to the mix"), tr("Nothing to deliver: the voice tracks are empty"))
            return
        snapshot = self._delivery_snapshot()
        names = {t.id: t.name for t in self.timeline.tracks.values()}
        project = safe_name(self.project_path.stem) if self.project_path else "VOX"
        base = Path(self.settings.get_option("delivery", "last_dir", "") or
                    (self.project_path.parent if self.project_path else Path.home()))
        last = {k: self.settings.get_option("delivery", k) for k in _KEYS}
        last = {k: v for k, v in last.items() if v is not None}
        cues = self.cues if self.cues else None
        fps = (self.cues.fps if self.cues else 0) or self._video_fps

        def preview(opts):
            return delivery.plan_delivery(snapshot, names, cues, opts)

        dlg = DeliveryDialog(self, project=project, folder=base / tr("{project} - mix delivery", project=project), fps=fps,
                             tc_start=self.cues.tc_start if self.cues else 0.0, has_script=bool(cues),
                             preview=preview, last=last)
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted or dlg.options is None:
            return
        opts = dlg.options
        for k, v in dlg.remember().items():
            self.settings.set_option("delivery", k, v)
        self.settings.set_option("delivery", "last_dir", str(opts.folder.parent))
        items = preview(opts)

        def work(progress, cancelled):
            return delivery.deliver(snapshot, items, opts, progress=progress, cancelled=cancelled)

        def done(result: delivery.DeliveryResult) -> None:
            parts = [tr("{n} BWF files in “Audio Files”", n=len(result.items))]
            if result.aaf:
                parts.append(tr("session: {name}", name=result.aaf.name))
            if result.edls:
                parts.append(f"{len(result.edls)} EDL")
            if result.report:
                parts.append(result.report.name)
            text = f"{result.folder}\n\n" + "\n".join(parts)
            if result.aaf_error:
                text += "\n\n" + tr("AAF could not be written: {error}", error=result.aaf_error)
            if result.clipped:
                text += "\n\n" + tr("{n} file(s) reach 0 dBFS and are clipped (e.g. {name}) — lower the fader or "
                                     "deliver dry.", n=len(result.clipped), name=result.clipped[0].name)
            box = QtWidgets.QMessageBox(self)
            box.setWindowTitle(tr("Delivered"))
            box.setText(text)
            open_btn = box.addButton(tr("Open folder"), QtWidgets.QMessageBox.ButtonRole.ActionRole)
            box.addButton(QtWidgets.QMessageBox.StandardButton.Ok)
            box.exec()
            if box.clickedButton() is open_btn:
                QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(result.folder)))
            self._set_status(tr("Delivered {v1} files to {folder}", v1=len(result.items), folder=result.folder))

        self._run_task(tr("Delivering {v1} file(s)…", v1=len(items)), work, done, determinate=True)


__all__ = ["DeliveryMixin"]
