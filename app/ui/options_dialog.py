"""Application preferences dialog."""
from __future__ import annotations

from PySide6 import QtCore, QtWidgets

from app.settings.storage import DEFAULT_HOTKEYS, SettingsStorage

DEFAULT_LABEL = "(system default)"


class OptionsDialog(QtWidgets.QDialog):
    def __init__(self, settings: SettingsStorage, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle("VOX Preferences")
        self.resize(560, 460)
        self._devices = None
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        tabs = QtWidgets.QTabWidget(self)
        tabs.addTab(self._build_audio_tab(), "Audio")

        autosave_tab = QtWidgets.QWidget()
        autosave_layout = QtWidgets.QFormLayout(autosave_tab)
        self.spin_interval = QtWidgets.QSpinBox()
        self.spin_interval.setRange(30, 3600)
        self.spin_interval.setSuffix(" sec")
        self.spin_interval.setValue(int(self.settings.get_option("autosave", "interval_sec", 300)))
        self.spin_slots = QtWidgets.QSpinBox()
        self.spin_slots.setRange(5, 20)
        self.spin_slots.setValue(int(self.settings.get_option("autosave", "slots", 5)))
        autosave_layout.addRow("Autosave interval", self.spin_interval)
        autosave_layout.addRow("Autosave slots", self.spin_slots)
        tabs.addTab(autosave_tab, "Autosave")

        hotkeys_tab = QtWidgets.QWidget()
        hotkeys_scroll = QtWidgets.QScrollArea()
        hotkeys_scroll.setWidgetResizable(True)
        hotkeys_layout = QtWidgets.QFormLayout(hotkeys_tab)
        self._hotkey_edits: dict[str, QtWidgets.QLineEdit] = {}
        bindings = self.settings.hotkey_bindings()
        for action, default in DEFAULT_HOTKEYS.items():
            edit = QtWidgets.QLineEdit(bindings.get(action, default))
            hotkeys_layout.addRow(action.replace("_", " ").title(), edit)
            self._hotkey_edits[action] = edit
        hotkeys_scroll.setWidget(hotkeys_tab)
        tabs.addTab(hotkeys_scroll, "Hotkeys")

        layout.addWidget(tabs)
        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # ------------------------------------------------------------------ audio
    def _build_audio_tab(self) -> QtWidgets.QWidget:
        tab = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(tab)
        get = lambda key, default=None: self.settings.get_option("audio", key, default)  # noqa: E731

        try:
            from app.audio.device_engine import list_devices

            self._devices = list_devices()
        except Exception as exc:  # no PortAudio / sounddevice
            form.addRow(QtWidgets.QLabel(f"Audio devices unavailable: {exc}"))
            self._devices = {"hostapis": [], "inputs": [], "outputs": []}

        self.combo_api = QtWidgets.QComboBox()
        self.combo_api.addItem("Auto (WASAPI on Windows)", "auto")
        for api in self._devices["hostapis"]:
            self.combo_api.addItem(api, api)
        idx = self.combo_api.findData(get("hostapi", "auto"))
        self.combo_api.setCurrentIndex(max(0, idx))
        self.combo_in = QtWidgets.QComboBox()
        self.combo_out = QtWidgets.QComboBox()
        self.combo_api.currentIndexChanged.connect(self._fill_devices)
        self._fill_devices()
        self._select(self.combo_in, get("input_device"))
        self._select(self.combo_out, get("output_device"))

        self.combo_latency = QtWidgets.QComboBox()
        self.combo_latency.addItem("Safe (fewer dropouts)", "high")
        self.combo_latency.addItem("Low (faster response)", "low")
        self.combo_latency.setCurrentIndex(max(0, self.combo_latency.findData(get("latency", "high"))))

        self.spin_offset = QtWidgets.QDoubleSpinBox()
        self.spin_offset.setRange(-200.0, 200.0)
        self.spin_offset.setDecimals(1)
        self.spin_offset.setSuffix(" ms")
        self.spin_offset.setValue(float(get("latency_offset_ms", 0.0)))
        self.spin_offset.setToolTip(
            "Fine-tune recording alignment. Positive = recordings land earlier.\n"
            "VOX already compensates the latency the driver reports."
        )

        self.spin_preroll = QtWidgets.QDoubleSpinBox()
        self.spin_preroll.setRange(0.0, 10.0)
        self.spin_preroll.setSingleStep(0.5)
        self.spin_preroll.setSuffix(" s")
        self.spin_preroll.setValue(float(get("preroll_sec", 3.0)))
        self.spin_preroll.setToolTip("Playback starts this much before the record point so you hear the cue")

        self.spin_postroll = QtWidgets.QDoubleSpinBox()
        self.spin_postroll.setRange(0.0, 5.0)
        self.spin_postroll.setSingleStep(0.25)
        self.spin_postroll.setSuffix(" s")
        self.spin_postroll.setValue(float(get("postroll_sec", 0.5)))

        self.chk_beeps = QtWidgets.QCheckBox("Count-in beeps before recording (heard only in headphones)")
        self.chk_beeps.setChecked(bool(get("countdown_beeps", True)))

        form.addRow("Driver", self.combo_api)
        form.addRow("Microphone", self.combo_in)
        form.addRow("Output", self.combo_out)
        form.addRow("Buffer", self.combo_latency)
        form.addRow("Record offset", self.spin_offset)
        form.addRow("Pre-roll", self.spin_preroll)
        form.addRow("Post-roll (punch)", self.spin_postroll)
        form.addRow(self.chk_beeps)
        return tab

    def _fill_devices(self) -> None:
        api = self.combo_api.currentData()
        for combo, key in ((self.combo_in, "inputs"), (self.combo_out, "outputs")):
            current = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(DEFAULT_LABEL, None)
            seen = set()
            for dev_api, name in self._devices[key]:
                if api not in ("auto", None) and dev_api != api:
                    continue
                if api == "auto" and dev_api != "Windows WASAPI" and "Windows WASAPI" in self._devices["hostapis"]:
                    continue
                if name in seen:
                    continue
                seen.add(name)
                combo.addItem(name, name)
            self._select(combo, current)
            combo.blockSignals(False)

    @staticmethod
    def _select(combo: QtWidgets.QComboBox, value) -> None:
        idx = combo.findData(value) if value else 0
        combo.setCurrentIndex(idx if idx >= 0 else 0)

    def _save(self) -> None:
        s = self.settings
        s.set_option("audio", "hostapi", self.combo_api.currentData())
        s.set_option("audio", "input_device", self.combo_in.currentData())
        s.set_option("audio", "output_device", self.combo_out.currentData())
        s.set_option("audio", "latency", self.combo_latency.currentData())
        s.set_option("audio", "latency_offset_ms", self.spin_offset.value())
        s.set_option("audio", "preroll_sec", self.spin_preroll.value())
        s.set_option("audio", "postroll_sec", self.spin_postroll.value())
        s.set_option("audio", "countdown_beeps", self.chk_beeps.isChecked())
        s.set_option("autosave", "interval_sec", self.spin_interval.value())
        s.set_option("autosave", "slots", self.spin_slots.value())
        for action, edit in self._hotkey_edits.items():
            s.set_hotkey(action, edit.text().strip() or DEFAULT_HOTKEYS[action])
        self.accept()


__all__ = ["OptionsDialog"]
