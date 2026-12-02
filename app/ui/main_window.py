"""Main application window — Logic-inspired shell on top of the live audio engine."""
from __future__ import annotations

import traceback
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

from app.audio.audiofile import new_take_path, open_take
from app.audio.device_engine import MONITOR_OFF, MONITOR_PROCESSED, AudioEngine, DeviceChoice, EngineError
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
from app.dsp.realtime import ChainParams, MonitorChain
from app.dsp.render import MixSnapshot, render_offline, snapshot_timeline, ClipView
from app.dsp.workflows import get_workflow
from app.export.audio import AudioExporter, ExportError
from app.plugins.host import PluginHost, PluginSlot, default_plugin_dirs, find_vst3, pedalboard_available, plugin_names
from app.project.database import AutosaveManager, ProjectDatabase, audio_dir_for, unused_audio_files
from app.settings.storage import SettingsStorage
from app.cues.model import CueList
from app.timeline.model import TRACK_GUIDE, Clip, Take, Timeline
from app.timeline.undo import UndoStack
from app.ui.arrange_view import ArrangeView
from app.ui.cue_panel import CuePanel
from app.ui.delivery_mixin import DeliveryMixin
from app.ui.export_dialog import ExportDialog
from app.ui.options_dialog import OptionsDialog
from app.ui.start_screen import recent_projects, remember_project
from app.ui import palette
from app.ui.palette import TRACK_COLORS
from app.ui.process_panel import ProcessPanel
from app.ui.script_mixin import ScriptMixin
from app.ui.sync_panel import MODE_SAME, REF_BOTH, REF_LIPS, REF_VOICE, Inspector, SyncPanel
from app.ui.transport_bar import TransportBar
from app.ui.video_panel import VideoPanel
from app.ui.workflow_tips import WorkflowTipsBar
from app.video.proxy import existing_proxy, make_proxy
from app.video.session import VideoSession
from app.i18n import tr

VIDEO_IMPORT_FILTER = tr("Video") + " (*.mp4 *.mov *.mkv *.avi *.webm *.m4v);;" + tr("All files") + " (*.*)"
REFERENCE_FILTER = tr("Audio") + " (*.wav *.flac *.mp3 *.ogg *.m4a);;" + tr("All files") + " (*.*)"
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


