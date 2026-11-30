"""Stage 2: cycle recording, plug-in inserts, volume, export scopes, project management, proxies."""
from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app.dsp import loudness
from app.dsp.render import BlockRenderer, render_offline, snapshot_timeline
from app.plugins.host import PluginSlot
from app.timeline.model import Timeline

SR = 48000


# ---------------------------------------------------------------------------- helpers
class DelayPlugin:
    """Stand-in for a VST3 with latency: pure delay by ``latency`` samples."""

    def __init__(self, latency: int, gain: float = 1.0) -> None:
        self.latency = latency
        self.gain = gain
        self._buf = np.zeros(latency, np.float32)
        self.resets = 0

    def process(self, x: np.ndarray) -> np.ndarray:
        joined = np.concatenate([self._buf, x.astype(np.float32)])
        out, self._buf = joined[: len(x)], joined[len(x):]
        return out * np.float32(self.gain)

    def reset(self) -> None:
        self._buf[:] = 0
        self.resets += 1


def _timeline_with(signal: np.ndarray, start: float = 0.0) -> Timeline:
    tl = Timeline(SR)
    tr = tl.add_track("Voice", "#fff")
    clip = tl.add_clip(tr.id, start, start + len(signal) / SR)
    tl.add_take(clip, data=signal, start=0.0, end=len(signal) / SR, active=True)
    return tl


# ---------------------------------------------------------------------------- plug-in latency
def test_plugin_latency_is_compensated():
    rng = np.random.default_rng(1)
    sig = rng.standard_normal(SR).astype(np.float32) * 0.1
    tl = _timeline_with(sig)
    plug = DelayPlugin(777)
    snap = snapshot_timeline(tl, lambda tid: None, plugins_for=lambda track: [plug])
    out = render_offline(snap, 0, SR)
    # delay plugin + compensation = identity
    np.testing.assert_allclose(out[1000:-1000], sig[1000:-1000], atol=1e-6)


def test_block_renderer_with_plugin_matches_offline_across_block_sizes():
    sig = np.sin(2 * np.pi * 330 * np.arange(SR) / SR).astype(np.float32) * 0.3
    tl = _timeline_with(sig, start=0.25)
    snap = snapshot_timeline(tl, lambda tid: None, plugins_for=lambda track: [DelayPlugin(300, 0.5)])
    ref = render_offline(snap, 0, SR)
    snap2 = snapshot_timeline(tl, lambda tid: None, plugins_for=lambda track: [DelayPlugin(300, 0.5)])
    r = BlockRenderer(snap2, 0)
    live = np.concatenate([r.render(n) for n in [512] * 40 + [1000] * 27])[: len(ref)]
    np.testing.assert_allclose(live, ref[: len(live)], atol=1e-6)


def test_replace_snapshot_keeps_unchanged_processors():
    sig = np.ones(SR, np.float32) * 0.1
    tl = _timeline_with(sig)
    plug = DelayPlugin(64)
    snap = snapshot_timeline(tl, lambda tid: None, plugins_for=lambda track: [plug])
    r = BlockRenderer(snap, 0)
    r.render(2048)
    proc_before = next(iter(r._procs.values()))
    tl.tracks[1].volume_db = -6.0  # volume only: the same plug-in instance and params
    r.replace_snapshot(snapshot_timeline(tl, lambda tid: None, plugins_for=lambda track: [plug]))
    assert next(iter(r._procs.values())) is proc_before
    assert plug.resets == 1  # only the initial one, no reset on a volume change


def test_bypass_drops_plugins():
    tl = _timeline_with(np.ones(100, np.float32))
    snap = snapshot_timeline(tl, lambda tid: None, bypass=True, plugins_for=lambda track: [DelayPlugin(5)])
    assert snap.tracks[0].plugins == []


# ---------------------------------------------------------------------------- engine: cycle recording
class _FakeStream:
    latency = (0.0, 0.0)
    device = (0, 0)

    def stop(self):
        pass

    def close(self):
        pass


def _drive(engine, n_callbacks, counter):
    """Simulate the duplex callback; the 'microphone' delivers a running sample counter."""
    out = np.zeros((512, 2), np.float32)
    status = SimpleNamespace(input_overflow=False, output_underflow=False)
    for _ in range(n_callbacks):
        deadline = time.time() + 2.0
        while not engine._blocks and time.time() < deadline:
            time.sleep(0.001)
        mic = (np.arange(counter[0], counter[0] + 512, dtype=np.float64) / 1e7).astype(np.float32)[:, None]
        counter[0] += 512
        engine._callback_duplex(mic, out, 512, None, status)


