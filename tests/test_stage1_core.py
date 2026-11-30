"""Stage 1: loudness, streaming chain, take files, recording commit, mixer."""
from __future__ import annotations

import numpy as np
import pytest

from app.audio.audiofile import StreamingTakeWriter, open_take, write_take
from app.audio.engine import Recorder, countdown_beeps
from app.dsp import loudness
from app.dsp.realtime import ChainParams, StreamingChain
from app.dsp.render import BlockRenderer, render_offline, snapshot_timeline
from app.project.database import ProjectDatabase, audio_dir_for
from app.timeline.model import TRACK_GUIDE, Timeline
from app.timeline.undo import UndoStack

SR = 48000


def _tone(seconds: float, freq: float = 220.0, amp: float = 0.1, seed: int = 0) -> np.ndarray:
    t = np.arange(int(SR * seconds)) / SR
    rng = np.random.default_rng(seed)
    return (amp * np.sin(2 * np.pi * freq * t) + 0.002 * rng.standard_normal(len(t))).astype(np.float32)


# ---------------------------------------------------------------- loudness
def test_loudness_matches_pyloudnorm():
    pyln = pytest.importorskip("pyloudnorm")
    x = _tone(8.0)
    x[SR * 2 : SR * 3] = 0.0
    ref = pyln.Meter(SR).integrated_loudness(x.astype(np.float64))
    assert abs(loudness.integrated_loudness(x, SR) - ref) < 0.1


def test_true_peak_catches_intersample_overs():
    n = SR // 5
    t = np.arange(n) / SR
    env = np.minimum(1.0, np.hanning(n) * 3)
    y = (0.9 * np.sin(2 * np.pi * 12000 * t + 0.7) * env).astype(np.float32)
    sample_peak_db = 20 * np.log10(np.abs(y).max())
    tp = loudness.true_peak(y)
    assert tp > sample_peak_db + 1.5  # sample peak misses the real crest
    assert abs(tp - 20 * np.log10(0.9)) < 0.15


def test_normalize_hits_target_and_ceiling():
    y, report = loudness.normalize(_tone(5.0, amp=0.02), SR, -23.0)
    assert abs(report.integrated_lufs + 23.0) < 0.3
    assert report.true_peak <= -1.0 + 0.05


# ---------------------------------------------------------------- streaming chain
FULL = dict(isolation=0.4, dereverb=0.5, denoise_db=12, deess_db=4, gate=True,
            sat_drive_db=2, sat_mix=0.15, exciter_amount=0.08)


@pytest.mark.parametrize("params", [{}, FULL], ids=["default", "full"])
def test_chain_is_block_size_invariant(params):
    x = _tone(2.0)
    outs = []
    for block in (512, 999, 4096):
        chain = StreamingChain(ChainParams(**params))
        outs.append(np.concatenate([chain.process(x[i : i + block]) for i in range(0, len(x), block)]))
    assert np.array_equal(outs[0], outs[1])
    assert np.array_equal(outs[0], outs[2])


def test_chain_offline_matches_streaming_after_latency():
    x = _tone(2.0)
    p = ChainParams(**FULL)
    chain = StreamingChain(p)
    streamed = np.concatenate([chain.process(x[i : i + 512]) for i in range(0, len(x), 512)])
    offline = StreamingChain(p).process_offline(x)
    lat = chain.latency
    assert np.array_equal(offline[: len(x) - lat], streamed[lat:])


