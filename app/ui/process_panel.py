"""Channel strip / processing inspector."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from PySide6 import QtCore, QtWidgets

from app.dsp.presets import PRESETS, VoicePreset
from app.dsp.workflows import WorkflowConfig
from app.legacy.unify.controls import EqPreview, Knob
from app.ui import palette
from app.i18n import tr


@dataclass
class ProcessState:
    monitor_processed: bool = False
    bypass: bool = False
    preset: str = "male_low"
    match_weight: float = 1.0
    isolation_amount: float = 0.0
    dereverb_amount: float = 0.35
    denoise_db: float = 12.0
    denoise_floor_db: float = -36.0
    denoise_sensitivity: float = 0.5
    use_noise_profile: bool = True
    gate_enable: bool = False
    tilt_db_per_oct: float = -1.5
    use_ml_isolation: bool = False


class ProcessPanel(QtWidgets.QWidget):
    monitorToggled = QtCore.Signal(bool)
    bypassToggled = QtCore.Signal(bool)
    resetRequested = QtCore.Signal()
    processingChanged = QtCore.Signal()
    captureNoiseRequested = QtCore.Signal()
    pictureLockReferenceRequested = QtCore.Signal()
    isolateOfflineRequested = QtCore.Signal()
    presetChosen = QtCore.Signal(str)
    inputMonitorChanged = QtCore.Signal(str)
    pluginAddRequested = QtCore.Signal()
    pluginEditRequested = QtCore.Signal(int)
    pluginRemoveRequested = QtCore.Signal(int)
    pluginMoveRequested = QtCore.Signal(int, int)  # index, delta
    pluginToggled = QtCore.Signal(int, bool)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = ProcessState()
        self.setMinimumWidth(280)
        self.setMaximumWidth(360)
        self.setObjectName("processPanel")
        self.setStyleSheet(f"QWidget#processPanel {{ background: {palette.BG_PANEL}; }}")
        self._build_ui()

    def _build_ui(self) -> None:
        scroll = QtWidgets.QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        body = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(body)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        title = QtWidgets.QLabel(tr("CHANNEL STRIP"))
        title.setObjectName("sectionTitle")
        layout.addWidget(title)

        # ---- Magic / Advanced
        mode_row = QtWidgets.QHBoxLayout()
        mode_row.setSpacing(0)
        self.btn_magic = QtWidgets.QPushButton(tr("Magic"))
        self.btn_advanced = QtWidgets.QPushButton(tr("Advanced"))
        self._mode_group = QtWidgets.QButtonGroup(self)
        for btn in (self.btn_magic, self.btn_advanced):
            btn.setCheckable(True)
            self._mode_group.addButton(btn)
            mode_row.addWidget(btn)
        self.btn_magic.setToolTip(tr("One knob: preset + how much clean-up. VOX sets the details."))
        self.btn_advanced.setToolTip(tr("Every stage of the chain on its own knob"))
        layout.addLayout(mode_row)

        self.magic_group = QtWidgets.QGroupBox(tr("Magic"))
        magic_layout = QtWidgets.QVBoxLayout(self.magic_group)
        self.combo_preset = QtWidgets.QComboBox()
        self.combo_preset.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_preset.setMinimumContentsLength(8)
        for key, preset in PRESETS.items():
            self.combo_preset.addItem(tr(preset.name), key)
        magic_layout.addWidget(self.combo_preset)
        self.knob_magic = Knob(tr("Clean-up"), 0.0, 100.0, 1.0, "%", 50.0)
        self.knob_magic.setFixedWidth(120)
        self.knob_magic.setToolTip(tr("0% = just EQ and loudness, 100% = strong denoise, de-reverb and isolation"))
        magic_layout.addWidget(self.knob_magic, alignment=QtCore.Qt.AlignmentFlag.AlignHCenter)
        hint = QtWidgets.QLabel(tr("Switch to Advanced to fine-tune what Magic set."))
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {palette.TEXT_DIM}; font-size: 10px;")
        magic_layout.addWidget(hint)
        layout.addWidget(self.magic_group)

        eq_group = QtWidgets.QGroupBox(tr("Match EQ"))
        eq_layout = QtWidgets.QVBoxLayout(eq_group)
        self.preview = EqPreview(body)
        eq_layout.addWidget(self.preview)
        self.knob_match = Knob(tr("Match"), 0.0, 100.0, 1.0, "%", 100.0)
        self.knob_match.setFixedWidth(120)
        eq_layout.addWidget(self.knob_match, alignment=QtCore.Qt.AlignmentFlag.AlignHCenter)
        self.btn_picture_ref = QtWidgets.QPushButton(tr("Use Picture Lock as Reference"))
        self.btn_picture_ref.setToolTip(tr("ADR: match dialog EQ to on-screen audio"))
        eq_layout.addWidget(self.btn_picture_ref)
        layout.addWidget(eq_group)

        noise_group = QtWidgets.QGroupBox(tr("Noise Print"))
        noise_layout = QtWidgets.QVBoxLayout(noise_group)
        self.lbl_noise = QtWidgets.QLabel(tr("No profile captured"))
        self.lbl_noise.setStyleSheet(f"color: {palette.TEXT_DIM}; font-size: 10px;")
        self.lbl_noise.setWordWrap(True)
        noise_layout.addWidget(self.lbl_noise)
        self.btn_capture_noise = QtWidgets.QPushButton(tr("Capture @ Playhead"))
        self.btn_capture_noise.setToolTip(tr("Move playhead to a noise-only moment (0.5 s), then capture"))
        noise_layout.addWidget(self.btn_capture_noise)
        self.chk_use_profile = QtWidgets.QCheckBox(tr("Use noise profile"))
        self.chk_use_profile.setChecked(True)
        noise_layout.addWidget(self.chk_use_profile)
        row_noise = QtWidgets.QHBoxLayout()
        self.knob_denoise = Knob(tr("Reduce"), 0.0, 24.0, 1.0, tr(" dB"), 12.0)
        self.knob_floor = Knob(tr("Floor"), -60.0, -20.0, 1.0, tr(" dB"), -42.0)
        self.knob_sensitivity = Knob(tr("Sens"), 0.0, 100.0, 1.0, "%", 50.0)
        for knob in (self.knob_denoise, self.knob_floor, self.knob_sensitivity):
            knob.setFixedWidth(88)
            row_noise.addWidget(knob)
        noise_layout.addLayout(row_noise)
        layout.addWidget(noise_group)

        iso_group = QtWidgets.QGroupBox(tr("Voice Isolation"))
        iso_layout = QtWidgets.QVBoxLayout(iso_group)
        self.knob_isolation = Knob(tr("Isolate"), 0.0, 100.0, 1.0, "%", 0.0)
        self.knob_isolation.setFixedWidth(120)
        self.knob_isolation.setToolTip(tr("Live heuristic isolation (heard immediately, adds ~90 ms monitor delay)"))
        iso_layout.addWidget(self.knob_isolation, alignment=QtCore.Qt.AlignmentFlag.AlignHCenter)
        from app.dsp.ml_separation import demucs_available, demucs_status_message

        self.btn_isolate_offline = QtWidgets.QPushButton(tr("Isolate take → new take"))
        self.btn_isolate_offline.setToolTip(
            tr("Offline voice extraction of the active take at the playhead.\n"
            "Creates a new take (the original stays in the take lanes).")
        )
        iso_layout.addWidget(self.btn_isolate_offline)
        self.chk_ml = QtWidgets.QCheckBox(tr("Use Demucs (ML) for offline isolation"))
        self.chk_ml.setToolTip(demucs_status_message())
        self.chk_ml.setEnabled(demucs_available())
        self.chk_ml.setChecked(demucs_available())
        if not demucs_available():
            self.chk_ml.setText(tr("Demucs: install requirements-ml.txt"))
        iso_layout.addWidget(self.chk_ml)
        layout.addWidget(iso_group)

        proc_group = QtWidgets.QGroupBox(tr("Dynamics"))
        proc_layout = QtWidgets.QVBoxLayout(proc_group)
        row = QtWidgets.QHBoxLayout()
        self.knob_tilt = Knob(tr("Tilt"), -6.0, 6.0, 0.5, tr(" dB/oct"), -1.5)
        self.knob_dereverb = Knob(tr("Deverb"), 0.0, 100.0, 1.0, "%", 35.0)
        for knob in (self.knob_tilt, self.knob_dereverb):
            knob.setFixedWidth(120)
            row.addWidget(knob)
        proc_layout.addLayout(row)
        self.chk_gate = QtWidgets.QCheckBox(tr("Noise gate"))
        proc_layout.addWidget(self.chk_gate)
        layout.addWidget(proc_group)

        self._advanced_groups = [eq_group, noise_group, iso_group, proc_group]

        # ---- VST3 inserts
        plug_group = QtWidgets.QGroupBox(tr("Plug-ins (VST3)"))
        plug_layout = QtWidgets.QVBoxLayout(plug_group)
        self.list_plugins = QtWidgets.QListWidget()
        self.list_plugins.setFixedHeight(92)
        self.list_plugins.setToolTip(tr("Inserts after the channel strip. Checkbox = on/off, double-click = open editor"))
        plug_layout.addWidget(self.list_plugins)
        prow = QtWidgets.QHBoxLayout()
        self.btn_plug_add = QtWidgets.QPushButton("+")
        self.btn_plug_edit = QtWidgets.QPushButton(tr("Edit"))
        self.btn_plug_up = QtWidgets.QPushButton("\u2191")
        self.btn_plug_down = QtWidgets.QPushButton("\u2193")
        self.btn_plug_remove = QtWidgets.QPushButton("\u2013")
        for b, tip in (
            (self.btn_plug_add, tr("Add a VST3 plug-in")),
            (self.btn_plug_edit, tr("Open the plug-in window")),
            (self.btn_plug_up, tr("Move up")),
            (self.btn_plug_down, tr("Move down")),
            (self.btn_plug_remove, tr("Remove")),
        ):
            b.setToolTip(tip)
            if b is not self.btn_plug_edit:
                b.setFixedWidth(38)
                b.setStyleSheet("padding: 2px 0px; font-weight: 700;")
            prow.addWidget(b)
        plug_layout.addLayout(prow)
        layout.addWidget(plug_group)

        out_group = QtWidgets.QGroupBox(tr("Monitor"))
        out_layout = QtWidgets.QVBoxLayout(out_group)
        self.btn_monitor = QtWidgets.QPushButton(tr("Monitor Processed"))
        self.btn_monitor.setCheckable(True)
        self.btn_monitor.setToolTip(tr("Hear the selected track through the chain in real time (knobs act immediately)"))
        self.btn_bypass = QtWidgets.QPushButton(tr("Bypass FX"))
        self.btn_bypass.setCheckable(True)
        self.btn_reset = QtWidgets.QPushButton(tr("Reset Preset"))
        out_layout.addWidget(self.btn_monitor)
        out_layout.addWidget(self.btn_bypass)
        out_layout.addWidget(self.btn_reset)
        mic_row = QtWidgets.QHBoxLayout()
        mic_row.addWidget(QtWidgets.QLabel(tr("Hear mic")))
        self.combo_input_monitor = QtWidgets.QComboBox()
        self.combo_input_monitor.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_input_monitor.setMinimumContentsLength(8)
        self.combo_input_monitor.addItem(tr("Off"), "off")
        self.combo_input_monitor.addItem(tr("Direct"), "direct")
        self.combo_input_monitor.addItem(tr("Processed"), "processed")
        self.combo_input_monitor.setToolTip(
            tr("Hear yourself in the headphones while a track is armed.\n"
            "Processed = channel EQ, dynamics and zero-latency plug-ins of the armed track.\n"
            "Denoise / isolation / de-reverb need look-ahead: they are applied on playback and export.\n"
            "Use headphones, and the ASIO driver with a small buffer for the shortest delay.")
        )
        mic_row.addWidget(self.combo_input_monitor, stretch=1)
        out_layout.addLayout(mic_row)
        self.lbl_input_monitor = QtWidgets.QLabel("")
        self.lbl_input_monitor.setWordWrap(True)
        self.lbl_input_monitor.setStyleSheet(f"color: {palette.TEXT_DIM}; font-size: 10px;")
        out_layout.addWidget(self.lbl_input_monitor)
        self.combo_input_monitor.currentIndexChanged.connect(
            lambda _i: self.inputMonitorChanged.emit(self.combo_input_monitor.currentData())
        )
        layout.addWidget(out_group)
        layout.addStretch(1)

        scroll.setWidget(body)
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        self.btn_monitor.toggled.connect(self.monitorToggled.emit)
        self.btn_bypass.toggled.connect(self.bypassToggled.emit)
        self.btn_reset.clicked.connect(self.resetRequested.emit)
        self.btn_capture_noise.clicked.connect(self.captureNoiseRequested.emit)
        self.btn_picture_ref.clicked.connect(self.pictureLockReferenceRequested.emit)
        self.btn_isolate_offline.clicked.connect(self.isolateOfflineRequested.emit)
        for knob in (
            self.knob_match,
            self.knob_isolation,
            self.knob_tilt,
            self.knob_dereverb,
            self.knob_denoise,
            self.knob_floor,
            self.knob_sensitivity,
        ):
            knob.valueChanged.connect(self._emit_processing_changed)
        self.chk_gate.toggled.connect(self._emit_processing_changed)
        self.chk_use_profile.toggled.connect(self._emit_processing_changed)

        self.btn_magic.toggled.connect(self._on_mode_toggled)
        self.knob_magic.valueChanged.connect(self._apply_magic)
        self.combo_preset.currentIndexChanged.connect(
            lambda _i: self.presetChosen.emit(self.combo_preset.currentData())
        )
        self.btn_plug_add.clicked.connect(self.pluginAddRequested.emit)
        self.btn_plug_edit.clicked.connect(lambda: self._emit_plugin(self.pluginEditRequested))
        self.btn_plug_remove.clicked.connect(lambda: self._emit_plugin(self.pluginRemoveRequested))
        self.btn_plug_up.clicked.connect(lambda: self._emit_move(-1))
        self.btn_plug_down.clicked.connect(lambda: self._emit_move(1))
        self.list_plugins.itemDoubleClicked.connect(lambda _it: self._emit_plugin(self.pluginEditRequested))
        self.list_plugins.itemChanged.connect(self._on_plugin_item_changed)
        self.btn_advanced.setChecked(True)
        self._on_mode_toggled(False)

    # ------------------------------------------------------------------ magic / advanced
    @property
    def magic_mode(self) -> bool:
        return self.btn_magic.isChecked()

    def set_magic_mode(self, magic: bool) -> None:
        (self.btn_magic if magic else self.btn_advanced).setChecked(True)
        self._on_mode_toggled(magic)

    def _on_mode_toggled(self, magic: bool) -> None:
        self.magic_group.setVisible(magic)
        for group in self._advanced_groups:
            group.setVisible(not magic)
        if magic:
            self._apply_magic()

    def _apply_magic(self, *_args) -> None:
        """Map the single Clean-up amount onto the Advanced knobs (they show what Magic chose)."""
        if not self.magic_mode:
            return
        a = self.knob_magic.value() / 100.0
        self.knob_match.setValue(60.0 + 40.0 * a)
        self.knob_denoise.setValue(round(4.0 + 14.0 * a))
        self.knob_floor.setValue(-40.0)
        self.knob_sensitivity.setValue(50.0)
        self.knob_dereverb.setValue(round(60.0 * a))
        self.knob_isolation.setValue(round(max(0.0, a - 0.6) * 75.0))
        self.chk_gate.setChecked(False)
        self._emit_processing_changed()

    _KNOBS = ("match", "isolation", "tilt", "dereverb", "denoise", "floor", "sensitivity", "magic")

    def export_state(self) -> dict:
        """Knob and switch positions, for the project file."""
        state = {name: getattr(self, f"knob_{name}").value() for name in self._KNOBS}
        state.update(
            gate=self.chk_gate.isChecked(),
            use_profile=self.chk_use_profile.isChecked(),
            magic_mode=self.magic_mode,
        )
        return state

    def import_state(self, state: dict) -> None:
        for name in self._KNOBS:
            if name in state:
                getattr(self, f"knob_{name}").setValue(float(state[name]))
        if "gate" in state:
            self.chk_gate.setChecked(bool(state["gate"]))
        if "use_profile" in state:
            self.chk_use_profile.setChecked(bool(state["use_profile"]))
        magic = bool(state.get("magic_mode", False))
        (self.btn_magic if magic else self.btn_advanced).setChecked(True)
        # show the right groups without letting Magic overwrite the restored knobs
        self.magic_group.setVisible(magic)
        for group in self._advanced_groups:
            group.setVisible(not magic)
        self._emit_processing_changed()

    def set_preset_key(self, key: str) -> None:
        idx = self.combo_preset.findData(key)
        if idx >= 0 and idx != self.combo_preset.currentIndex():
            self.combo_preset.blockSignals(True)
            self.combo_preset.setCurrentIndex(idx)
            self.combo_preset.blockSignals(False)

    # ------------------------------------------------------------------ plug-ins
    def set_plugins(self, rows: list) -> None:
        """rows: [(label, enabled, error_or_None)]"""
        current = self.list_plugins.currentRow()
        self.list_plugins.blockSignals(True)
        self.list_plugins.clear()
        for label, enabled, error in rows:
            item = QtWidgets.QListWidgetItem(label if not error else f"{label}  (unavailable)")
            item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.CheckState.Checked if enabled else QtCore.Qt.CheckState.Unchecked)
            if error:
                item.setToolTip(error)
                item.setForeground(palette.qcolor(palette.TEXT_DIM))
            self.list_plugins.addItem(item)
        if rows:
            self.list_plugins.setCurrentRow(min(max(0, current), len(rows) - 1))
        self.list_plugins.blockSignals(False)

    def select_plugin_row(self, row: int) -> None:
        if 0 <= row < self.list_plugins.count():
            self.list_plugins.setCurrentRow(row)

    def _emit_plugin(self, signal) -> None:
        row = self.list_plugins.currentRow()
        if row >= 0:
            signal.emit(row)

    def _emit_move(self, delta: int) -> None:
        row = self.list_plugins.currentRow()
        if row >= 0:
            self.pluginMoveRequested.emit(row, delta)

    def _on_plugin_item_changed(self, item: QtWidgets.QListWidgetItem) -> None:
        row = self.list_plugins.row(item)
        self.pluginToggled.emit(row, item.checkState() == QtCore.Qt.CheckState.Checked)

    def _emit_processing_changed(self) -> None:
        self.processingChanged.emit()

    def apply_workflow(self, workflow: WorkflowConfig) -> None:
        idx_preset = workflow.preset_key
        self._state.preset = idx_preset
        self.knob_match.setValue(workflow.match_weight * 100.0)
        self.knob_isolation.setValue(workflow.isolation_amount * 100.0)
        self.knob_dereverb.setValue(workflow.dereverb_amount * 100.0)
        self.knob_denoise.setValue(workflow.denoise_db)
        self.knob_floor.setValue(workflow.denoise_floor_db)
        self.knob_sensitivity.setValue(workflow.denoise_sensitivity * 100.0)
        self.chk_gate.setChecked(workflow.gate_enable)
        if workflow.tilt_db_per_oct is not None:
            self.knob_tilt.setValue(workflow.tilt_db_per_oct)

    def apply_preset(self, preset_key: str, preset: VoicePreset) -> None:
        self._state.preset = preset_key
        self.set_preset_key(preset_key)
        self.update_from_preset(preset)

    def update_from_preset(self, preset: VoicePreset) -> None:
        if abs(self.knob_tilt.value() - preset.tilt_db_per_oct) > 0.01:
            self.knob_tilt.setValue(preset.tilt_db_per_oct)
        self.preview.setParams(
            tilt_db_oct=preset.tilt_db_per_oct,
            bass_fc=preset.low_guard_hz,
            bass_max=max(0.5, preset.low_shelf_gain_db + 1.0),
            weight=self.knob_match.value() / 100.0,
        )

    def set_noise_profile_status(self, duration_sec: Optional[float]) -> None:
        if duration_sec is None:
            self.lbl_noise.setText(tr("No profile captured"))
            self.lbl_noise.setStyleSheet(f"color: {palette.TEXT_DIM}; font-size: 10px;")
        else:
            self.lbl_noise.setText(tr("Profile OK — {duration_sec:.2f}s captured", duration_sec=duration_sec))
            self.lbl_noise.setStyleSheet(f"color: {palette.ACCENT_PLAY}; font-size: 10px;")

    def set_input_monitor(self, mode: str, note: str = "") -> None:
        idx = self.combo_input_monitor.findData(mode)
        if idx >= 0 and idx != self.combo_input_monitor.currentIndex():
            self.combo_input_monitor.blockSignals(True)
            self.combo_input_monitor.setCurrentIndex(idx)
            self.combo_input_monitor.blockSignals(False)
        self.lbl_input_monitor.setText(note)

    def set_monitor_checked(self, checked: bool) -> None:
        self.btn_monitor.blockSignals(True)
        self.btn_monitor.setChecked(checked)
        self.btn_monitor.blockSignals(False)

    def processing_state(self) -> ProcessState:
        return ProcessState(
            monitor_processed=self.btn_monitor.isChecked(),
            bypass=self.btn_bypass.isChecked(),
            preset=self._state.preset,
            match_weight=self.knob_match.value() / 100.0,
            isolation_amount=self.knob_isolation.value() / 100.0,
            dereverb_amount=self.knob_dereverb.value() / 100.0,
            denoise_db=self.knob_denoise.value(),
            denoise_floor_db=self.knob_floor.value(),
            denoise_sensitivity=self.knob_sensitivity.value() / 100.0,
            use_noise_profile=self.chk_use_profile.isChecked(),
            gate_enable=self.chk_gate.isChecked(),
            tilt_db_per_oct=self.knob_tilt.value(),
            use_ml_isolation=self.chk_ml.isChecked() and self.chk_ml.isEnabled(),
        )

    def state(self) -> ProcessState:
        return self.processing_state()


__all__ = ["ProcessPanel", "ProcessState"]
