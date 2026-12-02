"""Application preferences dialog."""
from __future__ import annotations

from PySide6 import QtCore, QtWidgets

from app.settings.storage import DEFAULT_HOTKEYS, SettingsStorage
from app.ui.theme import tidy_form
from app.i18n import tr

DEFAULT_LABEL = tr("(system default)")


class OptionsDialog(QtWidgets.QDialog):
    def __init__(self, settings: SettingsStorage, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle(tr("VOX Preferences"))
        self.resize(700, 480)
        self._devices = None
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        tabs = QtWidgets.QTabWidget(self)
        tabs.addTab(self._build_interface_tab(), tr("Interface"))
        tabs.addTab(self._build_audio_tab(), tr("Audio"))
        tabs.addTab(self._build_media_tab(), tr("Plugins && Video"))

        autosave_tab = QtWidgets.QWidget()
        autosave_layout = QtWidgets.QFormLayout(autosave_tab)
        self.spin_interval = QtWidgets.QSpinBox()
        self.spin_interval.setRange(30, 3600)
        self.spin_interval.setSuffix(tr(" sec"))
        self.spin_interval.setValue(int(self.settings.get_option("autosave", "interval_sec", 300)))
        self.spin_slots = QtWidgets.QSpinBox()
        self.spin_slots.setRange(5, 20)
        self.spin_slots.setValue(int(self.settings.get_option("autosave", "slots", 5)))
        autosave_layout.addRow(tr("Autosave interval"), self.spin_interval)
        autosave_layout.addRow(tr("Autosave slots"), self.spin_slots)
        tidy_form(autosave_layout)
        tabs.addTab(autosave_tab, tr("Autosave"))

        hotkeys_tab = QtWidgets.QWidget()
        hotkeys_scroll = QtWidgets.QScrollArea()
        hotkeys_scroll.setWidgetResizable(True)
        hotkeys_layout = QtWidgets.QFormLayout(hotkeys_tab)
        self._hotkey_edits: dict[str, QtWidgets.QLineEdit] = {}
        bindings = self.settings.hotkey_bindings()
        for action, default in DEFAULT_HOTKEYS.items():
            edit = QtWidgets.QLineEdit(bindings.get(action, default))
            hotkeys_layout.addRow(tr(action.replace("_", " ").title()), edit)
            self._hotkey_edits[action] = edit
        tidy_form(hotkeys_layout)
        hotkeys_scroll.setWidget(hotkeys_tab)
        tabs.addTab(hotkeys_scroll, tr("Hotkeys"))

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
            form.addRow(QtWidgets.QLabel(tr("Audio devices unavailable: {exc}", exc=exc)))
            self._devices = {"hostapis": [], "inputs": [], "outputs": []}

        self.combo_api = QtWidgets.QComboBox()
        self.combo_api.addItem(tr("Auto (WASAPI on Windows)"), "auto")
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
        self.combo_latency.addItem(tr("Safe — 512 samples (fewer dropouts)"), "high")
        self.combo_latency.addItem(tr("Low — 256 samples"), "low")
        self.combo_latency.addItem(tr("Lowest — 128 samples (ASIO, for hearing yourself)"), "lowest")
        self.combo_latency.setCurrentIndex(max(0, self.combo_latency.findData(get("latency", "high"))))

        self.spin_offset = QtWidgets.QDoubleSpinBox()
        self.spin_offset.setRange(-200.0, 200.0)
        self.spin_offset.setDecimals(1)
        self.spin_offset.setSuffix(tr(" ms"))
        self.spin_offset.setValue(float(get("latency_offset_ms", 0.0)))
        self.spin_offset.setToolTip(
            tr("Fine-tune recording alignment. Positive = recordings land earlier.\n"
            "VOX already compensates the latency the driver reports.")
        )

        self.spin_preroll = QtWidgets.QDoubleSpinBox()
        self.spin_preroll.setRange(0.0, 10.0)
        self.spin_preroll.setSingleStep(0.5)
        self.spin_preroll.setSuffix(tr(" sec"))
        self.spin_preroll.setValue(float(get("preroll_sec", 3.0)))
        self.spin_preroll.setToolTip(tr("Playback starts this much before the record point so you hear the cue"))

        self.spin_postroll = QtWidgets.QDoubleSpinBox()
        self.spin_postroll.setRange(0.0, 5.0)
        self.spin_postroll.setSingleStep(0.25)
        self.spin_postroll.setSuffix(tr(" sec"))
        self.spin_postroll.setValue(float(get("postroll_sec", 0.5)))

        self.spin_channel = QtWidgets.QSpinBox()
        self.spin_channel.setRange(1, 64)
        self.spin_channel.setValue(int(get("input_channel", 1) or 1))
        self.spin_channel.setToolTip(tr("Which input of the interface the microphone is plugged into (1 = first)"))

        self.chk_beeps = QtWidgets.QCheckBox(tr("Count-in beeps before recording (heard only in headphones)"))
        self.chk_beeps.setChecked(bool(get("countdown_beeps", True)))

        form.addRow(tr("Driver"), self.combo_api)
        form.addRow(tr("Microphone"), self.combo_in)
        form.addRow(tr("Input channel"), self.spin_channel)
        form.addRow(tr("Output"), self.combo_out)
        form.addRow(tr("Buffer"), self.combo_latency)
        form.addRow(tr("Record offset"), self.spin_offset)
        form.addRow(tr("Pre-roll"), self.spin_preroll)
        form.addRow(tr("Post-roll (punch)"), self.spin_postroll)
        form.addRow(self.chk_beeps)
        asio_hint = QtWidgets.QLabel(
            tr("Tip: pick “ASIO” as the driver for the lowest latency with an audio interface. "
            "ASIO drivers usually allow one app at a time.")
        )
        asio_hint.setWordWrap(True)
        asio_hint.setStyleSheet("color: #8a8f98; font-size: 10px;")
        form.addRow(asio_hint)
        tidy_form(form)
        return tab

    def _build_interface_tab(self) -> QtWidgets.QWidget:
        from app.i18n import LANGUAGES, current

        tab = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(tab)
        self.combo_lang = QtWidgets.QComboBox()
        self.combo_lang.addItem(tr("Same as Windows"), "auto")
        for code, name in LANGUAGES.items():
            self.combo_lang.addItem(name, code)
        saved = self.settings.get_option("ui", "language", "auto") or "auto"
        self.combo_lang.setCurrentIndex(max(0, self.combo_lang.findData(saved)))
        self._lang_before = saved
        form.addRow(tr("Language"), self.combo_lang)
        note = QtWidgets.QLabel(tr("Takes effect the next time VOX starts. Now: {name}.", name=LANGUAGES[current()]))
        note.setWordWrap(True)
        note.setObjectName("hint")
        form.addRow(note)
        tidy_form(form)
        return tab

    def _build_media_tab(self) -> QtWidgets.QWidget:
        tab = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(tab)
        self.edit_vst_dirs = QtWidgets.QPlainTextEdit()
        self.edit_vst_dirs.setPlaceholderText(tr("Extra VST3 folders, one per line"))
        self.edit_vst_dirs.setPlainText("\n".join(self.settings.get_option("plugins", "extra_dirs", []) or []))
        self.edit_vst_dirs.setFixedHeight(70)
        from app.plugins.host import default_plugin_dirs, pedalboard_available

        std = ", ".join(str(d) for d in default_plugin_dirs()) or "—"
        status = tr("VST3 hosting ready") if pedalboard_available() else tr("VST3 hosting needs the 'pedalboard' package")
        info = QtWidgets.QLabel(tr("{status}. Always scanned: {std}", status=status, std=std))
        info.setWordWrap(True)
        info.setStyleSheet("color: #8a8f98; font-size: 10px;")
        form.addRow(tr("VST3 folders"), self.edit_vst_dirs)
        form.addRow(info)

        self.chk_proxy = QtWidgets.QCheckBox(tr("Play video through a lightweight proxy (smooth scrubbing)"))
        self.chk_proxy.setChecked(bool(self.settings.get_option("video", "use_proxy", True)))
        self.combo_proxy = QtWidgets.QComboBox()
        for h in (360, 540, 720):
            self.combo_proxy.addItem(f"{h}p", h)
        idx = self.combo_proxy.findData(int(self.settings.get_option("video", "proxy_height", 540) or 540))
        self.combo_proxy.setCurrentIndex(max(0, idx))
        form.addRow(self.chk_proxy)
        form.addRow(tr("Proxy size"), self.combo_proxy)
        tidy_form(form)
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
        s.set_option("audio", "input_channel", self.spin_channel.value())
        dirs = [line.strip() for line in self.edit_vst_dirs.toPlainText().splitlines() if line.strip()]
        s.set_option("plugins", "extra_dirs", dirs)
        s.set_option("video", "use_proxy", self.chk_proxy.isChecked())
        s.set_option("video", "proxy_height", self.combo_proxy.currentData())
        s.set_option("autosave", "interval_sec", self.spin_interval.value())
        s.set_option("autosave", "slots", self.spin_slots.value())
        lang = self.combo_lang.currentData()
        s.set_option("ui", "language", lang)
        if lang != self._lang_before:
            QtWidgets.QMessageBox.information(self, tr("Language"), tr("Restart VOX to switch the interface language."))
        for action, edit in self._hotkey_edits.items():
            s.set_hotkey(action, edit.text().strip() or DEFAULT_HOTKEYS[action])
        self.accept()


__all__ = ["OptionsDialog"]
