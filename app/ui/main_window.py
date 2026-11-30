"""Main application window — Logic-inspired shell on top of the live audio engine."""
from __future__ import annotations

import traceback
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

from app.audio.audiofile import new_take_path, open_take
from app.audio.device_engine import AudioEngine, DeviceChoice, EngineError
from app.audio.engine import Recorder, Transport
from app.audio.media_io import AUDIO_IMPORT_FILTER, read_audio_mono
from app.dsp import loudness
from app.dsp.noise_profile import NoiseProfile
from app.dsp.pipeline import (
    ProcessingOptions,
    build_chain_params,
    cached_take_spectrum,
    combined_loudness,
    gain_for_loudness,
)
from app.dsp.presets import get_preset
from app.dsp.realtime import ChainParams
from app.dsp.render import MixSnapshot, render_offline, snapshot_timeline, ClipView
from app.dsp.workflows import get_workflow
from app.export.audio import AudioExporter, ExportError
from app.project.database import AutosaveManager, ProjectDatabase, audio_dir_for
from app.settings.storage import SettingsStorage
from app.timeline.model import TRACK_GUIDE, Clip, Take, Timeline
from app.timeline.undo import UndoStack
from app.ui.arrange_view import ArrangeView
from app.ui.options_dialog import OptionsDialog
from app.ui.palette import TRACK_COLORS
from app.ui.process_panel import ProcessPanel
from app.ui.transport_bar import TransportBar
from app.ui.video_panel import VideoPanel
from app.ui.workflow_tips import WorkflowTipsBar
from app.video.session import VideoSession

VIDEO_IMPORT_FILTER = "Video (*.mp4 *.mov *.mkv *.avi *.webm *.m4v);;All files (*.*)"
REFERENCE_FILTER = "Audio (*.wav *.flac *.mp3 *.ogg *.m4a);;All files (*.*)"
POLL_MS = 33


class _Task(QtCore.QThread):
    """Run a function off the UI thread. fn(progress_cb, is_cancelled) -> result."""

    progressed = QtCore.Signal(float)
    succeeded = QtCore.Signal(object)
    failed = QtCore.Signal(str)

    def __init__(self, fn: Callable, parent=None) -> None:
        super().__init__(parent)
        self._fn = fn
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:  # noqa: D401
        try:
            result = self._fn(self.progressed.emit, lambda: self._cancel)
        except InterruptedError:
            self.failed.emit("cancelled")
        except Exception as exc:  # report, never crash the UI
            self.failed.emit(f"{exc}\n\n{traceback.format_exc(limit=4)}")
        else:
            self.succeeded.emit(result)


def take_loudness(take: Take, sr: int) -> Optional[float]:
    """Cached integrated loudness of a take (estimated on long takes)."""
    if take.lufs is None and take.has_audio():
        value = loudness.estimate_loudness(take.data, sr)
        take.lufs = float(value) if np.isfinite(value) else float("-inf")
    if take.lufs is None or not np.isfinite(take.lufs):
        return None
    return take.lufs