def test_cycle_recording_splits_into_passes(tmp_path):
    from app.audio.device_engine import AudioEngine

    engine = AudioEngine(SR)
    engine._stream = _FakeStream()
    engine._has_input = True
    engine.open = lambda need_input=True: None  # already "open"
    tl = _timeline_with(np.zeros(SR * 3, np.float32))
    snap = snapshot_timeline(tl, lambda tid: None)
    loop = (1.0, 1.5)
    path = tmp_path / "cycle.wav"
    engine.start_recording(snap, 0.0, path, preroll_sec=0.25, beeps=False, cycle=loop)
    counter = [0]
    positions = []
    for _ in range(int(SR * 2.0 / 512)):  # 0.25 s pre-roll + ~3.5 passes
        _drive(engine, 1, counter)
        positions.append(engine._cb_pos)
    assert engine.cycle_pass() >= 3
    result = engine.stop()
    engine.shutdown()
    assert result.cycle_len == int(0.5 * SR)
    from app.audio.audiofile import open_take

    data = np.asarray(open_take(path), dtype=np.float64)
    # the take is the continuous input from the moment the transport reached loop_in
    idx = np.round(data * 1e7).astype(np.int64)
    first = idx[0]
    assert first == int(0.25 * SR)  # pre-roll samples are not recorded
    assert np.all(np.diff(idx) == 1)  # no gaps, no repeats across loop wraps
    # the output wrapped: played positions never exceed loop_out
    tl_pos = [p for p in positions if p is not None]
    assert max(tl_pos) < int(1.5 * SR)
    assert sum(1 for a, b in zip(tl_pos, tl_pos[1:]) if b < a) >= 3


