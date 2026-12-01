"""The dubbing-script workflow in the real main window (offscreen, no audio device needed)."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

import numpy as np
import pytest

QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from app.cues import importers  # noqa: E402
from app.cues.model import CueList  # noqa: E402

SRT = """1
00:00:01,000 --> 00:00:03,200
ANNA: Where were you all night? I called you twenty times.

2
00:00:03,600 --> 00:00:05,000
IVAN: Nowhere. I was working.

3
00:00:05,400 --> 00:00:07,800
ANNA: You are lying to me again, and you know it.
"""


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_script_workflow(qapp, tmp_path: Path):
    from app.settings.storage import SettingsStorage
    from app.ui.main_window import MainWindow

    srt = tmp_path / "film.srt"
    srt.write_text(SRT, encoding="utf-8")
    w = MainWindow(tmp_path / "T.voxproj", SettingsStorage(tmp_path / "s"), mode="adr")
    try:
        sr = w.timeline.sample_rate
        g = w._ensure_picture_track()
        t = np.arange(int(sr * 10)) / sr
        data = np.where((t > 1.0) & (t < 2.2), 0.2 * np.sin(2 * np.pi * 180 * t), 0.0).astype(np.float32)
        clip = w.timeline.add_clip(g.id, start=0.0, end=10.0)
        w.timeline.add_take(clip, data=data, start=0.0, end=10.0, active=True)

        w._set_cues(importers.load_cue_list(srt))
        assert len(w.cues) == 3

        w._seek_to(0.0)
        w.step_cue(1)
        assert w.transport.position == pytest.approx(1.0)
        w.step_frames(1)
        assert w.transport.position == pytest.approx(1.04)
        w.step_seconds(-1.0)
        assert w.transport.position == pytest.approx(0.04)

        w.cue_panel.combo_char.setCurrentIndex(w.cue_panel.combo_char.findData("ANNA"))
        w._seek_to(1.0)
        w.step_cue(1)
        assert w.transport.position == pytest.approx(5.4)  # IVAN's line is skipped

        w._seek_to(2.3)  # the original voice stopped at 2.2: the wipe is (almost) through the line
        state = w.video_panel.overlay.cue
        assert state["character"] == "ANNA" and state["fraction"] > 0.9
        w._seek_to(3.3)
        assert w.video_panel.overlay.cue["fraction"] is None  # IVAN coming up

        w._cues_mark_recorded(1.0, 3.3)
        assert w.cues.cues[0].status == "recorded" and w.cues.cues[0].takes == 1
        w.set_cue_status(w.cues.cues[0].uid, "approved")
        assert w.save_project(show_message=False)
    finally:
        w._dirty = False
        w.close()

    w2 = MainWindow(tmp_path / "T.voxproj", SettingsStorage(tmp_path / "s"), mode="adr")
    try:
        assert isinstance(w2.cues, CueList) and len(w2.cues) == 3
        assert w2.cues.cues[0].status == "approved"
    finally:
        w2._dirty = False
        w2.close()