def test_noise_profile_reduces_noise():
    from app.dsp.noise_profile import NoiseProfile

    rng = np.random.default_rng(3)
    noise = (0.01 * rng.standard_normal(SR * 2)).astype(np.float32)
    profile = NoiseProfile.capture(noise[: SR // 2], SR)
    chain = StreamingChain(ChainParams(noise_profile=np.asarray(profile.magnitude), denoise_db=18,
                                       comp_ratio=1.0, sat_drive_db=0, exciter_amount=0))
    out = chain.process_offline(noise)
    reduction_db = 20 * np.log10(np.sqrt(np.mean(out[SR:] ** 2)) / np.sqrt(np.mean(noise[SR:] ** 2)))
    assert reduction_db < -12.0


def test_adaptive_denoise_without_profile():
    rng = np.random.default_rng(4)
    noise = (0.01 * rng.standard_normal(SR * 5)).astype(np.float32)
    chain = StreamingChain(ChainParams(denoise_db=18, comp_ratio=1.0, sat_drive_db=0, exciter_amount=0))
    out = chain.process_offline(noise)
    reduction_db = 20 * np.log10(np.sqrt(np.mean(out[3 * SR :] ** 2)) / 0.01)
    assert reduction_db < -10.0


def test_denoise_keeps_speech_level():
    t = np.arange(SR * 4) / SR
    env = (0.5 + 0.5 * np.sin(2 * np.pi * 4 * t)) ** 2
    voice = (sum((0.08 / k) * np.sin(2 * np.pi * 140 * k * t) for k in range(1, 25)) * env).astype(np.float32)
    noise = (0.01 * np.random.default_rng(5).standard_normal(len(t))).astype(np.float32)
    from app.dsp.noise_profile import NoiseProfile

    prof = np.asarray(NoiseProfile.capture(noise[: SR // 2], SR).magnitude)
    base = dict(comp_ratio=1.0, sat_drive_db=0, exciter_amount=0, deess_db=0)
    clean = StreamingChain(ChainParams(denoise_db=0, adaptive_denoise=False, **base)).process_offline(voice)
    den = StreamingChain(ChainParams(noise_profile=prof, denoise_db=18, **base)).process_offline(voice + noise)
    level = 20 * np.log10(np.sqrt(np.mean(den[SR:] ** 2)) / np.sqrt(np.mean(clean[SR:] ** 2)))
    assert abs(level) < 0.5


# ---------------------------------------------------------------- take files
def test_take_file_roundtrip_is_memory_mapped(tmp_path):
    x = _tone(1.0)
    path = write_take(tmp_path / "t.wav", x, SR)
    data = open_take(path)
    assert isinstance(data, np.memmap)
    assert np.array_equal(np.asarray(data), x)
    with pytest.raises(ValueError):
        data[0] = 1.0  # read-only: takes are immutable


def test_streaming_writer(tmp_path):
    w = StreamingTakeWriter(tmp_path / "rec.wav", SR)
    x = _tone(0.5)
    for i in range(0, len(x), 512):
        w.write(x[i : i + 512])
    w.close()
    assert np.array_equal(np.asarray(open_take(tmp_path / "rec.wav")), x)


def test_project_stores_files_not_samples(tmp_path):
    project = tmp_path / "Book.voxproj"
    db = ProjectDatabase(project)
    db.initialize()
    tl = Timeline()
    tr = tl.add_track("Voice", "#fff")
    clip = tl.add_clip(tr.id, 0.0, 1.0)
    tl.add_take(clip, _tone(1.0), 0.0, 1.0)
    db.save_timeline(tl, audio_dir_for(project))
    assert project.stat().st_size < 64 * 1024  # no JSON samples inside
    assert len(list(audio_dir_for(project).glob("*.wav"))) == 1
    loaded = db.load_timeline()
    take = next(iter(loaded.tracks.values())).clips[0].active_take()
    assert isinstance(take.data, np.memmap) and len(take.data) == SR
    db.close()


def test_legacy_json_project_loads(tmp_path):
    import json
    import sqlite3

    project = tmp_path / "old.voxproj"
    con = sqlite3.connect(project)
    con.execute("CREATE TABLE tracks (id INTEGER PRIMARY KEY, name TEXT NOT NULL, color TEXT NOT NULL)")
    con.execute("CREATE TABLE clips (id INTEGER PRIMARY KEY, track_id INTEGER NOT NULL, start REAL NOT NULL, end REAL NOT NULL)")
    con.execute("CREATE TABLE takes (id INTEGER PRIMARY KEY, clip_id INTEGER NOT NULL, idx INTEGER NOT NULL, start REAL NOT NULL,"
                " end REAL NOT NULL, active INTEGER NOT NULL, data_json TEXT NOT NULL)")
    con.execute("INSERT INTO tracks VALUES (1, 'Picture Lock', '#fff')")
    con.execute("INSERT INTO clips VALUES (1, 1, 0.0, 0.001)")
    con.execute("INSERT INTO takes VALUES (1, 1, 1, 0.0, 0.001, 1, ?)", (json.dumps([0.1] * 48),))
    con.commit()
    con.close()
    db = ProjectDatabase(project)
    tl = db.load_timeline()
    track = tl.tracks[1]
    assert track.is_guide  # old Picture Lock tracks become guide tracks
    assert len(track.clips[0].active_take().data) == 48
    db.close()


# ---------------------------------------------------------------- recording commit
def test_commit_new_clip_and_punch_creates_take():
    tl = Timeline()
    tr = tl.add_track("Dialog", "#fff")
    rec = Recorder(tl)
    base = _tone(2.0, freq=220)
    rec.commit(tr.id, 1.0, base)
    assert len(tr.clips) == 1 and tr.clips[0].start == 1.0
    patch = _tone(0.5, freq=440, amp=0.2)
    result = rec.commit(tr.id, 1.5, patch)
    clip = tr.clips[0]
    assert result.clip is clip and len(clip.takes) == 2
    new = clip.active_take().data
    assert len(new) == len(base)
    # untouched outside the punch (beyond crossfades)
    xf = int(0.010 * SR)
    assert np.array_equal(new[: int(0.5 * SR)], base[: int(0.5 * SR)])
    assert np.array_equal(new[int(1.0 * SR) + 1 :], base[int(1.0 * SR) + 1 :])
    assert np.array_equal(new[int(0.5 * SR) + xf : int(1.0 * SR) - xf], patch[xf : len(patch) - xf])


def test_punch_past_clip_end_extends_clip():
    tl = Timeline()
    tr = tl.add_track("Dialog", "#fff")
    rec = Recorder(tl)
    rec.commit(tr.id, 0.0, _tone(1.0))
    rec.commit(tr.id, 0.8, _tone(1.0))
    assert abs(tr.clips[0].end - 1.8) < 1e-6
    assert len(tr.clips[0].active_take().data) == int(1.8 * SR)


def test_countdown_beeps_before_record_point():
    beeps = countdown_beeps(10.0, 3.0)
    assert [t for t, _ in beeps] == [7.0, 8.0, 9.0]
    assert beeps[-1][1] > beeps[0][1]
    assert countdown_beeps(10.0, 0.5) == []


def test_undo_shares_audio_arrays():
    tl = Timeline()
    tr = tl.add_track("V", "#fff")
    Recorder(tl).commit(tr.id, 0.0, _tone(1.0))
    stack = UndoStack()
    stack.reset(tl)
    arr = tr.clips[0].active_take().data
    stack.push(tl)
    tl.blade(tr.clips[0].id, 0.5)
    assert stack.undo(tl)
    assert tl.tracks[tr.id].clips[0].active_take().data is arr  # no copy


def test_undo_two_steps():
    tl = Timeline()
    tr = tl.add_track("V", "#fff")
    stack = UndoStack()
    stack.reset(tl)
    stack.push(tl)
    tl.add_marker(1.0, "A")
    stack.push(tl)
    tl.add_marker(2.0, "B")
    assert stack.undo(tl) and len(tl.markers) == 1
    assert stack.undo(tl) and len(tl.markers) == 0
    assert stack.redo(tl) and len(tl.markers) == 1


# ---------------------------------------------------------------- mixer
def _two_track_timeline():
    tl = Timeline()
    a = tl.add_track("Voice", "#fff")
    g = tl.add_track("Picture Lock", "#fff", kind=TRACK_GUIDE)
    rec = Recorder(tl)
    rec.commit(a.id, 0.5, _tone(1.0, amp=0.1))
    rec.commit(g.id, 0.0, _tone(2.0, freq=330, amp=0.05))
    return tl, a, g


def test_mixer_sums_tracks_and_respects_mute_solo():
    tl, a, g = _two_track_timeline()
    snap = snapshot_timeline(tl, lambda tid: None)
    mix = render_offline(snap, 0, 2 * SR)
    expected = np.zeros(2 * SR, np.float32)
    expected[int(0.5 * SR) : int(1.5 * SR)] += a.clips[0].active_take().data
    expected += g.clips[0].active_take().data
    assert np.allclose(mix, expected, atol=1e-6)
    a.solo = True
    mix = render_offline(snapshot_timeline(tl, lambda tid: None), 0, 2 * SR)
    assert np.allclose(mix[:100], 0.0)  # guide silenced by solo


def test_processed_track_stays_aligned_with_dry_track():
    """Chain latency is compensated: an impulse comes out at the same timeline sample."""
    tl = Timeline()
    tr = tl.add_track("Voice", "#fff")
    x = np.zeros(SR, np.float32)
    x[SR // 2] = 0.5
    Recorder(tl).commit(tr.id, 0.0, x)
    tr.monitor_processed = True
    params = ChainParams(denoise_db=0, adaptive_denoise=False, comp_ratio=1.0, deess_db=0,
                         sat_drive_db=0, exciter_amount=0)
    snap = snapshot_timeline(tl, lambda tid: params)
    out = render_offline(snap, 0, SR)
    assert abs(int(np.argmax(np.abs(out))) - SR // 2) <= 3  # HPF phase shift only


def test_block_renderer_seek_matches_offline():
    tl, a, g = _two_track_timeline()
    a.monitor_processed = True
    params = ChainParams(adaptive_denoise=False)  # adaptive stats depend on run-up length
    snap = snapshot_timeline(tl, lambda tid: params if tid == a.id else None)
    start = int(0.7 * SR)
    r = BlockRenderer(snap, start, prime_sec=2.0)
    live = np.concatenate([r.render(2048) for _ in range(10)])
    offline = render_offline(snap, start, start + len(live))
    assert np.allclose(live, offline, atol=1e-6)


def test_export_excludes_guide_and_processes_voice():
    tl, a, g = _two_track_timeline()
    snap = snapshot_timeline(tl, lambda tid: ChainParams(), for_export=True)
    by_id = {t.id: t for t in snap.tracks}
    assert by_id[a.id].processed and not by_id[g.id].processed