def test_cycle_commit_creates_one_take_per_pass(tmp_path):
    from app.audio.engine import Recorder

    tl = Timeline(SR)
    tr = tl.add_track("Dialog", "#fff")
    rec = Recorder(tl)
    L = SR // 2
    passes = [np.full(L, 0.1 * (k + 1), np.float32) for k in range(3)]
    for chunk in passes:
        rec.commit(tr.id, 1.0, chunk)
    assert len(tr.clips) == 1
    clip = tr.clips[0]
    assert len(clip.takes) == 3
    assert clip.active_take().data[L // 2] == pytest.approx(0.3)


# ---------------------------------------------------------------------------- loudness / export
def test_limiter_reaches_podcast_target_without_overs():
    rng = np.random.default_rng(3)
    t = np.arange(SR * 8) / SR
    speech = (0.05 * rng.standard_normal(len(t)) * (0.5 + 0.5 * np.sin(2 * np.pi * 2 * t))).astype(np.float32)
    speech[::4000] = 0.3  # sharp peaks (plosives), ~16 dB crest factor like real speech
    y, report = loudness.normalize(speech, SR, -16.0)
    assert report.true_peak <= -1.0 + 0.05
    assert report.integrated_lufs == pytest.approx(-16.0, abs=0.6)
    # without the limiter the ceiling costs loudness
    _y2, plain = loudness.normalize(speech, SR, -16.0, limit_db=0.0)
    assert plain.integrated_lufs < report.integrated_lufs - 1.0


def test_marker_regions():
    from app.ui.export_dialog import marker_regions

    regions = marker_regions([(10.0, "B"), (0.0, "A"), (25.0, "C")], content_end=40.0)
    assert regions == [(0.0, 10.0, "A"), (10.0, 25.0, "B"), (25.0, 40.0, "C")]


def test_fader_mapping_roundtrip():
    from app.ui.arrange_view import fader_db_to_pos, fader_pos_to_db

    assert fader_pos_to_db(fader_db_to_pos(0.0)) == pytest.approx(0.0, abs=1e-6)
    assert fader_pos_to_db(1.0) == pytest.approx(6.0, abs=0.01)
    assert fader_pos_to_db(0.0) == -60.0
    for db in (-30.0, -12.0, -3.0, 3.0):
        assert fader_pos_to_db(fader_db_to_pos(db)) == pytest.approx(db, abs=1e-6)


# ---------------------------------------------------------------------------- project management
def test_plugins_and_session_persist(tmp_path):
    from app.project.database import ProjectDatabase

    tl = _timeline_with(np.ones(SR, np.float32) * 0.1)
    tl.tracks[1].plugins.append(PluginSlot(path="C:/x/Eq.vst3", name="Eq", state=b"\x00\x01blob", enabled=False))
    db = ProjectDatabase(tmp_path / "P.voxproj")
    db.save_timeline(tl, tmp_path / "P_audio")
    db.save_setting("session", {"mode": "adr", "preset": "adr_dialog", "panel": {"magic_mode": True, "denoise": 9.0}})
    db.close()
    db2 = ProjectDatabase(tmp_path / "P.voxproj")
    tl2 = db2.load_timeline()
    slot = tl2.tracks[1].plugins[0]
    assert (slot.name, slot.state, slot.enabled) == ("Eq", b"\x00\x01blob", False)
    assert db2.load_setting("session")["panel"]["magic_mode"] is True
    db2.close()


def test_undo_restores_plugin_list():
    from app.timeline.undo import UndoStack

    tl = _timeline_with(np.ones(10, np.float32))
    undo = UndoStack()
    undo.reset(tl)
    undo.push(tl)
    tl.tracks[1].plugins.append(PluginSlot(path="a.vst3", name="A"))
    assert undo.undo(tl)
    assert tl.tracks[1].plugins == []
    assert undo.redo(tl)
    assert [s.name for s in tl.tracks[1].plugins] == ["A"]


def test_save_as_collects_audio_and_unused_files(tmp_path):
    from app.project.database import ProjectDatabase, unused_audio_files

    tl = _timeline_with(np.ones(SR, np.float32) * 0.2)
    old_dir = tmp_path / "Old" / "Old_audio"
    db = ProjectDatabase(tmp_path / "Old" / "Old.voxproj")
    db.save_timeline(tl, old_dir)
    db.close()
    (old_dir / "orphan.wav").write_bytes(b"RIFF")
    assert [p.name for p in unused_audio_files(tl, old_dir)] == ["orphan.wav"]

    new_dir = tmp_path / "New" / "New_audio"
    db2 = ProjectDatabase(tmp_path / "New" / "New.voxproj")
    db2.save_timeline(tl, new_dir, collect=True)
    db2.close()
    take = tl.tracks[1].clips[0].active_take()
    assert Path(take.source).parent == new_dir.resolve()
    assert len(list(new_dir.glob("*.wav"))) == 1
    # stored relative to the new project
    db3 = ProjectDatabase(tmp_path / "New" / "New.voxproj")
    tl3 = db3.load_timeline()
    assert db3.missing_files == []
    np.testing.assert_allclose(tl3.tracks[1].clips[0].active_take().data[:10], 0.2)
    db3.close()


# ---------------------------------------------------------------------------- video proxy
def test_video_proxy(tmp_path):
    import subprocess

    from app.video.proxy import existing_proxy, make_proxy
    from third_party.ffmpeg.finder import find_ffmpeg

    ffmpeg = find_ffmpeg()
    if ffmpeg is None:
        pytest.skip("ffmpeg not available")
    src = tmp_path / "clip.mp4"
    subprocess.run(
        [str(ffmpeg), "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25:duration=1",
         "-pix_fmt", "yuv420p", str(src)],
        check=True,
    )
    seen = []
    out = make_proxy(src, tmp_path / "proxy", 180, progress=seen.append)
    assert out.exists() and out.stat().st_size > 0
    assert existing_proxy(src, tmp_path / "proxy", 180) == out
    assert make_proxy(src, tmp_path / "proxy", 180) == out  # cached


# ---------------------------------------------------------------------------- real VST3 (optional)
CURVE_EQ = Path(r"C:\Program Files\Steinberg\Cubase 15\VST3\CurveEQ.vst3")


@pytest.mark.skipif(not CURVE_EQ.exists(), reason="no test plug-in installed")
def test_real_vst3_live_and_fresh_instances():
    pytest.importorskip("pedalboard")
    from app.plugins.host import PluginHost

    host = PluginHost(SR)
    slot = PluginSlot(path=str(CURVE_EQ), name="CurveEQ")
    live = host.live(slot)
    assert live is not None and live.latency >= 0
    y = live.process(np.ones(512, np.float32) * 0.1)
    assert y.shape == (512,)
    state = host.capture(slot)
    assert state
    fresh = host.fresh(slot)
    assert fresh is not None and fresh.instance is not live.instance
    # alignment through the renderer: an impulse comes out where it went in
    imp = np.zeros(SR, np.float32)
    imp[20000] = 1.0
    tl = _timeline_with(imp)
    snap = snapshot_timeline(tl, lambda tid: None, plugins_for=lambda track: [host.fresh(slot)])
    out = render_offline(snap, 0, SR)
    assert abs(int(np.argmax(np.abs(out))) - 20000) <= 2