class MainWindow(QtWidgets.QMainWindow):
    def __init__(
        self,
        project_path: Optional[Path],
        settings: SettingsStorage,
        mode: str = "podcast",
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.mode = mode
        self.resize(1280, 820)
        self.timeline = Timeline()
        self.settings = settings
        self.database: Optional[ProjectDatabase] = None
        self.autosaves: Optional[AutosaveManager] = None
        self.project_path = project_path
        self._current_preset = "male_low"
        self._shortcuts: list[QtGui.QShortcut] = []
        self._workflow = get_workflow(mode)
        self._noise_profile: Optional[NoiseProfile] = None
        self.video_session = VideoSession()
        self._undo = UndoStack()
        self._loop_enabled = False
        self._loop_in: Optional[float] = None
        self._loop_out: Optional[float] = None
        self._dirty = False
        self._record_track_id: Optional[int] = None
        self._stop_pressed_once = False
        self._tasks: list[_Task] = []

        if project_path:
            self.project_path = Path(project_path)
            self.project_path.parent.mkdir(parents=True, exist_ok=True)
            self.database = ProjectDatabase(self.project_path)
            self.database.initialize()
            self.autosaves = AutosaveManager(self.project_path, slots=settings.get_option("autosave", "slots", 5))

        self.recorder = Recorder(self.timeline)
        self.transport = Transport(self.timeline)
        self.engine = AudioEngine(self.timeline.sample_rate)
        self.engine.choice = self._device_choice()
        self.exporter = AudioExporter()

        self._build_ui()
        self._create_menus()
        self._wire_transport()
        self._setup_hotkeys()
        self._setup_autosave()

        self._params_timer = QtCore.QTimer(self)
        self._params_timer.setSingleShot(True)
        self._params_timer.setInterval(120)
        self._params_timer.timeout.connect(self._push_snapshot)
        self.process_panel.processingChanged.connect(self._params_timer.start)

        self._poll_timer = QtCore.QTimer(self)
        self._poll_timer.setInterval(POLL_MS)
        self._poll_timer.timeout.connect(self._poll_engine)
        self._poll_timer.start()

        self._load_project_if_exists()
        self._offer_autosave_recovery()
        self._restore_noise_profile()
        self._sync_transport_time()
        self._undo.reset(self.timeline)
        self._update_title()

    # ================================================================== setup
    def apply_workflow(self, mode: str) -> None:
        self.mode = mode
        self._workflow = get_workflow(mode)
        self.apply_preset(self._workflow.preset_key)
        self.process_panel.apply_workflow(self._workflow)
        self.tips_bar.set_mode(mode)
        self.video_panel.set_adr_mode(mode == "adr")
        self._update_title()
        self._set_status(f"Workflow: {self._mode_label()}")

    def _mode_label(self) -> str:
        return {"podcast": "Podcast", "audiobook": "Audiobook", "adr": "ADR"}.get(self.mode, self.mode)

    def _update_title(self) -> None:
        name = self.project_path.stem if self.project_path else "Untitled"
        star = " •" if self._dirty else ""
        self.setWindowTitle(f"{name}{star} — VOX ({self._mode_label()})")

    def _mark_dirty(self) -> None:
        if not self._dirty:
            self._dirty = True
            self._update_title()

    def _device_choice(self) -> DeviceChoice:
        g = lambda k, d=None: self.settings.get_option("audio", k, d)  # noqa: E731
        return DeviceChoice(
            hostapi=g("hostapi", "auto") or "auto",
            input_name=g("input_device"),
            output_name=g("output_device"),
            latency=g("latency", "high") or "high",
            latency_offset_ms=float(g("latency_offset_ms", 0.0) or 0.0),
        )

    def _build_ui(self) -> None:
        shell = QtWidgets.QWidget(self)
        root = QtWidgets.QVBoxLayout(shell)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.video_panel = VideoPanel(self)
        self.video_panel.importRequested.connect(self.import_video)
        self.video_panel.seekRequested.connect(self._seek_to)
        root.addWidget(self.video_panel)

        self.tips_bar = WorkflowTipsBar(self)
        root.addWidget(self.tips_bar)

        body = QtWidgets.QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.arrange_view = ArrangeView(self.timeline, self)
        self.process_panel = ProcessPanel(self)
        body.addWidget(self.arrange_view, stretch=4)
        body.addWidget(self.process_panel, stretch=0)
        root.addLayout(body, stretch=1)

        self.transport_bar = TransportBar(self)
        root.addWidget(self.transport_bar)
        self.setCentralWidget(shell)

        self.device_label = QtWidgets.QLabel("audio off")
        self.statusBar().addPermanentWidget(self.device_label)

        self.arrange_view.trackSelected.connect(self._on_track_selected)
        self.arrange_view.playheadMoved.connect(self._seek_to)
        self.arrange_view.armToggled.connect(self._toggle_arm_track)
        self.arrange_view.muteToggled.connect(self._toggle_mute)
        self.arrange_view.soloToggled.connect(self._toggle_solo)
        self.arrange_view.takeSelected.connect(self._select_take)
        self.process_panel.monitorToggled.connect(self._toggle_monitor)
        self.process_panel.bypassToggled.connect(self._toggle_bypass)
        self.process_panel.resetRequested.connect(self._reset_processing)
        self.process_panel.captureNoiseRequested.connect(self.capture_noise_sample)
        self.process_panel.pictureLockReferenceRequested.connect(self.use_picture_lock_reference)
        self.process_panel.isolateOfflineRequested.connect(self.isolate_take_offline)

    def _create_menus(self) -> None:
        bar = self.menuBar()
        file_menu = bar.addMenu("File")
        file_menu.addAction("New", self.new_project)
        file_menu.addAction("Open…", self.open_project)
        file_menu.addAction("Save", self.save_project)
        file_menu.addAction("Save As…", self.save_project_as)
        file_menu.addSeparator()
        file_menu.addAction("Import Audio…", self.import_audio)
        file_menu.addAction("Import Video…", self.import_video)
        file_menu.addAction("Export…", self.export_audio)
        file_menu.addSeparator()
        file_menu.addAction("Exit", self.close)

        edit_menu = bar.addMenu("Edit")
        edit_menu.addAction("Undo", self.undo)
        edit_menu.addAction("Redo", self.redo)
        edit_menu.addSeparator()
        edit_menu.addAction("Delete Clip at Playhead", self.delete_clip_at_playhead)
        edit_menu.addAction("Add Track", self.add_track)

        options_menu = bar.addMenu("Options")
        options_menu.addAction("Preferences…", self.open_preferences)
        options_menu.addAction("MP3 Bitrate…", self._choose_bitrate)
        options_menu.addAction("Capture Noise Print @ Playhead", self.capture_noise_sample)
        options_menu.addAction("Set Reference (Match EQ)…", self._choose_reference)
        options_menu.addAction("Use Picture Lock as Reference", self.use_picture_lock_reference)

        view_menu = bar.addMenu("View")
        view_menu.addAction("Zoom In", lambda: self.arrange_view.set_zoom(1))
        view_menu.addAction("Zoom Out", lambda: self.arrange_view.set_zoom(-1))
        follow = view_menu.addAction("Follow Playhead")
        follow.setCheckable(True)
        follow.setChecked(True)
        follow.toggled.connect(lambda on: setattr(self.arrange_view, "follow_playhead", on))
        view_menu.addAction("Quick Tour…", self.show_quick_tour)

    def _wire_transport(self) -> None:
        self.transport_bar.playClicked.connect(self.toggle_playback)
        self.transport_bar.stopClicked.connect(self.stop_playback)
        self.transport_bar.recordClicked.connect(self.toggle_record)
        self.transport_bar.armClicked.connect(self.toggle_arm_selected)
        self.transport_bar.bladeClicked.connect(self.blade_at_cursor)
        self.transport_bar.markerClicked.connect(self.add_marker_at_cursor)
        self.transport_bar.loopInClicked.connect(self.set_loop_in)
        self.transport_bar.loopOutClicked.connect(self.set_loop_out)
        self.transport_bar.loopToggleClicked.connect(self.toggle_loop)
        self.transport_bar.punchClicked.connect(self.punch_record)

    def _setup_hotkeys(self) -> None:
        for shortcut in self._shortcuts:
            shortcut.deleteLater()
        self._shortcuts.clear()
        bindings = self.settings.hotkey_bindings()
        mapping = {
            "play_pause": self.toggle_playback,
            "record_take": self.toggle_record,
            "arm_track": self.toggle_arm_selected,
            "record_armed": self.toggle_record,
            "blade": self.blade_at_cursor,
            "marker": self.add_marker_at_cursor,
            "toggle_takelanes": self.cycle_take_lane,
            "save": self.save_project,
            "save_as": self.save_project_as,
            "open": self.open_project,
            "new": self.new_project,
            "export": self.export_audio,
            "import": self.import_audio,
            "zoom_in": lambda: self.arrange_view.set_zoom(1),
            "zoom_out": lambda: self.arrange_view.set_zoom(-1),
            "bypass_processing": lambda: self.process_panel.btn_bypass.toggle(),
            "monitor_processed": lambda: self.process_panel.btn_monitor.toggle(),
            "undo": self.undo,
            "redo": self.redo,
            "loop_in": self.set_loop_in,
            "loop_out": self.set_loop_out,
            "toggle_loop": self.toggle_loop_hotkey,
            "punch_record": self.punch_record,
        }
        for action_name, handler in mapping.items():
            seq_text = bindings.get(action_name)
            if not seq_text:
                continue
            shortcut = QtGui.QShortcut(QtGui.QKeySequence(seq_text), self)
            shortcut.activated.connect(handler)
            self._shortcuts.append(shortcut)

    # ================================================================== processing / snapshot
    def apply_preset(self, preset_key: str) -> None:
        self._current_preset = preset_key
        self.process_panel.apply_preset(preset_key, get_preset(preset_key))
        if hasattr(self, "_params_timer"):
            self._params_timer.start()

    def _processing_options(self) -> ProcessingOptions:
        state = self.process_panel.processing_state()
        ref = self.settings.get_option("processing", "reference_file")
        return ProcessingOptions(
            preset_key=self._current_preset,
            reference_path=Path(ref) if ref else None,
            match_weight=state.match_weight,
            tilt_db_per_oct=state.tilt_db_per_oct,
            isolation_amount=state.isolation_amount,
            dereverb_amount=state.dereverb_amount,
            denoise_reduction_db=state.denoise_db,
            denoise_floor_db=state.denoise_floor_db,
            denoise_sensitivity=state.denoise_sensitivity,
            noise_profile=self._noise_profile,
            use_noise_profile=state.use_noise_profile,
            gate_enable=state.gate_enable,
            bypass=self.recorder.bypass_processing,
            use_ml_isolation=state.use_ml_isolation,
        )

    def _chain_params_for(self, track_id: int, opts: Optional[ProcessingOptions] = None) -> Optional[ChainParams]:
        track = self.timeline.tracks.get(track_id)
        if track is None or track.is_guide:
            return None
        opts = opts or self._processing_options()
        sr = self.timeline.sample_rate
        pairs = []
        spec = None
        total = 0.0
        for clip in track.clips:
            take = clip.active_take()
            if take is None or not take.has_audio():
                continue
            dur = len(take.data) / sr
            pairs.append((take_loudness(take, sr), dur))
            s = cached_take_spectrum(take.data)
            spec = s * dur if spec is None else spec + s * dur
            total += dur
        gain = gain_for_loudness(combined_loudness(pairs))
        material = spec / total if spec is not None and total > 0 else None
        return build_chain_params(opts, sr, input_gain=gain, material_spectrum=material)

    def _build_snapshot(self, *, for_export: bool = False, exclude_from: Optional[tuple[int, float]] = None) -> MixSnapshot:
        opts = self._processing_options()
        snap = snapshot_timeline(
            self.timeline,
            lambda tid: self._chain_params_for(tid, opts),
            bypass=self.recorder.bypass_processing,
            for_export=for_export,
        )
        if exclude_from is not None:
            # while recording, the record track's old material is muted from the record point on
            track_id, start_sec = exclude_from
            cut = int(round(start_sec * snap.sr))
            for tv in snap.tracks:
                if tv.id == track_id:
                    tv.clips = [
                        ClipView(start=c.start, end=min(c.end, cut), data=c.data[: max(0, cut - c.start)])
                        for c in tv.clips
                        if c.start < cut
                    ]
        return snap

    def _push_snapshot(self) -> None:
        if self.engine.is_playing and not self.engine.is_recording:
            try:
                self.engine.update_snapshot(self._build_snapshot())
            except Exception as exc:
                self._set_status(f"Processing update failed: {exc}")

    def _timeline_changed(self, *, dirty: bool = True) -> None:
        self.arrange_view.refresh()
        if dirty:
            self._mark_dirty()
        self._push_snapshot()

    # ================================================================== engine polling
    def _ensure_stream(self, need_input: bool) -> bool:
        try:
            self.engine.open(need_input=need_input)
        except EngineError as exc:
            self._set_status(str(exc))
            QtWidgets.QMessageBox.warning(self, "Audio device", f"{exc}\n\nCheck Options → Preferences → Audio.")
            return False
        self._update_device_label()
        return True

    def _update_device_label(self) -> None:
        if not self.engine.is_open:
            self.device_label.setText("audio off")
            return
        lin, lout = self.engine.latency_info()
        text = self.engine.device_description()
        self.device_label.setText(f"{text}  ·  in {lin * 1000:.0f} ms / out {lout * 1000:.0f} ms")

    def _maybe_close_stream(self) -> None:
        if self.engine.is_playing:
            return
        if any(t.armed for t in self.timeline.tracks.values()):
            return
        self.engine.close()
        self.transport_bar.meter_in.reset()
        self.transport_bar.meter_out.reset()
        self._update_device_label()

    def _poll_engine(self) -> None:
        if self.engine.is_open:
            pin, pout = self.engine.take_meters()
            self.transport_bar.meter_in.set_peak(pin)
            self.transport_bar.meter_out.set_peak(pout)
        for event in self.engine.poll_events():
            if event == "auto_stop":
                self._stop_transport()
            elif event.startswith("render_error"):
                self._set_status(f"Audio render error: {event.split(':', 1)[-1]}")
            elif event.startswith("no_input"):
                self._set_status("Microphone could not be opened — playback only")
        if not self.engine.is_playing:
            return
        pos = self.engine.position_sec()
        shown = max(0.0, pos)
        self.transport.position = shown
        self.arrange_view.set_playhead(shown, follow=True)
        self.transport_bar.set_time(shown)
        self.video_panel.set_time_label(shown)
        if self.video_panel.has_video():
            if pos < 0:
                self.video_panel.pause()
                self.video_panel.seek(0.0)
            else:
                if abs(self.video_panel.position_sec() - pos) > 0.12:
                    self.video_panel.seek(pos)
                self.video_panel.play()
        span = self.engine.recording_span()
        if span is not None and self._record_track_id is not None:
            self.arrange_view.set_recording((self._record_track_id, span[0], span[1]))

    # ================================================================== transport
    def _loop_tuple(self) -> Optional[tuple[float, float]]:
        if self._loop_enabled and self._loop_in is not None and self._loop_out is not None and self._loop_out > self._loop_in:
            return (self._loop_in, self._loop_out)
        return None

    def toggle_playback(self) -> None:
        if self.engine.is_recording:
            self._stop_transport()
            return
        if self.engine.is_playing:
            self._stop_transport()
            self._set_status("Paused")
            return
        if not self._ensure_stream(need_input=any(t.armed for t in self.timeline.tracks.values())):
            return
        start = self.transport.position
        loop = self._loop_tuple()
        if loop and not (loop[0] <= start < loop[1]):
            start = loop[0]
        self.engine.start_playback(self._build_snapshot(), start, loop=loop)
        self._stop_pressed_once = False
        self.transport.play()
        self.transport_bar.set_playing(True)
        self._set_status("Playing")

    def stop_playback(self) -> None:
        if self.engine.is_playing:
            self._stop_transport()
            self._set_status("Stopped")
            self._stop_pressed_once = True
            return
        # second press: back to start
        self._seek_to(0.0)
        self._set_status("Stopped · at start")

    def _stop_transport(self) -> None:
        was_recording = self.engine.is_recording
        try:
            result = self.engine.stop()
        except EngineError as exc:
            result = None
            QtWidgets.QMessageBox.critical(self, "Recording", str(exc))
        self.transport.pause()
        self.transport_bar.set_playing(False)
        self.transport_bar.set_recording(False)
        self.video_panel.pause()
        self.arrange_view.set_recording(None)
        if was_recording and result is not None:
            self._commit_recording(result)
        self._record_track_id = None
        self._maybe_close_stream()

    def _seek_to(self, seconds: float) -> None:
        seconds = max(0.0, seconds)
        self.transport.locate(seconds)
        self.arrange_view.set_playhead(seconds)
        self.video_panel.seek(seconds)
        self._sync_transport_time()
        if self.engine.is_playing and not self.engine.is_recording:
            loop = self._loop_tuple()
            self.engine.start_playback(self._build_snapshot(), seconds, loop=loop)

    def _sync_transport_time(self) -> None:
        self.transport_bar.set_time(self.transport.position)
        self.video_panel.set_time_label(self.transport.position)

    # ================================================================== recording
    def _audio_dir(self) -> Path:
        if self.project_path:
            return audio_dir_for(self.project_path)
        return Path.cwd() / "VOX_audio"

    def toggle_record(self) -> None:
        if self.engine.is_recording:
            self._stop_transport()
            return
        self._start_recording(self.transport.position, punch_out=None)

    def punch_record(self) -> None:
        if self.engine.is_recording:
            self._stop_transport()
            return
        if self._loop_in is not None and self._loop_out is not None and self._loop_out - self._loop_in >= 0.05:
            self._start_recording(self._loop_in, punch_out=self._loop_out)
        else:
            self._start_recording(self.transport.position, punch_out=None)
            self._set_status("Punch-in without loop region: recording until Stop (set [ and ] for auto punch-out)")

    def _start_recording(self, start_sec: float, punch_out: Optional[float]) -> None:
        track_id = self._selected_track_id()
        if track_id is None:
            QtWidgets.QMessageBox.information(self, "Record", "Add or select a track first")
            self.transport_bar.set_recording(False)
            return
        track = self.timeline.get_track(track_id)
        if track.is_guide:
            QtWidgets.QMessageBox.information(self, "Record", "Picture Lock is a guide track — select a voice track")
            self.transport_bar.set_recording(False)
            return
        if not track.armed:
            self.timeline.arm_track(track_id, True)
            self.arrange_view.refresh()
            self.transport_bar.set_armed(True)
        if self.engine.is_playing:
            self.engine.stop()
        if not self._ensure_stream(need_input=True):
            self.transport_bar.set_recording(False)
            return
        g = lambda k, d: self.settings.get_option("audio", k, d)  # noqa: E731
        path = new_take_path(self._audio_dir(), prefix="rec")
        try:
            self.engine.start_recording(
                self._build_snapshot(exclude_from=(track_id, start_sec)),
                start_sec,
                path,
                preroll_sec=float(g("preroll_sec", 3.0)),
                beeps=bool(g("countdown_beeps", True)),
                punch_out_sec=punch_out,
                postroll_sec=float(g("postroll_sec", 0.5)),
            )
        except EngineError as exc:
            self.transport_bar.set_recording(False)
            QtWidgets.QMessageBox.warning(self, "Record", str(exc))
            return
        self._record_track_id = track_id
        self.transport.play()
        self.transport_bar.set_recording(True)
        self.transport_bar.set_playing(True)
        where = f"{start_sec:.1f}–{punch_out:.1f}s" if punch_out is not None else f"from {start_sec:.1f}s"
        self._set_status(f"● Recording {track.name} {where} — Space/● to stop")

    def _commit_recording(self, result) -> None:
        track_id = self._record_track_id
        if track_id is None or track_id not in self.timeline.tracks:
            return
        if result.frames < int(0.05 * self.timeline.sample_rate):
            try:
                result.path.unlink(missing_ok=True)
            except OSError:
                pass
            self._set_status("Recording too short — discarded")
            return
        data = open_take(result.path)
        lufs = loudness.estimate_loudness(data, self.timeline.sample_rate)
        self._undo_push()
        rec = self.recorder.commit(
            track_id,
            result.start_sec,
            data,
            source=str(result.path.resolve()),
            lufs=float(lufs) if np.isfinite(lufs) else None,
        )
        self.transport.locate(result.start_sec + result.frames / self.timeline.sample_rate)
        self.arrange_view.set_playhead(self.transport.position)
        self._sync_transport_time()
        self._timeline_changed()
        secs = result.frames / self.timeline.sample_rate
        extra = f" · {result.overflows} input dropouts!" if result.overflows else ""
        kind = "new take" if len(rec.clip.takes) > 1 else "clip"
        peak = float(np.max(np.abs(data))) if len(data) else 0.0
        clip_warn = " · CLIPPING — lower the mic gain" if peak >= 0.989 else ""
        self._set_status(f"Recorded {secs:.1f}s ({kind}){extra}{clip_warn}")

    # ================================================================== tracks
    def _selected_track_id(self) -> Optional[int]:
        track_id = self.arrange_view.selected_track_id
        if track_id is not None and track_id in self.timeline.tracks:
            return track_id
        if self.timeline.tracks:
            return next(iter(self.timeline.tracks))
        return None

    def _on_track_selected(self, track_id: int) -> None:
        track = self.timeline.tracks[track_id]
        self.transport_bar.set_armed(track.armed)
        self.process_panel.set_monitor_checked(track.monitor_processed)
        self._set_status(f"Track: {track.name}")

    def toggle_arm_selected(self) -> None:
        track_id = self._selected_track_id()
        if track_id is not None:
            self._toggle_arm_track(track_id)

    def _toggle_arm_track(self, track_id: int) -> None:
        track = self.timeline.get_track(track_id)
        if track.is_guide:
            return
        self.timeline.arm_track(track_id, not track.armed)
        self.arrange_view.refresh()
        self.transport_bar.set_armed(track.armed)
        if track.armed:
            self._ensure_stream(need_input=True)  # input meter shows while armed
        else:
            self._maybe_close_stream()
        self._set_status(f"{track.name} {'armed — watch the IN meter' if track.armed else 'disarmed'}")

    def _toggle_mute(self, track_id: int) -> None:
        track = self.timeline.get_track(track_id)
        track.muted = not track.muted
        self._timeline_changed()

    def _toggle_solo(self, track_id: int) -> None:
        track = self.timeline.get_track(track_id)
        track.solo = not track.solo
        self._timeline_changed()

    def add_track(self) -> None:
        name, ok = QtWidgets.QInputDialog.getText(self, "Add track", "Track name:", text=f"Voice {len(self.timeline.tracks) + 1}")
        if not ok or not name.strip():
            return
        self._undo_push()
        track = self.timeline.add_track(name.strip(), TRACK_COLORS[len(self.timeline.tracks) % len(TRACK_COLORS)])
        track.monitor_processed = True
        self._timeline_changed()

    def _toggle_monitor(self, state: bool) -> None:
        track_id = self._selected_track_id()
        if track_id is not None:
            self.timeline.get_track(track_id).monitor_processed = state
        self.arrange_view.refresh()
        self._push_snapshot()

    def _toggle_bypass(self, state: bool) -> None:
        self.recorder.bypass_processing = state
        self._push_snapshot()

    def _reset_processing(self) -> None:
        self.process_panel.update_from_preset(get_preset(self._current_preset))
        self._params_timer.start()

    # ================================================================== edits
    def _undo_push(self) -> None:
        self._undo.push(self.timeline)

    def undo(self) -> None:
        if self._undo.undo(self.timeline):
            self._timeline_changed()
            self._set_status("Undo")

    def redo(self) -> None:
        if self._undo.redo(self.timeline):
            self._timeline_changed()
            self._set_status("Redo")

    def _clip_at_playhead(self, track_id: int, *, fallback_first: bool = True) -> tuple[Optional[Clip], float]:
        track = self.timeline.get_track(track_id)
        pos = self.transport.position
        for clip in track.clips:
            if clip.start <= pos < clip.end:
                return clip, pos - clip.start
        if fallback_first and track.clips:
            return track.clips[0], 0.0
        return None, 0.0

    def _select_take(self, clip_id: int, take_id: int) -> None:
        clip = self.timeline.find_clip(clip_id)
        if clip is None or (clip.active_take() and clip.active_take().id == take_id):
            return
        self._undo_push()
        if self.timeline.set_active_take(clip_id, take_id):
            self._timeline_changed()
            self._set_status(f"Active take #{take_id}")

    def cycle_take_lane(self) -> None:
        track_id = self._selected_track_id()
        if track_id is None:
            return
        clip, _ = self._clip_at_playhead(track_id)
        if clip is None or len(clip.takes) < 2:
            self._set_status("Single take only")
            return
        self._undo_push()
        take_id = self.timeline.cycle_active_take(clip.id)
        self._timeline_changed()
        self._set_status(f"Active take #{take_id}")

    def blade_at_cursor(self) -> None:
        track_id = self._selected_track_id()
        if track_id is None:
            return
        clip, _ = self._clip_at_playhead(track_id, fallback_first=False)
        position = self.transport.position
        if clip is None or not (clip.start < position < clip.end):
            self._set_status("Blade: put the playhead inside a clip on the selected track")
            return
        self._undo_push()
        self.timeline.blade(clip.id, position)
        self._timeline_changed()
        self._set_status(f"Split at {position:.2f}s")

    def delete_clip_at_playhead(self) -> None:
        track_id = self._selected_track_id()
        if track_id is None:
            return
        clip, _ = self._clip_at_playhead(track_id, fallback_first=False)
        if clip is None:
            self._set_status("No clip at playhead on the selected track")
            return
        self._undo_push()
        self.timeline.remove_clip(clip.id)
        self._timeline_changed()
        self._set_status("Clip deleted (Ctrl+Z to undo)")

    def add_marker_at_cursor(self) -> None:
        marker = self.timeline.add_marker(self.transport.position, f"M{len(self.timeline.markers) + 1}")
        self._timeline_changed()
        self._set_status(f"Marker {marker.name} @ {marker.position:.1f}s")

    # ================================================================== loop
    def set_loop_in(self) -> None:
        self._loop_in = self.transport.position
        if self._loop_out is not None and self._loop_out <= self._loop_in:
            self._loop_out = None
        self._update_loop_ui()
        self._set_status(f"Loop in @ {self._loop_in:.1f}s")

    def set_loop_out(self) -> None:
        self._loop_out = self.transport.position
        if self._loop_in is not None and self._loop_out <= self._loop_in:
            self._loop_in, self._loop_out = self._loop_out, self._loop_in
        self._update_loop_ui()
        self._set_status(f"Loop out @ {self._loop_out:.1f}s")

    def toggle_loop_hotkey(self) -> None:
        self.transport_bar.btn_loop.toggle()
        self.toggle_loop()

    def toggle_loop(self) -> None:
        if self._loop_in is None or self._loop_out is None:
            QtWidgets.QMessageBox.information(self, "Loop", "Set loop in ([) and loop out (]) first")
            self.transport_bar.btn_loop.setChecked(False)
            return
        self._loop_enabled = self.transport_bar.btn_loop.isChecked()
        self._update_loop_ui()
        if self.engine.is_playing and not self.engine.is_recording:
            self.engine.set_loop(self._loop_tuple())
        self._set_status("Loop on" if self._loop_enabled else "Loop off")

    def _update_loop_ui(self) -> None:
        self.arrange_view.set_loop_region(self._loop_in, self._loop_out)
        self.transport_bar.set_loop_region(self._loop_in, self._loop_out)
        self.transport_bar.set_loop_enabled(self._loop_enabled)

    # ================================================================== noise print / reference / isolation
    def _restore_noise_profile(self) -> None:
        payload = self.settings.get_option("processing", "noise_profile")
        profile = NoiseProfile.from_dict(payload if isinstance(payload, dict) else None)
        if profile:
            self._noise_profile = profile
            self.process_panel.set_noise_profile_status(profile.duration_sec)

    def capture_noise_sample(self) -> None:
        track_id = self._selected_track_id()
        if track_id is None:
            QtWidgets.QMessageBox.information(self, "Noise print", "Select a track with audio first")
            return
        clip, offset = self._clip_at_playhead(track_id, fallback_first=False)
        take = clip.active_take() if clip else None
        if take is None or not take.has_audio():
            QtWidgets.QMessageBox.information(self, "Noise print", "Put the playhead on a noise-only moment of a clip")
            return
        sr = self.timeline.sample_rate
        center = int(offset * sr)
        half = int(0.25 * sr)
        segment = np.asarray(take.data[max(0, center - half) : min(len(take.data), center + half)])
        if len(segment) < sr // 20:
            QtWidgets.QMessageBox.warning(self, "Noise print", "Too little audio at playhead — need ~0.05 s of noise")
            return
        try:
            profile = NoiseProfile.capture(segment, sr)
        except ValueError as exc:
            QtWidgets.QMessageBox.warning(self, "Noise print", str(exc))
            return
        self._noise_profile = profile
        self.settings.set_option("processing", "noise_profile", profile.to_dict())
        self.process_panel.set_noise_profile_status(profile.duration_sec)
        self._push_snapshot()
        self._set_status(f"Noise profile captured ({profile.duration_sec:.2f}s)")

    def _ensure_picture_track(self):
        for track in self.timeline.tracks.values():
            if track.is_guide:
                return track
        return self.timeline.add_track("Picture Lock", TRACK_COLORS[2], kind=TRACK_GUIDE)

    def use_picture_lock_reference(self) -> None:
        track = next((t for t in self.timeline.tracks.values() if t.is_guide), None)
        clip = track.clips[0] if track and track.clips else None
        take = clip.active_take() if clip else None
        if take is None or not take.has_audio():
            QtWidgets.QMessageBox.information(self, "Match EQ", "Import video first (Picture Lock track)")
            return
        if take.source and Path(take.source).exists():
            ref_path = Path(take.source)
        else:
            from app.audio.engine import write_wav_mono

            ref_path = self._audio_dir() / "picture_lock_ref.wav"
            write_wav_mono(ref_path, take.data, self.timeline.sample_rate)
        self.settings.set_option("processing", "reference_file", str(ref_path))
        self._push_snapshot()
        self._set_status(f"Match EQ reference: Picture Lock ({len(take.data) / self.timeline.sample_rate:.1f}s)")

    def isolate_take_offline(self) -> None:
        track_id = self._selected_track_id()
        if track_id is None:
            return
        clip, _ = self._clip_at_playhead(track_id, fallback_first=False)
        take = clip.active_take() if clip else None
        if clip is None or take is None or not take.has_audio():
            QtWidgets.QMessageBox.information(self, "Isolate", "Put the playhead on a clip of the selected track")
            return
        amount = max(0.5, self.process_panel.processing_state().isolation_amount)
        use_ml = self.process_panel.processing_state().use_ml_isolation
        data = take.data
        sr = self.timeline.sample_rate

        def work(progress, cancelled):
            if use_ml:
                from app.dsp.ml_separation import isolate_voice_ml

                return isolate_voice_ml(np.asarray(data), sr, amount)
            from app.dsp.separation import isolate_voice

            return isolate_voice(np.asarray(data), sr, amount)

        def done(result):
            self._undo_push()
            new = np.asarray(result, dtype=np.float32)
            self.timeline.add_take(clip, data=new, start=0.0, end=len(new) / sr, active=True)
            self._timeline_changed()
            self._set_status("Isolated take added (previous take kept in lanes)")

        label = "Demucs" if use_ml else "HPSS"
        self._run_task(f"Isolating voice ({label})…", work, done, determinate=False)

    # ================================================================== import / export
    def import_audio(self) -> None:
        track_id = self._selected_track_id()
        if track_id is None or self.timeline.get_track(track_id).is_guide:
            QtWidgets.QMessageBox.information(self, "Import", "Select a voice track first")
            return
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Import audio", filter=AUDIO_IMPORT_FILTER)
        if not path:
            return
        sr = self.timeline.sample_rate
        start = self.transport.position

        def work(progress, cancelled):
            from app.audio.audiofile import write_take

            data, _sr = read_audio_mono(Path(path), sr)
            target = new_take_path(self._audio_dir(), prefix="import")
            write_take(target, data, sr)
            lufs = loudness.estimate_loudness(data, sr)
            return target, lufs

        def done(result):
            target, lufs = result
            data = open_take(target)
            duration = len(data) / sr
            self._undo_push()
            clip = self.timeline.add_clip(track_id, start=start, end=start + duration)
            self.timeline.add_take(
                clip, data=data, start=0.0, end=duration, active=True,
                source=str(target.resolve()), lufs=float(lufs) if np.isfinite(lufs) else None,
            )
            self._timeline_changed()
            self._set_status(f"Imported {Path(path).name} ({duration:.1f}s)")

        self._run_task(f"Importing {Path(path).name}…", work, done, determinate=False)

    def import_video(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Import video (ADR)", filter=VIDEO_IMPORT_FILTER)
        if not path:
            return
        video_path = Path(path)
        sr = self.timeline.sample_rate
        audio_dir = self._audio_dir()

        def work(progress, cancelled):
            return self.video_session.load(video_path, audio_dir, sr)

        def done(result):
            data, _sr = result
            self.video_panel.load(video_path)
            self.video_panel.set_muted(True)
            self._undo_push()
            track = self._ensure_picture_track()
            track.clips.clear()
            duration = len(data) / sr
            clip = self.timeline.add_clip(track.id, start=0.0, end=duration)
            self.timeline.add_take(
                clip, data=data, start=0.0, end=duration, active=True,
                source=str(self.video_session.extracted_audio_path.resolve()),
            )
            self._persist_video_path()
            self._timeline_changed()
            self._set_status(f"Video loaded: {video_path.name} ({duration:.1f}s)")

        self._run_task(f"Extracting audio from {video_path.name}…", work, done, determinate=False)

    def export_audio(self) -> None:
        if self.engine.is_playing:
            self._stop_transport()
        snapshot = self._build_snapshot(for_export=True)
        export_tracks = [t for t in snapshot.tracks if t.audible and not t.is_guide and t.clips]
        if not export_tracks:
            QtWidgets.QMessageBox.warning(self, "Export", "Nothing to export (voice tracks are empty or muted)")
            return
        for tv in snapshot.tracks:
            if tv.is_guide:
                tv.audible = False  # the picture's own audio is never part of the export
        sr = snapshot.sr
        loop = self._loop_tuple()
        if loop:
            start, end = int(loop[0] * sr), int(loop[1] * sr)
            scope = f"loop {loop[0]:.1f}–{loop[1]:.1f}s"
        else:
            start = min(c.start for t in export_tracks for c in t.clips)
            end = max(c.end for t in export_tracks for c in t.clips)
            scope = "whole project"
        default_name = (self.project_path.stem if self.project_path else "VOX export") + ".wav"
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, f"Export ({scope})", str(Path.home() / default_name), "Audio (*.wav *.flac *.mp3)"
        )
        if not path:
            return
        suffix = Path(path).suffix.lower().lstrip(".")
        if suffix not in {"wav", "flac", "mp3"}:
            path += ".wav"
            suffix = "wav"
        bitrate = self.settings.get_option("audio", "mp3_bitrate", 192)

        def work(progress, cancelled):
            mix = render_offline(snapshot, start, end, progress=lambda f: progress(f * 0.9), cancelled=cancelled)
            result = self.exporter.export(mix, sr, Path(path), suffix, mp3_bitrate=bitrate)
            progress(1.0)
            return result

        def done(result):
            r = result.report
            QtWidgets.QMessageBox.information(
                self,
                "Export complete",
                f"Saved to {result.path}\n\nScope: {scope}\nLoudness: {r.integrated_lufs:.1f} LUFS "
                f"(target {r.target_lufs:.0f})\nTrue peak: {r.true_peak:.1f} dBTP\nLRA: {r.loudness_range:.1f} LU",
            )

        self._run_task(f"Exporting {scope}…", work, done, determinate=True)

    def _run_task(self, label: str, fn: Callable, on_done: Callable, *, determinate: bool) -> None:
        dlg = QtWidgets.QProgressDialog(label, "Cancel", 0, 1000 if determinate else 0, self)
        dlg.setWindowTitle("VOX")
        dlg.setWindowModality(QtCore.Qt.WindowModality.WindowModal)
        dlg.setMinimumDuration(300)
        task = _Task(fn, self)
        self._tasks.append(task)

        def finish() -> None:
            dlg.reset()
            if task in self._tasks:
                self._tasks.remove(task)
            task.deleteLater()

        def failed(msg: str) -> None:
            finish()
            if msg != "cancelled":
                QtWidgets.QMessageBox.critical(self, "VOX", msg)
            else:
                self._set_status("Cancelled")

        def succeeded(result) -> None:
            finish()
            try:
                on_done(result)
            except Exception as exc:
                QtWidgets.QMessageBox.critical(self, "VOX", str(exc))

        task.progressed.connect(lambda f: dlg.setValue(int(f * 1000)) if determinate else None)
        task.succeeded.connect(succeeded)
        task.failed.connect(failed)
        dlg.canceled.connect(task.cancel)
        task.start()

    # ================================================================== project
    def _load_project_if_exists(self) -> None:
        if self.database and self.project_path and self.project_path.exists():
            try:
                self._load_timeline(self.database)
            except Exception as exc:
                QtWidgets.QMessageBox.warning(self, "Project", f"Could not load {self.project_path.name}: {exc}")

    def _offer_autosave_recovery(self) -> None:
        if not self.autosaves:
            return
        latest = self.autosaves.newer_than_project()
        if latest is None:
            return
        answer = QtWidgets.QMessageBox.question(
            self,
            "Restore autosave",
            f"An autosave is newer than the saved project:\n{latest.name}\n\nRestore it?",
        )
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        db = ProjectDatabase(latest)
        try:
            self._load_timeline(db, base_dir=self.project_path.parent)
        finally:
            db.close()
        self._mark_dirty()
        self._set_status(f"Restored {latest.name} — save to keep it")

    def _load_timeline(self, db: ProjectDatabase, base_dir: Optional[Path] = None) -> None:
        self.timeline = db.load_timeline(base_dir=base_dir)
        self._rebind_timeline()
        self._restore_video_from_project(db)
        if db.missing_files:
            QtWidgets.QMessageBox.warning(
                self, "Missing audio",
                f"{len(db.missing_files)} take file(s) not found (silence used instead):\n" + "\n".join(db.missing_files[:5]),
            )
        self._set_status(f"Opened {self.project_path.name if self.project_path else ''}")

    def _rebind_timeline(self) -> None:
        if self.engine.is_playing:
            self._stop_transport()
        self.arrange_view.timeline = self.timeline
        self.arrange_view.selected_track_id = None
        self.arrange_view.canvas.selected_track_id = None
        self.recorder = Recorder(self.timeline, self.timeline.sample_rate)
        self.recorder.bypass_processing = self.process_panel.btn_bypass.isChecked()
        self.transport = Transport(self.timeline)
        self.arrange_view.refresh()
        self.arrange_view.set_playhead(0.0)
        self._sync_transport_time()
        self._undo.reset(self.timeline)
        sel = self._selected_track_id()
        if sel is not None:
            self._on_track_selected(sel)

    def _restore_video_from_project(self, db: Optional[ProjectDatabase] = None) -> None:
        db = db or self.database
        if not db:
            return
        meta = db.load_setting("video_path")
        path_str = meta.get("path") if isinstance(meta, dict) else None
        if path_str and Path(path_str).exists():
            self.video_panel.load(Path(path_str))
            self.video_panel.set_muted(True)
            self.video_session.video_path = Path(path_str)

    def _persist_video_path(self) -> None:
        if self.database:
            path = str(self.video_session.video_path) if self.video_session.video_path else None
            self.database.save_setting("video_path", {"path": path})

    def _setup_autosave(self) -> None:
        if hasattr(self, "_autosave_timer"):
            self._autosave_timer.stop()
        interval_sec = int(self.settings.get_option("autosave", "interval_sec", 300))
        self._autosave_timer = QtCore.QTimer(self)
        self._autosave_timer.setInterval(max(30, interval_sec) * 1000)
        self._autosave_timer.timeout.connect(self._autosave_tick)
        self._autosave_timer.start()

    def _autosave_tick(self) -> None:
        if not (self._dirty and self.autosaves) or self.engine.is_recording:
            return
        try:
            self.autosaves.save_timeline(self.timeline)
        except Exception as exc:
            self._set_status(f"Autosave failed: {exc}")

    def new_project(self) -> None:
        if not self._confirm_discard():
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "New project — choose a name and folder", str(self._default_projects_dir() / "Untitled.voxproj"),
            "VOX Project (*.voxproj)",
        )
        if not path:
            return
        if not path.endswith(".voxproj"):
            path += ".voxproj"
        self._switch_project(Path(path))
        self.timeline = Timeline()
        self.video_session.clear()
        self.video_panel.clear()
        self._loop_in = self._loop_out = None
        self._loop_enabled = False
        self._update_loop_ui()
        voice = self.timeline.add_track("Dialog" if self.mode == "adr" else "Voice", TRACK_COLORS[0])
        voice.monitor_processed = True
        self._rebind_timeline()
        self.save_project()
        self._set_status("New project")

    def _default_projects_dir(self) -> Path:
        return self.project_path.parent if self.project_path else Path.home()

    def _switch_project(self, path: Path) -> None:
        if self.database:
            self.database.close()
        self.project_path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.database = ProjectDatabase(path)
        self.database.initialize()
        self.autosaves = AutosaveManager(path, slots=self.settings.get_option("autosave", "slots", 5))
        self._dirty = False
        self._update_title()

    def open_project(self) -> None:
        if not self._confirm_discard():
            return
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Open project", str(self._default_projects_dir()), "VOX Project (*.voxproj)"
        )
        if not path:
            return
        self._switch_project(Path(path))
        self.video_session.clear()
        self.video_panel.clear()
        self._load_project_if_exists()
        self._offer_autosave_recovery()

    def save_project(self, show_message: bool = True) -> bool:
        if not self.database or not self.project_path:
            return False
        if self.engine.is_recording:
            self._set_status("Stop recording before saving")
            return False
        try:
            self.database.save_timeline(self.timeline, audio_dir_for(self.project_path))
            self._persist_video_path()
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "Save failed", str(exc))
            return False
        self._dirty = False
        self._update_title()
        if show_message:
            self._set_status(f"Saved {self.project_path.name}")
        return True

    def save_project_as(self) -> None:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save project as", str(self._default_projects_dir()), "VOX Project (*.voxproj)"
        )
        if not path:
            return
        if not path.endswith(".voxproj"):
            path += ".voxproj"
        self._switch_project(Path(path))
        self.save_project()

    def _confirm_discard(self) -> bool:
        if not self._dirty:
            return True
        answer = QtWidgets.QMessageBox.question(
            self,
            "Unsaved changes",
            "Save changes to the current project?",
            QtWidgets.QMessageBox.StandardButton.Save
            | QtWidgets.QMessageBox.StandardButton.Discard
            | QtWidgets.QMessageBox.StandardButton.Cancel,
        )
        if answer == QtWidgets.QMessageBox.StandardButton.Save:
            return self.save_project()
        return answer == QtWidgets.QMessageBox.StandardButton.Discard

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802
        if self.engine.is_recording:
            self._stop_transport()
        if not self._confirm_discard():
            event.ignore()
            return
        self._poll_timer.stop()
        self.engine.shutdown()
        if self.database:
            self.database.close()
        super().closeEvent(event)

    # ================================================================== misc
    def open_preferences(self) -> None:
        if OptionsDialog(self.settings, self).exec():
            self._setup_autosave()
            self._setup_hotkeys()
            if self.engine.is_playing:
                self._stop_transport()
            try:
                self.engine.configure(self._device_choice())
            except EngineError as exc:
                QtWidgets.QMessageBox.warning(self, "Audio device", str(exc))
            self._update_device_label()
            self._set_status("Preferences saved")

    def _choose_bitrate(self) -> None:
        bitrate, ok = QtWidgets.QInputDialog.getItem(
            self, "MP3 Bitrate", "Select bitrate:", ["128", "160", "192", "256", "320"], 2, editable=False
        )
        if ok:
            self.settings.set_option("audio", "mp3_bitrate", int(bitrate))

    def _choose_reference(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Reference for Match EQ", filter=REFERENCE_FILTER)
        if path:
            self.settings.set_option("processing", "reference_file", path)
            self._push_snapshot()
            self._set_status(f"Reference: {Path(path).name}")

    def show_quick_tour(self) -> None:
        from app.ui.quick_tour import QuickTour

        QuickTour(self).exec()

    def _set_status(self, text: str) -> None:
        self.transport_bar.set_status(text)
        self.statusBar().showMessage(text)


__all__ = ["MainWindow"]
