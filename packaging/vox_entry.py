"""Entry point of the packaged (PyInstaller) build.

A windowed exe has no console: an unexpected error must not vanish silently,
so it is written to %LOCALAPPDATA%\\VOX\\logs and shown in a message box.
"""
from __future__ import annotations

import datetime
import os
import sys
import traceback
from pathlib import Path


def _log_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    path = Path(base) / "VOX" / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _report(exc_text: str) -> None:
    log = _log_dir() / f"crash-{datetime.datetime.now():%Y%m%d-%H%M%S}.log"
    try:
        log.write_text(exc_text, encoding="utf-8")
    except OSError:
        pass
    try:
        from PySide6 import QtWidgets

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
        QtWidgets.QMessageBox.critical(
            None, "VOX — error",
            f"VOX hit an unexpected error and has to close.\n\nDetails were saved to:\n{log}\n\n{exc_text[-1500:]}",
        )
        del app
    except Exception:
        pass


def selftest(out_path: str) -> int:
    """`VOX.exe --selftest report.txt`: check the bundle without showing any window."""
    lines = []
    ok = True

    def check(name, fn):
        nonlocal ok
        try:
            lines.append(f"OK   {name}: {fn()}")
        except Exception as exc:  # report every failure, keep going
            ok = False
            lines.append(f"FAIL {name}: {exc!r}")

    os.environ["QT_QPA_PLATFORM"] = "offscreen"

    def ffmpeg():
        from third_party.ffmpeg.finder import find_ffmpeg

        path = find_ffmpeg()
        if path is None:
            raise RuntimeError("not bundled")
        return path

    def audio_apis():
        import sounddevice as sd

        return ", ".join(h["name"] for h in sd.query_hostapis())

    def soundfile_io():
        import tempfile

        import numpy as np
        import soundfile as sf

        p = Path(tempfile.gettempdir()) / "vox_selftest.flac"
        sf.write(str(p), np.zeros(4800, np.float32), 48000, subtype="PCM_24")
        info = sf.info(str(p))
        p.unlink()
        return f"{sf.__libsndfile_version__}, flac {info.frames} frames"

    def plugins():
        import pedalboard

        return f"pedalboard {pedalboard.__version__}"

    def dsp():
        import numpy as np

        from app.dsp import loudness
        from app.dsp.realtime import ChainParams, StreamingChain

        x = (np.random.default_rng(0).standard_normal(48000) * 0.05).astype(np.float32)
        y = StreamingChain(ChainParams(isolation=0.3, dereverb=0.3)).process_offline(x)
        return f"chain ok, {loudness.integrated_loudness(y, 48000):.1f} LUFS"

    def gui():
        import tempfile

        from PySide6 import QtWidgets

        from app.settings.storage import SettingsStorage
        from app.ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
        tmp = Path(tempfile.mkdtemp(prefix="vox_selftest_"))
        win = MainWindow(tmp / "T.voxproj", SettingsStorage(tmp / "settings"))
        win.show()
        app.processEvents()
        title = win.windowTitle()
        win._dirty = False
        win.close()
        app.processEvents()
        return title

    def video():
        from PySide6.QtMultimedia import QMediaPlayer  # noqa: F401

        return "QtMultimedia ok"

    def lips():
        import numpy as np

        from app.lipsync import mouth

        if not mouth.available():
            raise RuntimeError("mediapipe or the face model missing")
        mp, BaseOptions, vision = mouth._import_mediapipe()
        opts = vision.FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(mouth.MODEL_PATH)), running_mode=vision.RunningMode.VIDEO
        )
        with vision.FaceLandmarker.create_from_options(opts) as lm:
            res = lm.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.zeros((120, 160, 3), np.uint8)), 0)
        return f"face landmarker ok ({len(res.face_landmarks)} faces on a blank frame)"

    for name, fn in (
        ("lip reading", lips),
        ("ffmpeg", ffmpeg), ("audio host APIs", audio_apis), ("soundfile", soundfile_io),
        ("VST3 host", plugins), ("DSP", dsp), ("video", video), ("main window", gui),
    ):
        check(name, fn)
    lines.append("SELFTEST " + ("PASSED" if ok else "FAILED"))
    Path(out_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


def run() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w", encoding="utf-8")
        os.environ.setdefault("SD_ENABLE_ASIO", "1")
        return selftest(sys.argv[2])
    # windowed builds have no stdout/stderr; libraries that print must not crash
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(_log_dir() / "stderr.log", "a", encoding="utf-8")
    os.environ.setdefault("SD_ENABLE_ASIO", "1")
    try:
        from app.main import main

        return int(main() or 0)
    except SystemExit as exc:
        return int(exc.code or 0)
    except BaseException:
        _report(traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(run())
