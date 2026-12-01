"""Delivery for the mix: BWF time stamps, per-line files with handles, AAF / EDL / CSV."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from app.cues.model import Cue, CueList
from app.dsp.render import snapshot_timeline
from app.export import delivery
from app.export.bwf import read_time_reference, write_bwf
from app.timeline.model import Timeline

SR = 48000


def _timeline():
    tl = Timeline(SR)
    tr = tl.add_track("Dialog", "#fff")
    t = np.arange(SR * 8) / SR
    voice = ((t > 1.0) & (t < 2.5)) | ((t > 4.0) & (t < 5.0))
    data = np.where(voice, 0.3 * np.sin(2 * np.pi * 200 * t), 0.0).astype(np.float32)
    clip = tl.add_clip(tr.id, 0.5, 8.5)  # take starts at 0.5: voice at 1.5–3.0 and 4.5–5.5 on the timeline
    tl.add_take(clip, data=data, start=0.5, end=8.5, active=True)
    return tl, tr


CUES = CueList([
    Cue(1.4, 3.0, "Where were you?", character="ANNA", number="1"),
    Cue(4.4, 5.4, "Нигде.", character="ІВАН", number="2"),
    Cue(6.5, 7.0, "(not recorded)", character="ANNA", number="3"),
], fps=25.0, tc_start=36000.0)


def test_bwf_roundtrip(tmp_path: Path):
    x = (0.5 * np.sin(np.linspace(0, 100, 4800))).astype(np.float32)
    p = write_bwf(tmp_path / "a.wav", x, SR, time_reference=36000 * SR + 123, description="#1 · АННА · line",
                  fps=23.976, project="Film")
    assert read_time_reference(p) == 36000 * SR + 123
    y, sr = sf.read(str(p))
    info = sf.info(str(p))
    assert sr == SR and info.subtype == "PCM_24"
    assert np.max(np.abs(y - x)) < 1e-5
    raw = p.read_bytes()
    assert b"bext" in raw and b"<TIMECODE_RATE>24000/1001</TIMECODE_RATE>" in raw


def test_lines_with_handles(tmp_path: Path):
    tl, tr = _timeline()
    snap = snapshot_timeline(tl, lambda tid: None, for_export=True)
    opts = delivery.DeliveryOptions(folder=tmp_path / "out", project="Film", tc_start=CUES.tc_start, fps=25.0)
    items = delivery.plan_delivery(snap, {tr.id: "Dialog"}, CUES, opts)
    assert [i.cue.number for i in items] == ["1", "2"]  # line 3 has no audio on the track
    a, b = items
    assert a.body_start == pytest.approx(1.5 - delivery.PAD_IN, abs=0.011)
    assert a.body_end == pytest.approx(3.0 + delivery.PAD_OUT, abs=0.011)
    assert a.file_start == pytest.approx(a.body_start - 1.0) and a.file_end == pytest.approx(a.body_end + 1.0)
    assert a.body_end <= b.body_start  # bodies never overlap, handles may

    res = delivery.deliver(snap, items, opts)
    assert not res.aaf_error, res.aaf_error
    for it in items:
        assert read_time_reference(it.path) == int(round((36000.0 + it.file_start) * SR))
        y, _ = sf.read(str(it.path))
        assert len(y) == int(round(it.file_end * SR)) - int(round(it.file_start * SR))
        assert 0.25 < np.max(np.abs(y)) < 0.35  # not normalised
    assert items[1].path.name == "002_ІВАН_Dialog.wav"

    edl = res.edls[0].read_text(encoding="utf-8")
    assert "001  AX" in edl and "10:00:01:09" in edl and "* FROM CLIP NAME: 001_ANNA_Dialog.wav" in edl
    report = res.report.read_text(encoding="utf-8-sig")
    assert "Where were you?" in report and "Нигде." in report

    aaf2 = pytest.importorskip("aaf2")
    with aaf2.open(str(res.aaf)) as f:
        comp = next(f.content.toplevel())
        tc = [s for s in comp.slots if s.segment.media_kind == "Timecode"][0]
        assert tc.segment.start == 36000 * 25
        sound = [s for s in comp.slots if s.segment.media_kind == "Sound"][0]
        kinds = [(type(c).__name__, c.length) for c in sound.segment.components]
        assert [k for k, _ in kinds] == ["Filler", "SourceClip", "Filler", "SourceClip"]
        assert kinds[0][1] == int(round(a.body_start * SR))
        clip = sound.segment.components[1]
        assert clip.start == int(round(a.offset * SR))  # the handle stays hidden inside the file
        assert len(list(f.content.mastermobs())) == 2


def test_clips_and_stems(tmp_path: Path):
    tl, tr = _timeline()
    snap = snapshot_timeline(tl, lambda tid: None, for_export=True)
    for mode, n, start in ((delivery.MODE_CLIPS, 1, 0.5), (delivery.MODE_STEMS, 1, 0.0)):
        opts = delivery.DeliveryOptions(folder=tmp_path / mode, project="Film", mode=mode, aaf=False)
        items = delivery.plan_delivery(snap, {tr.id: "Dialog"}, CUES, opts)
        assert len(items) == n and items[0].body_start == pytest.approx(start)
        res = delivery.deliver(snap, items, opts)
        assert res.aaf is None and res.items[0].path.exists()
    # without a script, "lines" falls back to clips
    opts = delivery.DeliveryOptions(folder=tmp_path / "x", project="Film")
    assert delivery.plan_delivery(snap, {tr.id: "Dialog"}, None, opts)[0].name == "Dialog_001"


def test_dialog_in_window(tmp_path: Path):
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from app.settings.storage import SettingsStorage
    from app.ui.delivery_dialog import DeliveryDialog
    from app.ui.main_window import MainWindow

    w = MainWindow(tmp_path / "T.voxproj", SettingsStorage(tmp_path / "s"), mode="adr")
    try:
        g = w.timeline.add_track("Dialog", "#fff")
        t = np.arange(SR * 4) / SR
        data = np.where((t > 1.0) & (t < 2.0), 0.2 * np.sin(2 * np.pi * 180 * t), 0.0).astype(np.float32)
        clip = w.timeline.add_clip(g.id, start=0.0, end=4.0)
        w.timeline.add_take(clip, data=data, start=0.0, end=4.0, active=True)
        w._set_cues(CueList([Cue(0.9, 2.1, "Hi", character="ANNA", number="1")], fps=25.0, tc_start=3600.0))
        snap = w._delivery_snapshot()
        names = {t.id: t.name for t in w.timeline.tracks.values()}
        dlg = DeliveryDialog(w, project="T", folder=tmp_path / "d", fps=25.0, tc_start=w.cues.tc_start,
                             has_script=True, preview=lambda o: delivery.plan_delivery(snap, names, w.cues, o))
        assert dlg.edit_tc.text() == "01:00:00:00"
        assert dlg.btn_ok.isEnabled() and "1 files" in dlg.lbl_summary.text()
        dlg._accept()
        assert dlg.options.tc_start == pytest.approx(3600.0) and dlg.options.mode == delivery.MODE_LINES
        dlg.close()
    finally:
        w._dirty = False
        w.close()


def test_fractional_rate_timecode_and_character_tracks(tmp_path: Path):
    from app.cues.importers import suggest_offset
    from app.cues.model import format_timecode, parse_timecode

    for fps in (23.976, 25.0, 29.97):
        for tc in ("10:00:00:00", "00:12:34:17"):
            assert format_timecode(parse_timecode(tc, fps), fps) == tc
    assert parse_timecode("10:00:00:00", 23.976) == pytest.approx(36036.036, abs=1e-3)
    first = [Cue(parse_timecode("10:00:05:00", 23.976), parse_timecode("10:00:06:00", 23.976), "x")]
    assert suggest_offset(first, 100.0, 23.976) == pytest.approx(36036.036, abs=1e-3)

    tl, tr = _timeline()
    tr.name = "ANNA"
    snap = snapshot_timeline(tl, lambda tid: None, for_export=True)
    opts = delivery.DeliveryOptions(folder=tmp_path, project="Film")
    items = delivery.plan_delivery(snap, {tr.id: "ANNA"}, CUES, opts)
    # the track is ANNA's: no file for IVAN's line; the stray phrase at 4.5–5.5 goes whole to ANNA's line 3,
    # split from line 1 in the silence between them
    assert [i.name for i in items] == ["001_ANNA", "003_ANNA"]
    assert items[0].body_end == pytest.approx(3.2, abs=0.011)
    assert items[1].body_start == pytest.approx(4.38, abs=0.011) and items[1].body_end == pytest.approx(5.7, abs=0.011)