class MainWindow(ScriptMixin, DeliveryMixin, QtWidgets.QMainWindow):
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
        self.plugins = PluginHost(self.timeline.sample_rate)
        self._close_after_editor = False
        self._cycle_status = None
        self._monitor_plugins: dict = {}
        self._lips = None  # MouthTrack of the picture
        self._video_fps = 25.0
        self._streamers = True  # slot uid -> (state, LivePlugin) used only by input monitoring
        self.exporter = AudioExporter()
        self._init_script()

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
        self.process_panel.set_input_monitor(self.settings.get_option("audio", "input_monitor", MONITOR_OFF) or MONITOR_OFF)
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
        self._set_status(tr("Workflow: {v1}", v1=self._mode_label()))

    def _mode_label(self) -> str:
        return {"podcast": tr("Podcast"), "audiobook": tr("Audiobook"), "adr": tr("Dubbing")}.get(self.mode, self.mode)

    def _update_title(self) -> None:
        name = self.project_path.stem if self.project_path else tr("Untitled")
        star = " •" if self._dirty else ""
        self.setWindowTitle(tr("{name}{star} — VOX ({v3})", name=name, star=star, v3=self._mode_label()))
        if hasattr(self, "lbl_project"):
            self.lbl_project.setText(f"{name}{star}")
            self.lbl_mode.setText(self._mode_label().upper())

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
            input_channel=int(g("input_channel", 1) or 1),
        )

    def _build_ui(self) -> None:
        shell = QtWidgets.QWidget(self)
        root = QtWidgets.QVBoxLayout(shell)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.video_panel = VideoPanel(self)
        self.video_panel.importRequested.connect(self.import_video)
        self.video_panel.seekRequested.connect(self._seek_to)

        # kept for its API (workflow hints); the hints now live in the quick tour
        self.tips_bar = WorkflowTipsBar(self)
        self.tips_bar.hide()

        body_widget = QtWidgets.QWidget(self)
        body = QtWidgets.QHBoxLayout(body_widget)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.arrange_view = ArrangeView(self.timeline, self)
        self.process_panel = ProcessPanel(self)
        self.sync_panel = SyncPanel(self)
        self.cue_panel = CuePanel(self)
        self.inspector = Inspector(self.process_panel, self.sync_panel, self, script=self.cue_panel)
        body.addWidget(self.arrange_view, stretch=4)
        body.addWidget(self.inspector, stretch=0)

        # picture above, tracks below; the user drags the divider
        self.splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical, self)
        self.splitter.setHandleWidth(6)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setStyleSheet(
            f"QSplitter::handle {{ background: {palette.BG_DEEP}; }}"
            f" QSplitter::handle:hover {{ background: {palette.BORDER_LIGHT}; }}"
        )
        self.splitter.addWidget(self.video_panel)
        self.splitter.addWidget(body_widget)
        self.splitter.setStretchFactor(0, 2)
        self.splitter.setStretchFactor(1, 3)
        root.addWidget(self.splitter, stretch=1)

        # project chip in the menu bar corner
        chip = QtWidgets.QWidget()
        chip_lay = QtWidgets.QHBoxLayout(chip)
        chip_lay.setContentsMargins(0, 0, 10, 0)
        chip_lay.setSpacing(8)
        logo = QtWidgets.QLabel(tr("VOX"))
        logo.setStyleSheet(f"color: {palette.BRAND_A}; font-weight: 900; letter-spacing: 2px;")
        self.lbl_project = QtWidgets.QLabel("")
        self.lbl_project.setStyleSheet(f"color: {palette.TEXT_PRIMARY}; font-weight: 600;")
        self.lbl_mode = QtWidgets.QLabel("")
        self.lbl_mode.setStyleSheet(
            f"color: {palette.BRAND_A}; background: rgba(255,138,76,0.12); border: 1px solid rgba(255,138,76,0.35);"
            " border-radius: 9px; padding: 1px 9px; font-size: 10px; font-weight: 700;"
        )
        chip_lay.addWidget(logo)
        chip_lay.addWidget(self.lbl_project)
        chip_lay.addWidget(self.lbl_mode)
        self._chip = chip  # keep a Python reference: the menu bar does not own it until shown
        self.menuBar().setCornerWidget(chip, QtCore.Qt.Corner.TopRightCorner)

        self.transport_bar = TransportBar(self)
        root.addWidget(self.transport_bar)
        self.setCentralWidget(shell)

        self.device_label = QtWidgets.QLabel(tr("audio off"))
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
        self.process_panel.presetChosen.connect(self._on_preset_chosen)
        self.sync_panel.analyseRequested.connect(self.analyse_lips)
        self.sync_panel.lipsVisibleToggled.connect(self.arrange_view.set_lips_visible)
        self.sync_panel.alignRequested.connect(self.align_clip)
        self.sync_panel.checkRequested.connect(self.check_sync)
        self.sync_panel.nudgeRequested.connect(self.nudge_clip)
        self.sync_panel.phraseActivated.connect(self._seek_to)
        self.sync_panel.streamersToggled.connect(lambda on: setattr(self, "_streamers", on))
        self.process_panel.inputMonitorChanged.connect(self._on_input_monitor_changed)
        self.process_panel.pluginAddRequested.connect(self.add_plugin)
        self.process_panel.pluginEditRequested.connect(self.edit_plugin)
        self.process_panel.pluginRemoveRequested.connect(self.remove_plugin)
        self.process_panel.pluginMoveRequested.connect(self.move_plugin)
        self.process_panel.pluginToggled.connect(self.toggle_plugin)
        self.arrange_view.volumeChanged.connect(self._on_volume_changed)
        self.arrange_view.volumeCommitted.connect(self._on_volume_committed)
        self._wire_script()

    def _create_menus(self) -> None:
        bar = self.menuBar()
        file_menu = bar.addMenu(tr("File"))
        file_menu.addAction(tr("New"), self.new_project)
        file_menu.addAction(tr("Open…"), self.open_project)
        file_menu.addAction(tr("Save"), self.save_project)
        file_menu.addAction(tr("Save As…"), self.save_project_as)
        self.recent_menu = file_menu.addMenu(tr("Open Recent"))
        self.recent_menu.aboutToShow.connect(self._fill_recent_menu)
        file_menu.addAction(tr("Clean Up Unused Audio…"), self.clean_unused_audio)
        file_menu.addSeparator()
        file_menu.addAction(tr("Import Audio…"), self.import_audio)
        file_menu.addAction(tr("Import Video…"), self.import_video)
        file_menu.addAction(tr("Import Script (subtitles / cue sheet)…"), self.import_script)
        file_menu.addAction(tr("Export…"), self.export_audio)
        file_menu.addAction(tr("Deliver to the Mix (BWF + AAF / EDL)…"), self.export_for_mix)
        file_menu.addSeparator()
        file_menu.addAction(tr("Exit"), self.close)

        edit_menu = bar.addMenu(tr("Edit"))
        edit_menu.addAction(tr("Undo"), self.undo)
        edit_menu.addAction(tr("Redo"), self.redo)
        edit_menu.addSeparator()
        edit_menu.addAction(tr("Delete Clip at Playhead"), self.delete_clip_at_playhead)
        edit_menu.addAction(tr("Add Track"), self.add_track)

        options_menu = bar.addMenu(tr("Options"))
        options_menu.addAction(tr("Preferences…"), self.open_preferences)
        options_menu.addAction(tr("MP3 Bitrate…"), self._choose_bitrate)
        options_menu.addAction(tr("Capture Noise Print @ Playhead"), self.capture_noise_sample)
        options_menu.addAction(tr("Set Reference (Match EQ)…"), self._choose_reference)
        options_menu.addAction(tr("Use Picture Lock as Reference"), self.use_picture_lock_reference)

        view_menu = bar.addMenu(tr("View"))
        view_menu.addAction(tr("Zoom In"), lambda: self.arrange_view.set_zoom(1))
        view_menu.addAction(tr("Zoom Out"), lambda: self.arrange_view.set_zoom(-1))
        follow = view_menu.addAction(tr("Follow Playhead"))
        follow.setCheckable(True)
        follow.setChecked(True)
        follow.toggled.connect(lambda on: setattr(self.arrange_view, "follow_playhead", on))
        view_menu.addAction(tr("Quick Tour…"), self.show_quick_tour)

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
            "nudge_left": lambda: self.nudge_clip(-1),
            "nudge_right": lambda: self.nudge_clip(1),
            "frame_back": lambda: self.step_frames(-1),
            "frame_forward": lambda: self.step_frames(1),
            "second_back": lambda: self.step_seconds(-1.0),
            "second_forward": lambda: self.step_seconds(1.0),
            "prev_line": lambda: self.step_cue(-1),
            "next_line": lambda: self.step_cue(1),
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

    def _on_preset_chosen(self, key: str) -> None:
        if key and key != self._current_preset:
            self.apply_preset(key)
            self._mark_dirty()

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
        if for_export:
            plugins_for = lambda track: [  # noqa: E731
                lp for lp in (self.plugins.fresh(slot) for slot in track.plugins if slot.enabled) if lp is not None
            ]
        else:
            plugins_for = lambda track: [  # noqa: E731
                lp for lp in (self.plugins.live(slot) for slot in track.plugins if slot.enabled) if lp is not None
            ]
        snap = snapshot_timeline(
            self.timeline,
            lambda tid: self._chain_params_for(tid, opts),
            bypass=self.recorder.bypass_processing,
            for_export=for_export,
            plugins_for=plugins_for if pedalboard_available() else None,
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
        self._update_input_monitor()
        if self.engine.is_playing and not self.engine.is_recording:
            try:
                self.engine.update_snapshot(self._build_snapshot())
            except Exception as exc:
                self._set_status(tr("Processing update failed: {exc}", exc=exc))

    # ================================================================== input monitoring
    def _monitor_track(self):
        armed = [t for t in self.timeline.tracks.values() if t.armed and not t.is_guide]
        if not armed:
            return None
        if self._record_track_id is not None and self._record_track_id in self.timeline.tracks:
            return self.timeline.tracks[self._record_track_id]
        sel = self._selected_track()
        return sel if sel in armed else armed[0]

    def _monitor_plugin(self, slot):
        """A separate instance per insert for the audio callback (never shared with the render thread)."""
        state = self.plugins.capture(slot)
        cached = self._monitor_plugins.get(slot.uid)
        if cached is not None and cached[0] == state:
            return cached[1]
        lp = self.plugins.fresh(slot)
        if lp is not None:
            self._monitor_plugins[slot.uid] = (state, lp)
        return lp

    def _update_input_monitor(self) -> None:
        mode = self.settings.get_option("audio", "input_monitor", MONITOR_OFF) or MONITOR_OFF
        track = self._monitor_track()
        if track is None or mode == MONITOR_OFF:
            self.engine.set_input_monitor(MONITOR_OFF)
            self.process_panel.set_input_monitor(mode, tr("Arm a track to hear the mic") if mode != MONITOR_OFF else "")
            return
        processor = None
        skipped = []
        if mode == MONITOR_PROCESSED:
            params = None if self.recorder.bypass_processing else self._chain_params_for(track.id)
            if params is None:
                params = ChainParams(sr=self.timeline.sample_rate, comp_ratio=1.0, limiter_ceiling_db=-0.3)
            plugins = []
            if not self.recorder.bypass_processing and pedalboard_available():
                plugins = [lp for lp in (self._monitor_plugin(sl) for sl in track.plugins if sl.enabled) if lp is not None]
            for lp in plugins:
                lp.reset()
            processor = MonitorChain(params, plugins)
            skipped = [lp.slot.name for lp in processor.skipped_plugins]
            live_uids = {sl.uid for t in self.timeline.tracks.values() for sl in t.plugins}
            for uid in list(self._monitor_plugins):
                if uid not in live_uids:
                    self._monitor_plugins.pop(uid)
        self.engine.set_input_monitor(mode, processor)
        note = tr("{name}: ~{ms:.0f} ms mic → headphones", name=track.name, ms=self.engine.monitor_latency_ms()) if self.engine.is_open else ""
        if mode == MONITOR_PROCESSED:
            note += tr(" · EQ + dynamics (denoise is heard on playback)")
        if skipped:
            note += tr(" · not in monitor (latency): {names}", names=', '.join(skipped))
        self.process_panel.set_input_monitor(mode, note)

    def _on_input_monitor_changed(self, mode: str) -> None:
        first_time = not self.settings.get_option("audio", "monitor_warned", False)
        if mode != MONITOR_OFF and first_time:
            QtWidgets.QMessageBox.information(
                self, tr("Hear mic"),
                tr("Use headphones — with speakers the mic picks up its own sound and howls.\n\n"
                "For the shortest delay choose the ASIO driver and the Lowest buffer in Options → Preferences → Audio."),
            )
            self.settings.set_option("audio", "monitor_warned", True)
        self.settings.set_option("audio", "input_monitor", mode)
        track = self._monitor_track()
        if mode != MONITOR_OFF and track is not None:
            self._ensure_stream(need_input=True)
        self._update_input_monitor()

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
            QtWidgets.QMessageBox.warning(self, tr("Audio device"), tr("{exc}\n\nCheck Options → Preferences → Audio.", exc=exc))
            return False
        self._update_device_label()
        return True

    def _update_device_label(self) -> None:
        if self.engine.monitor_mode != MONITOR_OFF or self.settings.get_option("audio", "input_monitor", MONITOR_OFF) != MONITOR_OFF:
            QtCore.QTimer.singleShot(0, self._update_input_monitor)
        if not self.engine.is_open:
            self.device_label.setText(tr("audio off"))
            return
        lin, lout = self.engine.latency_info()
        text = self.engine.device_description()
        self.device_label.setText(tr("{v0}  ·  in {v2:.0f} ms / out {v4:.0f} ms", v0=text, v2=lin * 1000, v4=lout * 1000))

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
                self._set_status(tr("Audio render error: {v1}", v1=event.split(':', 1)[-1]))
            elif event.startswith("monitor_error"):
                self._set_status(tr("Processed monitoring stopped (direct now): {v1}", v1=event.split(':', 1)[-1]))
            elif event.startswith("no_input"):
                self._set_status(tr("Microphone could not be opened — playback only"))
        if not self.engine.is_playing:
            return
        pos = self.engine.position_sec()
        shown = max(0.0, pos)
        if self._lips is not None:
            self.video_panel.set_lip(self._lips.value_at(shown))
        self._update_cue_display(shown)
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
        n_pass = self.engine.cycle_pass()
        if n_pass is not None and pos >= (self._loop_in or 0.0) and n_pass != self._cycle_status:
            self._cycle_status = n_pass
            self._set_status(tr("● Cycle recording — pass {n_pass} (every pass becomes a take) — Space to stop", n_pass=n_pass))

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
            self._set_status(tr("Paused"))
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
        self._set_status(tr("Playing"))

    def stop_playback(self) -> None:
        if self.engine.is_playing:
            self._stop_transport()
            self._set_status(tr("Stopped"))
            self._stop_pressed_once = True
            return
        # second press: back to start
        self._seek_to(0.0)
        self._set_status(tr("Stopped · at start"))

    def _stop_transport(self) -> None:
        was_recording = self.engine.is_recording
        try:
            result = self.engine.stop()
        except EngineError as exc:
            result = None
            QtWidgets.QMessageBox.critical(self, tr("Recording"), str(exc))
        self.transport.pause()
        self.transport_bar.set_playing(False)
        self.transport_bar.set_recording(False)
        self.video_panel.pause()
        self.video_panel.set_recording(False)
        self.video_panel.set_streamer(None)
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
        if self._lips is not None:
            self.video_panel.set_lip(self._lips.value_at(seconds))
        self._update_cue_display(seconds)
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
        loop = self._loop_tuple()
        if loop is not None and loop[1] - loop[0] >= 0.5:
            # loop on: cycle recording — the region repeats, every pass is a new take
            self._start_recording(loop[0], punch_out=None, cycle=loop)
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
            self._set_status(tr("Punch-in without loop region: recording until Stop (set [ and ] for auto punch-out)"))

    def _start_recording(self, start_sec: float, punch_out: Optional[float], cycle: Optional[tuple] = None) -> None:
        track_id = self._selected_track_id()
        if track_id is None:
            QtWidgets.QMessageBox.information(self, tr("Record"), tr("Add or select a track first"))
            self.transport_bar.set_recording(False)
            return
        track = self.timeline.get_track(track_id)
        if track.is_guide:
            QtWidgets.QMessageBox.information(self, tr("Record"), tr("Picture Lock is a guide track — select a voice track"))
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
                cycle=cycle,
            )
        except EngineError as exc:
            self.transport_bar.set_recording(False)
            QtWidgets.QMessageBox.warning(self, tr("Record"), str(exc))
            return
        self._record_track_id = track_id
        self._update_input_monitor()
        self.video_panel.set_recording(True)
        if self._streamers and self.video_panel.has_video():
            self.video_panel.set_streamer(cycle[0] if cycle is not None else start_sec)
        self.transport.play()
        self.transport_bar.set_recording(True)
        self.transport_bar.set_playing(True)
        self._cycle_status = None
        if cycle is not None:
            where = tr("cycle {a:.1f}–{b:.1f}s", a=cycle[0], b=cycle[1])
        elif punch_out is not None:
            where = f"{start_sec:.1f}\u2013{punch_out:.1f}s"
        else:
            where = tr("from {t:.1f}s", t=start_sec)
        self._set_status(tr("● Recording {name} {where} — Space/● to stop", name=track.name, where=where))

    def _commit_recording(self, result) -> None:
        track_id = self._record_track_id
        if track_id is None or track_id not in self.timeline.tracks:
            return
        if result.frames < int(0.05 * self.timeline.sample_rate):
            try:
                result.path.unlink(missing_ok=True)
            except OSError:
                pass
            self._set_status(tr("Recording too short — discarded"))
            return
        data = open_take(result.path)
        if result.cycle_len:
            self._commit_cycle(track_id, result, data)
            return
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
        extra = tr(" · {n} input dropouts!", n=result.overflows) if result.overflows else ""
        kind = tr("new take") if len(rec.clip.takes) > 1 else tr("clip")
        peak = float(np.max(np.abs(data))) if len(data) else 0.0
        clip_warn = tr(" · CLIPPING — lower the mic gain") if peak >= 0.989 else ""
        self._cues_mark_recorded(result.start_sec, result.start_sec + secs)
        self._set_status(tr("Recorded {secs:.1f}s ({kind}){extra}{clip_warn}", secs=secs, kind=kind, extra=extra, clip_warn=clip_warn))

    def _commit_cycle(self, track_id: int, result, data: np.ndarray) -> None:
        """Split a cycle recording into passes; each complete pass becomes a take of the loop clip."""
        from app.audio.audiofile import write_take

        sr = self.timeline.sample_rate
        length = int(result.cycle_len)
        passes = []
        for k in range(0, len(data), length):
            chunk = data[k : k + length]
            if len(chunk) >= length or len(chunk) >= max(int(0.5 * sr), length // 2):
                passes.append(np.asarray(chunk, dtype=np.float32))
        if not passes:
            self._set_status(tr("Cycle recording too short \u2014 nothing kept"))
            return
        self._undo_push()
        for chunk in passes:
            path = new_take_path(self._audio_dir(), prefix="cycle")
            write_take(path, chunk, sr)
            take_data = open_take(path)
            lufs = loudness.estimate_loudness(take_data, sr)
            self.recorder.commit(
                track_id, result.start_sec, take_data,
                source=str(path.resolve()) if len(chunk) == length else None,
                lufs=float(lufs) if np.isfinite(lufs) else None,
            )
        try:
            result.path.unlink()  # the continuous file is now split into per-pass files
        except OSError:
            pass
        self.transport.locate(result.start_sec)
        self.arrange_view.set_playhead(self.transport.position)
        self._sync_transport_time()
        self._timeline_changed()
        self._cues_mark_recorded(result.start_sec, result.start_sec + length / sr, takes=len(passes))
        extra = tr(" · {n} input dropouts!", n=result.overflows) if result.overflows else ""
        self._set_status(tr("Cycle recording: {v1} pass(es) → takes (click the lanes to choose){extra}", v1=len(passes), extra=extra))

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
        self._refresh_plugin_list()
        self._set_status(tr("Track: {name}", name=track.name))

    # ================================================================== volume
    def _on_volume_changed(self, track_id: int, db: float) -> None:
        self._mark_dirty()
        self._params_timer.start()

    def _on_volume_committed(self, track_id: int, old_db: float, new_db: float) -> None:
        track = self.timeline.tracks.get(track_id)
        if track is None:
            return
        track.volume_db = old_db
        self._undo_push()
        track.volume_db = new_db
        self._set_status(tr("{name}: {new_db:+.1f} dB", name=track.name, new_db=new_db))

    # ================================================================== plug-ins
    def _selected_track(self):
        tid = self._selected_track_id()
        return self.timeline.tracks.get(tid) if tid is not None else None

    def _refresh_plugin_list(self) -> None:
        track = self._selected_track()
        rows = []
        if track is not None:
            for slot in track.plugins:
                rows.append((slot.name or Path(slot.path).stem, slot.enabled, self.plugins.error(slot)))
        self.process_panel.set_plugins(rows)

    def _plugins_changed(self, *, undo_done: bool = True) -> None:
        live = {slot.uid for t in self.timeline.tracks.values() for slot in t.plugins}
        self.plugins.retain_only(live)
        self._refresh_plugin_list()
        self._mark_dirty()
        self._push_snapshot()

    def _scan_plugins(self) -> list:
        extra = [Path(d) for d in (self.settings.get_option("plugins", "extra_dirs", []) or [])]
        return find_vst3(default_plugin_dirs() + extra)

    def add_plugin(self) -> None:
        track = self._selected_track()
        if track is None:
            return
        if not pedalboard_available():
            QtWidgets.QMessageBox.information(
                self, tr("Plug-ins"), tr("VST3 hosting needs the 'pedalboard' package:\n\npip install pedalboard")
            )
            return
        menu = QtWidgets.QMenu(self)
        found = self._scan_plugins()
        for path in found:
            act = menu.addAction(path.stem)
            act.setData(str(path))
        if found:
            menu.addSeparator()
        browse = menu.addAction(tr("Browse for a .vst3 file\u2026"))
        chosen = menu.exec(QtGui.QCursor.pos())
        if chosen is None:
            return
        if chosen is browse:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, tr("VST3 plug-in"), "", tr("VST3 plug-ins") + " (*.vst3)")
            if not path:
                return
        else:
            path = chosen.data()
        sub = None
        try:
            names = plugin_names(path)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, tr("Plug-ins"), tr("Could not load {name}:\n{exc}", name=Path(path).name, exc=exc))
            return
        if len(names) > 1:
            sub, ok = QtWidgets.QInputDialog.getItem(self, tr("Plug-in"), tr("This file contains several plug-ins:"), names, 0, False)
            if not ok:
                return
        slot = PluginSlot(path=str(path), name=sub or (names[0] if names else Path(path).stem), plugin_name=sub)
        if self.plugins.live(slot) is None:
            QtWidgets.QMessageBox.warning(self, tr("Plug-ins"), tr("Could not load {name}:\n{v3}", name=slot.name, v3=self.plugins.error(slot)))
            self.plugins.forget(slot.uid)
            return
        self._undo_push()
        track.plugins.append(slot)
        self._plugins_changed()
        self.process_panel.select_plugin_row(len(track.plugins) - 1)
        lat = self.plugins.live(slot).latency
        self._set_status(tr("Inserted {name} on {name2}", name=slot.name, name2=track.name) + (tr(" (latency {lat} samples, compensated)", lat=lat) if lat else ""))

    def edit_plugin(self, index: int) -> None:
        track = self._selected_track()
        if track is None or not (0 <= index < len(track.plugins)):
            return
        slot = track.plugins[index]
        if self.plugins.editor_open:
            self._set_status(tr("Close the open plug-in window first"))
            return
        try:
            self._set_status(tr("{name} editor open — close its window to return", name=slot.name))
            self.plugins.show_editor(slot)  # nested message loop; the app keeps running
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, tr("Plug-ins"), tr("Could not open {name}:\n{exc}", name=slot.name, exc=exc))
            return
        self._mark_dirty()
        self._set_status(tr("{name} settings kept", name=slot.name))
        if self._close_after_editor:
            QtCore.QTimer.singleShot(0, self.close)

    def remove_plugin(self, index: int) -> None:
        track = self._selected_track()
        if track is None or not (0 <= index < len(track.plugins)):
            return
        self.plugins.capture(track.plugins[index])
        self._undo_push()
        slot = track.plugins.pop(index)
        self._plugins_changed()
        self._set_status(tr("Removed {name}", name=slot.name))

    def move_plugin(self, index: int, delta: int) -> None:
        track = self._selected_track()
        if track is None:
            return
        j = index + delta
        if not (0 <= index < len(track.plugins) and 0 <= j < len(track.plugins)):
            return
        self._undo_push()
        track.plugins[index], track.plugins[j] = track.plugins[j], track.plugins[index]
        self._plugins_changed()
        self.process_panel.select_plugin_row(j)

    def toggle_plugin(self, index: int, enabled: bool) -> None:
        track = self._selected_track()
        if track is None or not (0 <= index < len(track.plugins)):
            return
        track.plugins[index].enabled = enabled
        self._plugins_changed()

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
        self._update_input_monitor()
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
        name, ok = QtWidgets.QInputDialog.getText(self, tr("Add track"), tr("Track name:"), text=tr("Voice {v1}", v1=len(self.timeline.tracks) + 1))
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
            self._refresh_plugin_list()
            self._set_status(tr("Undo"))

    def redo(self) -> None:
        if self._undo.redo(self.timeline):
            self._timeline_changed()
            self._refresh_plugin_list()
            self._set_status(tr("Redo"))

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
            self._set_status(tr("Active take #{take_id}", take_id=take_id))

    def cycle_take_lane(self) -> None:
        track_id = self._selected_track_id()
        if track_id is None:
            return
        clip, _ = self._clip_at_playhead(track_id)
        if clip is None or len(clip.takes) < 2:
            self._set_status(tr("Single take only"))
            return
        self._undo_push()
        take_id = self.timeline.cycle_active_take(clip.id)
        self._timeline_changed()
        self._set_status(tr("Active take #{take_id}", take_id=take_id))

    def blade_at_cursor(self) -> None:
        track_id = self._selected_track_id()
        if track_id is None:
            return
        clip, _ = self._clip_at_playhead(track_id, fallback_first=False)
        position = self.transport.position
        if clip is None or not (clip.start < position < clip.end):
            self._set_status(tr("Blade: put the playhead inside a clip on the selected track"))
            return
        self._undo_push()
        self.timeline.blade(clip.id, position)
        self._timeline_changed()
        self._set_status(tr("Split at {position:.2f}s", position=position))

    def delete_clip_at_playhead(self) -> None:
        track_id = self._selected_track_id()
        if track_id is None:
            return
        clip, _ = self._clip_at_playhead(track_id, fallback_first=False)
        if clip is None:
            self._set_status(tr("No clip at playhead on the selected track"))
            return
        self._undo_push()
        self.timeline.remove_clip(clip.id)
        self._timeline_changed()
        self._set_status(tr("Clip deleted (Ctrl+Z to undo)"))

    def add_marker_at_cursor(self) -> None:
        marker = self.timeline.add_marker(self.transport.position, f"M{len(self.timeline.markers) + 1}")
        self._timeline_changed()
        self._set_status(tr("Marker {name} @ {position:.1f}s", name=marker.name, position=marker.position))

    # ================================================================== loop
    def set_loop_in(self) -> None:
        self._loop_in = self.transport.position
        if self._loop_out is not None and self._loop_out <= self._loop_in:
            self._loop_out = None
        self._update_loop_ui()
        self._set_status(tr("Loop in @ {loop_in:.1f}s", loop_in=self._loop_in))

    def set_loop_out(self) -> None:
        self._loop_out = self.transport.position
        if self._loop_in is not None and self._loop_out <= self._loop_in:
            self._loop_in, self._loop_out = self._loop_out, self._loop_in
        self._update_loop_ui()
        self._set_status(tr("Loop out @ {loop_out:.1f}s", loop_out=self._loop_out))

    def toggle_loop_hotkey(self) -> None:
        self.transport_bar.btn_loop.toggle()
        self.toggle_loop()

    def toggle_loop(self) -> None:
        if self._loop_in is None or self._loop_out is None:
            QtWidgets.QMessageBox.information(self, tr("Loop"), tr("Set loop in ([) and loop out (]) first"))
            self.transport_bar.btn_loop.setChecked(False)
            return
        self._loop_enabled = self.transport_bar.btn_loop.isChecked()
        self._update_loop_ui()
        if self.engine.is_playing and not self.engine.is_recording:
            self.engine.set_loop(self._loop_tuple())
        self._set_status(tr("Loop on") if self._loop_enabled else tr("Loop off"))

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
            QtWidgets.QMessageBox.information(self, tr("Noise print"), tr("Select a track with audio first"))
            return
        clip, offset = self._clip_at_playhead(track_id, fallback_first=False)
        take = clip.active_take() if clip else None
        if take is None or not take.has_audio():
            QtWidgets.QMessageBox.information(self, tr("Noise print"), tr("Put the playhead on a noise-only moment of a clip"))
            return
        sr = self.timeline.sample_rate
        center = int(offset * sr)
        half = int(0.25 * sr)
        segment = np.asarray(take.data[max(0, center - half) : min(len(take.data), center + half)])
        if len(segment) < sr // 20:
            QtWidgets.QMessageBox.warning(self, tr("Noise print"), tr("Too little audio at playhead — need ~0.05 s of noise"))
            return
        try:
            profile = NoiseProfile.capture(segment, sr)
        except ValueError as exc:
            QtWidgets.QMessageBox.warning(self, tr("Noise print"), str(exc))
            return
        self._noise_profile = profile
        self.settings.set_option("processing", "noise_profile", profile.to_dict())
        self.process_panel.set_noise_profile_status(profile.duration_sec)
        self._push_snapshot()
        self._set_status(tr("Noise profile captured ({duration_sec:.2f}s)", duration_sec=profile.duration_sec))

    def _ensure_picture_track(self):
        for track in self.timeline.tracks.values():
            if track.is_guide:
                return track
        return self.timeline.add_track(tr("Picture Lock"), TRACK_COLORS[2], kind=TRACK_GUIDE)

    def use_picture_lock_reference(self) -> None:
        track = next((t for t in self.timeline.tracks.values() if t.is_guide), None)
        clip = track.clips[0] if track and track.clips else None
        take = clip.active_take() if clip else None
        if take is None or not take.has_audio():
            QtWidgets.QMessageBox.information(self, tr("Match EQ"), tr("Import video first (Picture Lock track)"))
            return
        if take.source and Path(take.source).exists():
            ref_path = Path(take.source)
        else:
            from app.audio.engine import write_wav_mono

            ref_path = self._audio_dir() / "picture_lock_ref.wav"
            write_wav_mono(ref_path, take.data, self.timeline.sample_rate)
        self.settings.set_option("processing", "reference_file", str(ref_path))
        self._push_snapshot()
        self._set_status(tr("Match EQ reference: Picture Lock ({v1:.1f}s)", v1=len(take.data) / self.timeline.sample_rate))

    def isolate_take_offline(self) -> None:
        track_id = self._selected_track_id()
        if track_id is None:
            return
        clip, _ = self._clip_at_playhead(track_id, fallback_first=False)
        take = clip.active_take() if clip else None
        if clip is None or take is None or not take.has_audio():
            QtWidgets.QMessageBox.information(self, tr("Isolate"), tr("Put the playhead on a clip of the selected track"))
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
            self._set_status(tr("Isolated take added (previous take kept in lanes)"))

        label = "Demucs" if use_ml else "HPSS"
        self._run_task(tr("Isolating voice ({label})…", label=label), work, done, determinate=False)

    # ================================================================== import / export
    def import_audio(self) -> None:
        track_id = self._selected_track_id()
        if track_id is None or self.timeline.get_track(track_id).is_guide:
            QtWidgets.QMessageBox.information(self, tr("Import"), tr("Select a voice track first"))
            return
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, tr("Import audio"), filter=AUDIO_IMPORT_FILTER)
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
            self._set_status(tr("Imported {name} ({duration:.1f}s)", name=Path(path).name, duration=duration))

        self._run_task(tr("Importing {name}…", name=Path(path).name), work, done, determinate=False)

    def import_video(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, tr("Import video (ADR)"), filter=VIDEO_IMPORT_FILTER)
        if not path:
            return
        video_path = Path(path)
        sr = self.timeline.sample_rate
        audio_dir = self._audio_dir()

        use_proxy = bool(self.settings.get_option("video", "use_proxy", True))
        proxy_h = int(self.settings.get_option("video", "proxy_height", 540) or 540)
        proxy_dir = self._proxy_dir()

        def work(progress, cancelled):
            data_sr = self.video_session.load(video_path, audio_dir, sr)
            try:
                from app.lipsync.mouth import probe_video

                self._video_fps = probe_video(video_path)[2]
            except Exception:
                self._video_fps = 25.0
            proxy = None
            if use_proxy:
                try:
                    proxy = make_proxy(video_path, proxy_dir, proxy_h, progress=progress, cancelled=cancelled)
                except InterruptedError:
                    raise
                except Exception:
                    proxy = None  # play the original instead
            return data_sr, proxy

        def done(result):
            (data, _sr), proxy = result
            self.video_panel.load(proxy or video_path)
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
            self._apply_video_fps()
            self._timeline_changed()
            self._set_status(tr("Video loaded: {name} ({duration:.1f}s, {video_fps:g} fps)", name=video_path.name, duration=duration, video_fps=self._video_fps))
            self._set_lips(None)
            from app.lipsync import mouth

            if mouth.available():
                QtCore.QTimer.singleShot(0, self.analyse_lips)

        label = tr("Extracting audio and building a video proxy") if use_proxy else tr("Extracting audio")
        self._run_task(f"{label} \u2014 {video_path.name}\u2026", work, done, determinate=use_proxy)

    def export_audio(self) -> None:
        if self.engine.is_playing:
            self._stop_transport()
        voice = [t for t in self.timeline.audible_tracks() if not t.is_guide and t.clips]
        if not voice:
            QtWidgets.QMessageBox.warning(self, tr("Export"), tr("Nothing to export (voice tracks are empty or muted)"))
            return
        content = (min(c.start for t in voice for c in t.clips), max(c.end for t in voice for c in t.clips))
        dlg = ExportDialog(
            self,
            content=content,
            loop=self._loop_tuple(),
            markers=[(m.position, m.name) for m in self.timeline.markers.values()],
            default_dir=Path(self.settings.get_option("export", "last_dir", "") or (self.project_path.parent if self.project_path else Path.home())),
            default_name=self.project_path.stem if self.project_path else tr("VOX export"),
            last_target=float(self.settings.get_option("export", "target_lufs", -23.0) or -23.0),
            last_format=self.settings.get_option("export", "format", "wav") or "wav",
        )
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted or dlg.plan is None:
            return
        plan = dlg.plan
        self.settings.set_option("export", "target_lufs", plan.target_lufs)
        self.settings.set_option("export", "format", plan.fmt)
        self.settings.set_option("export", "last_dir", str(plan.jobs[0].path.parent))
        snapshot = self._build_snapshot(for_export=True)  # fresh plug-in instances, loaded on this thread
        for tv in snapshot.tracks:
            if tv.is_guide:
                tv.audible = False  # the picture's own audio is never part of the export
        sr = snapshot.sr
        bitrate = self.settings.get_option("audio", "mp3_bitrate", 192)
        tp_limit = -3.5 if abs(plan.target_lufs + 20.0) < 0.01 else loudness.TRUE_PEAK_LIMIT  # ACX: peaks <= -3 dB
        jobs = plan.jobs

        def work(progress, cancelled):
            results = []
            for i, job in enumerate(jobs):
                job.path.parent.mkdir(parents=True, exist_ok=True)
                base = i / len(jobs)
                span = 1.0 / len(jobs)
                mix = render_offline(
                    snapshot, int(job.start * sr), int(job.end * sr),
                    progress=lambda f, b=base, w=span: progress(b + f * w * 0.9), cancelled=cancelled,
                )
                results.append(
                    self.exporter.export(
                        mix, sr, job.path, plan.fmt, mp3_bitrate=bitrate,
                        target_lufs=plan.target_lufs, true_peak_limit=tp_limit,
                    )
                )
            progress(1.0)
            return results

        def done(results):
            if len(results) == 1:
                r = results[0].report
                text = (
                    tr("Saved to {path}\n\nLoudness: {lufs:.1f} LUFS (target {target:.0f})\nTrue peak: {tp:.1f} dBTP\n"
                       "LRA: {lra:.1f} LU", path=results[0].path, lufs=r.integrated_lufs, target=r.target_lufs,
                       tp=r.true_peak, lra=r.loudness_range)
                )
            else:
                lines = [f"{res.path.name}: {res.report.integrated_lufs:.1f} LUFS, {res.report.true_peak:.1f} dBTP" for res in results]
                text = tr("{n} files in {folder}", n=len(results), folder=results[0].path.parent) + "\n\n" + "\n".join(lines[:12])
            QtWidgets.QMessageBox.information(self, tr("Export complete"), text)

        self._run_task(tr("Exporting {v1} file(s)…", v1=len(jobs)), work, done, determinate=True)

    def _run_task(self, label: str, fn: Callable, on_done: Callable, *, determinate: bool) -> None:
        dlg = QtWidgets.QProgressDialog(label, tr("Cancel"), 0, 1000 if determinate else 0, self)
        dlg.setWindowTitle(tr("VOX"))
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
                QtWidgets.QMessageBox.critical(self, tr("VOX"), msg)
            else:
                self._set_status(tr("Cancelled"))

        def succeeded(result) -> None:
            finish()
            try:
                on_done(result)
            except Exception as exc:
                QtWidgets.QMessageBox.critical(self, tr("VOX"), str(exc))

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
                QtWidgets.QMessageBox.warning(self, tr("Project"), tr("Could not load {name}: {exc}", name=self.project_path.name, exc=exc))

    def _offer_autosave_recovery(self) -> None:
        if not self.autosaves:
            return
        latest = self.autosaves.newer_than_project()
        if latest is None:
            return
        answer = QtWidgets.QMessageBox.question(
            self,
            tr("Restore autosave"),
            tr("An autosave is newer than the saved project:\n{name}\n\nRestore it?", name=latest.name),
        )
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        db = ProjectDatabase(latest)
        try:
            self._load_timeline(db, base_dir=self.project_path.parent)
        finally:
            db.close()
        self._mark_dirty()
        self._set_status(tr("Restored {name} — save to keep it", name=latest.name))

    def _load_timeline(self, db: ProjectDatabase, base_dir: Optional[Path] = None) -> None:
        self.timeline = db.load_timeline(base_dir=base_dir)
        self._rebind_timeline()
        self._load_cues(db)
        self._restore_video_from_project(db)
        if db.missing_files:
            QtWidgets.QMessageBox.warning(
                self, tr("Missing audio"),
                tr("{v0} take file(s) not found (silence used instead):\n", v0=len(db.missing_files)) + "\n".join(db.missing_files[:5]),
            )
        self._set_status(tr("Opened {v1}", v1=self.project_path.name if self.project_path else ''))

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
            video = Path(path_str)
            shown = video
            if self.settings.get_option("video", "use_proxy", True):
                h = int(self.settings.get_option("video", "proxy_height", 540) or 540)
                shown = existing_proxy(video, self._proxy_dir(), h) or video
            self.video_panel.load(shown)
            self.video_panel.set_muted(True)
            self.video_session.video_path = video
            try:
                from app.lipsync.mouth import MouthTrack, cached_path, probe_video

                self._video_fps = probe_video(video)[2]
                cached = cached_path(video, self._proxy_dir())
                self._set_lips(MouthTrack.load(cached) if cached else None)
            except Exception:
                self._set_lips(None)
            self._apply_video_fps()

    # ================================================================== lip sync
    def _apply_video_fps(self) -> None:
        self.transport_bar.set_fps(self._video_fps)
        self.arrange_view.set_fps(self._video_fps)
        self.video_panel.set_fps(self._video_fps)

    def _set_lips(self, track) -> None:
        self._lips = track
        self.arrange_view.set_lips(track)
        self.video_panel.set_lip(track.value_at(self.transport.position) if track is not None else None)
        if track is None:
            self.sync_panel.set_lips_status(tr("Not analysed yet") if self.video_session.video_path else tr("Import the picture first"), False)
        else:
            face = float(track.face.mean()) * 100 if len(track.face) else 0.0
            self.sync_panel.set_lips_status(
                f"{len(track.openness)} frames at {track.fps:g} fps · face found in {face:.0f}% · "
                f"{len(track.closures())} lip closures", True,
            )

    def analyse_lips(self) -> None:
        from app.lipsync import mouth

        video = self.video_session.video_path
        if not video or not Path(video).exists():
            QtWidgets.QMessageBox.information(self, tr("Lips"), tr("Import the picture first (Picture panel → Import video)."))
            return
        if not mouth.available():
            QtWidgets.QMessageBox.warning(self, tr("Lips"), tr("Lip reading needs the 'mediapipe' package and its face model."))
            return
        h = int(self.settings.get_option("video", "proxy_height", 540) or 540)
        source = existing_proxy(Path(video), self._proxy_dir(), h) or Path(video)  # the proxy decodes much faster
        cache_dir = self._proxy_dir()

        def work(progress, cancelled):
            track = mouth.analyze_video(source, progress=progress, cancelled=cancelled)
            cache_dir.mkdir(parents=True, exist_ok=True)
            st = Path(video).stat()
            track.save(cache_dir / f"{Path(video).stem}_lips_{st.st_size}_{int(st.st_mtime)}.npz")
            return track

        def done(track):
            self._set_lips(track)
            self._set_status(tr("Lips read — pink lane = mouth opening, white ticks = lips closing"))

        self._run_task(tr("Reading lips from the picture…"), work, done, determinate=True)

    def _guide_audio(self, start: float, end: float) -> np.ndarray:
        """The guide (Picture Lock) track's audio over [start, end)."""
        sr = self.timeline.sample_rate
        n = max(0, int(round((end - start) * sr)))
        out = np.zeros(n, dtype=np.float32)
        s0 = int(round(start * sr))
        for track in self.timeline.tracks.values():
            if not track.is_guide:
                continue
            for clip in track.clips:
                take = clip.active_take()
                if take is None or not take.has_audio():
                    continue
                c0 = int(round(clip.start * sr))
                a, b = max(s0, c0), min(s0 + n, c0 + len(take.data))
                if b > a:
                    out[a - s0 : b - s0] += np.asarray(take.data[a - c0 : b - c0], dtype=np.float32)
        return out

    def _lips_activity(self, start: float, n_frames: int) -> Optional[np.ndarray]:
        """Lip movement at 100 Hz from *start* (0..1): openness inside speaking spans."""
        if self._lips is None:
            return None
        tr = self._lips
        t = start + np.arange(n_frames) / 100.0
        idx = np.clip(t * tr.fps, 0, len(tr.openness) - 1)
        speak = tr.speaking().astype(np.float32)
        sp = np.interp(idx, np.arange(len(speak)), speak)
        op = np.interp(idx, np.arange(len(tr.openness)), tr.openness)
        return (sp * np.clip(op * 1.5, 0.35, 1.0)).astype(np.float32)

    def _line_at_playhead(self):
        track_id = self._selected_track_id()
        if track_id is None:
            return None, None, None
        track = self.timeline.get_track(track_id)
        if track.is_guide:
            QtWidgets.QMessageBox.information(self, tr("Sync"), tr("Select the dub track (not the guide)."))
            return None, None, None
        clip, _ = self._clip_at_playhead(track_id, fallback_first=False)
        take = clip.active_take() if clip else None
        if clip is None or take is None or not take.has_audio():
            QtWidgets.QMessageBox.information(self, tr("Sync"), tr("Put the playhead on a clip of the dub track."))
            return None, None, None
        return track, clip, take

    def align_clip(self, mode: str, reference: str, strength: float) -> None:
        from app.lipsync.align import activity, align_to_guide, fit_to_activity

        track, clip, take = self._line_at_playhead()
        if clip is None:
            return
        sr = self.timeline.sample_rate
        guide = self._guide_audio(clip.start, clip.end)
        has_voice = len(guide) > 0 and float(np.sqrt(np.mean(guide.astype(np.float64) ** 2))) > 1e-4
        dub = np.asarray(take.data, dtype=np.float32)
        if mode == MODE_SAME:
            if not has_voice:
                QtWidgets.QMessageBox.information(
                    self, tr("Align"),
                    tr("Word-by-word alignment needs the original voice on the guide track, but it is silent here.\n\n"
                    "Use “Other language” and follow the lips instead."),
                )
                return
        else:
            n_frames = int(len(guide) / sr * 100)
            lips = self._lips_activity(clip.start, n_frames)
            voice = activity(guide, sr)[:n_frames] if has_voice else None
            if reference == REF_LIPS and lips is None or reference != REF_LIPS and voice is None and lips is None:
                QtWidgets.QMessageBox.information(
                    self, tr("Align"),
                    tr("Nothing to follow: the guide track is silent and the lips have not been read yet.\n"
                    "Sync tab → Read lips from the picture."),
                )
                return
            if reference == REF_LIPS or voice is None:
                ref_env = lips
            elif reference == REF_VOICE or lips is None:
                ref_env = voice
            else:
                m = min(len(voice), len(lips))
                ref_env = np.maximum(voice[:m], 0.8 * lips[:m])

        def work(progress, cancelled):
            if mode == MODE_SAME:
                return align_to_guide(dub, guide, sr, strength=strength, progress=progress)
            return fit_to_activity(dub, sr, ref_env, strength=strength, progress=progress)

        def done(result):
            y, rep_ = result
            self._undo_push()
            new = np.asarray(y, dtype=np.float32)
            self.timeline.add_take(clip, data=new, start=0.0, end=len(new) / sr, active=True)
            self.arrange_view.set_sync_marks(clip.id, None)
            self._timeline_changed()
            self._set_status(
                tr("Aligned: moved up to {max_shift_ms:.0f} ms (avg {mean_shift_ms:.0f}), tempo {min_rate:.2f}–{max_rate:.2f}x — new take, original kept", max_shift_ms=rep_.max_shift_ms, mean_shift_ms=rep_.mean_shift_ms, min_rate=rep_.min_rate, max_rate=rep_.max_rate)
            )
            QtCore.QTimer.singleShot(0, self.check_sync)

        what = tr("word by word") if mode == MODE_SAME else tr("to the picture")
        self._run_task(tr("Aligning the take {what}…", what=what), work, done, determinate=True)

    def check_sync(self) -> None:
        from app.lipsync.sync import ENV_RATE, measure_sync

        track, clip, take = self._line_at_playhead()
        if clip is None:
            return
        sr = self.timeline.sample_rate
        dub = np.asarray(take.data, dtype=np.float32)
        guide = self._guide_audio(clip.start, clip.start + len(dub) / sr)
        has_voice = float(np.sqrt(np.mean(guide.astype(np.float64) ** 2))) > 1e-4 if len(guide) else False
        fps = self._video_fps
        if has_voice:
            phrases = measure_sync(dub, guide, sr, fps=fps)
            against = tr("the original voice")
        elif self._lips is not None:
            n = int(len(dub) / sr * ENV_RATE)
            env = self._lips.envelope(ENV_RATE, n, start=clip.start)
            phrases = measure_sync(dub, np.zeros(0, np.float32), sr, fps=fps, reference_env=env)
            against = tr("the lips on screen")
        else:
            QtWidgets.QMessageBox.information(self, tr("Sync check"), tr("No reference: the guide track is silent and the lips have not been read yet."))
            return
        from app.ui.transport_bar import timecode

        marks, rows = [], []
        for ph in phrases:
            a, b = clip.start + ph.start, clip.start + ph.end
            marks.append((a, b, ph.grade, ph.offset_ms))
            rows.append((a, ph.offset_ms, ph.frames, ph.grade, timecode(a, fps)))
        self.arrange_view.set_sync_marks(clip.id, marks)
        self.sync_panel.set_phrases(rows, fps)
        self.inspector.setCurrentWidget(self.sync_panel)
        good = sum(1 for p in phrases if p.grade == "good")
        self._set_status(tr("Sync vs {against}: {good}/{v5} phrases within a frame", against=against, good=good, v5=len(phrases)))

    def nudge_clip(self, frames: int) -> None:
        track_id = self._selected_track_id()
        if track_id is None:
            return
        clip, _ = self._clip_at_playhead(track_id, fallback_first=False)
        if clip is None:
            self._set_status(tr("Nudge: put the playhead on a clip of the selected track"))
            return
        dt = frames / max(1.0, self._video_fps)
        if clip.start + dt < 0:
            dt = -clip.start
        self._undo_push()
        clip.start += dt
        clip.end += dt
        self.arrange_view.set_sync_marks(clip.id, None)
        self._timeline_changed()
        self._set_status(tr("Clip moved {frames:+d} frame{v3} ({v5:+.0f} ms)", frames=frames, v3='s' if abs(frames) != 1 else '', v5=dt * 1000))

    def _proxy_dir(self) -> Path:
        if self.project_path:
            return self.project_path.parent / f"{self.project_path.stem}_proxy"
        return Path.cwd() / "VOX_proxy"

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
            self._set_status(tr("Autosave failed: {exc}", exc=exc))

    def new_project(self) -> None:
        if not self._confirm_discard():
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, tr("New project — choose a name and folder"), str(self._default_projects_dir() / (tr("Untitled") + ".voxproj")),
            tr("VOX project") + " (*.voxproj)",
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
        voice = self.timeline.add_track(tr("Dialog") if self.mode == "adr" else tr("Voice"), TRACK_COLORS[0])
        voice.monitor_processed = True
        self._rebind_timeline()
        self._set_cues(CueList(), dirty=False)
        self.save_project()
        self._set_status(tr("New project"))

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

    def open_project(self, path: Optional[Path] = None) -> None:
        if not self._confirm_discard():
            return
        if not path:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, tr("Open project"), str(self._default_projects_dir()), tr("VOX project") + " (*.voxproj)"
            )
            if not path:
                return
        self._switch_project(Path(path))
        self.video_session.clear()
        self.video_panel.clear()
        self._load_project_if_exists()
        self._offer_autosave_recovery()
        session = self.saved_session()
        if session:
            self.restore_session(session)
            self._dirty = False
            self._update_title()
        remember_project(self.settings, Path(path))

    def saved_session(self) -> Optional[dict]:
        if self.database and self.project_path and self.project_path.exists():
            value = self.database.load_setting("session")
            return value if isinstance(value, dict) else None
        return None

    def restore_session(self, session: dict) -> None:
        """Workflow, preset and every knob as they were saved with the project."""
        self.apply_workflow(session.get("mode", self.mode))
        self.apply_preset(session.get("preset", self._current_preset))
        panel = session.get("panel")
        if isinstance(panel, dict):
            self.process_panel.import_state(panel)
        elif "magic" in session:
            self.process_panel.set_magic_mode(bool(session["magic"]))

    def save_project(self, show_message: bool = True, *, collect: bool = False) -> bool:
        if not self.database or not self.project_path:
            return False
        if self.engine.is_recording:
            self._set_status(tr("Stop recording before saving"))
            return False
        try:
            for track in self.timeline.tracks.values():
                self.plugins.capture_all(track.plugins)
            self.database.save_timeline(self.timeline, audio_dir_for(self.project_path), collect=collect)
            self._persist_video_path()
            self._save_cues()
            self.database.save_setting(
                "session",
                {"mode": self.mode, "preset": self._current_preset, "panel": self.process_panel.export_state()},
            )
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, tr("Save failed"), str(exc))
            return False
        self._dirty = False
        self._update_title()
        remember_project(self.settings, self.project_path)
        if show_message:
            self._set_status(tr("Saved {name}", name=self.project_path.name))
        return True

    def save_project_as(self) -> None:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, tr("Save project as"), str(self._default_projects_dir()), tr("VOX project") + " (*.voxproj)"
        )
        if not path:
            return
        if not path.endswith(".voxproj"):
            path += ".voxproj"
        self._switch_project(Path(path))
        # self-contained copy: takes that live in the old project's folder are copied along
        if self.save_project(show_message=False, collect=True):
            self._set_status(tr("Saved as {name} (audio copied to {stem}_audio)", name=Path(path).name, stem=Path(path).stem))

    def _fill_recent_menu(self) -> None:
        self.recent_menu.clear()
        paths = [p for p in recent_projects(self.settings) if p != self.project_path]
        if not paths:
            self.recent_menu.addAction(tr("(none)")).setEnabled(False)
        for p in paths:
            self.recent_menu.addAction(p.stem, lambda path=p: self.open_project(path))

    def clean_unused_audio(self) -> None:
        if not self.project_path:
            return
        if self._dirty and not self.save_project(show_message=False):
            return
        audio_dir = audio_dir_for(self.project_path)
        files = unused_audio_files(self.timeline, audio_dir)
        if not files:
            QtWidgets.QMessageBox.information(self, tr("Clean up"), tr("No unused audio files."))
            return
        size_mb = sum(f.stat().st_size for f in files) / 1e6
        answer = QtWidgets.QMessageBox.question(
            self,
            tr("Clean up unused audio"),
            tr("{v0} file(s), {size_mb:.1f} MB in {name} are not used by the project (discarded takes, earlier recordings).\n\nDelete them? Undo history and older autosaves will no longer be able to bring those takes back.", v0=len(files), size_mb=size_mb, name=audio_dir.name),
        )
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        removed = failed = 0
        for f in files:
            try:
                f.unlink()
                removed += 1
            except OSError:
                failed += 1  # still memory-mapped by an undo step: kept
        self._set_status(tr("Removed {removed} unused file(s)", removed=removed) + (tr(", {failed} still in use", failed=failed) if failed else ""))

    def _confirm_discard(self) -> bool:
        if not self._dirty:
            return True
        answer = QtWidgets.QMessageBox.question(
            self,
            tr("Unsaved changes"),
            tr("Save changes to the current project?"),
            QtWidgets.QMessageBox.StandardButton.Save
            | QtWidgets.QMessageBox.StandardButton.Discard
            | QtWidgets.QMessageBox.StandardButton.Cancel,
        )
        if answer == QtWidgets.QMessageBox.StandardButton.Save:
            return self.save_project()
        return answer == QtWidgets.QMessageBox.StandardButton.Discard

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802
        if self.plugins.editor_open:
            # a plug-in window runs a nested loop: close it first, then close for real
            self._close_after_editor = True
            self.plugins.close_editor()
            event.ignore()
            return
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
                QtWidgets.QMessageBox.warning(self, tr("Audio device"), str(exc))
            self._update_device_label()
            self._set_status(tr("Preferences saved"))

    def _choose_bitrate(self) -> None:
        bitrate, ok = QtWidgets.QInputDialog.getItem(
            self, tr("MP3 Bitrate"), tr("Select bitrate:"), ["128", "160", "192", "256", "320"], 2, editable=False
        )
        if ok:
            self.settings.set_option("audio", "mp3_bitrate", int(bitrate))

    def _choose_reference(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, tr("Reference for Match EQ"), filter=REFERENCE_FILTER)
        if path:
            self.settings.set_option("processing", "reference_file", path)
            self._push_snapshot()
            self._set_status(tr("Reference: {name}", name=Path(path).name))

    def show_quick_tour(self) -> None:
        from app.ui.quick_tour import QuickTour

        QuickTour(self).exec()

    def _set_status(self, text: str) -> None:
        self.statusBar().showMessage(text)


__all__ = ["MainWindow"]
