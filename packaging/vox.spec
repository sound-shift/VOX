# PyInstaller spec for VOX — one-folder windowed build (fast start, no unpacking on launch).
# Build with packaging\build.bat (it sets FFMPEG_EXE and runs from the repo root).
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821  (SPECPATH is provided by PyInstaller)

ffmpeg = os.environ.get("FFMPEG_EXE")
binaries = []
if ffmpeg and Path(ffmpeg).exists():
    # third_party/ffmpeg/finder.py looks next to itself
    binaries.append((ffmpeg, "third_party/ffmpeg"))
binaries += collect_dynamic_libs("_sounddevice_data")  # PortAudio incl. the ASIO build
binaries += collect_dynamic_libs("_soundfile_data")  # libsndfile
binaries += collect_dynamic_libs("mediapipe")  # lip reading (tasks C API)

datas = [
    (str(ROOT / "app" / "ui" / "vox.png"), "app/ui"),
    (str(ROOT / "app" / "ui" / "assets"), "app/ui/assets"),  # stylesheet arrows and check marks
    (str(ROOT / "app" / "i18n"), "app/i18n"),  # interface translations (uk, ru)
    (str(ROOT / "app" / "lipsync" / "models" / "face_landmarker.task"), "app/lipsync/models"),
]
datas += collect_data_files("_sounddevice_data")
datas += collect_data_files("_soundfile_data")

excludes = [
    # optional / dev-only, would add gigabytes or nothing useful
    "torch", "torchaudio", "demucs", "tkinter", "matplotlib", "cv2", "IPython", "pytest", "pyflakes",
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtQuick3D",
    "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtPdf", "PySide6.QtDesigner",
    "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtPositioning", "PySide6.QtLocation",
    "PySide6.QtSensors", "PySide6.QtSerialPort", "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtWebSockets",
]

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "vox_entry.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=[
        "app.dsp.separation", "app.dsp.ml_separation", "pedalboard", "scipy.ndimage", "scipy.signal", "scipy.fft",
        "app.lipsync.mouth", "app.lipsync.align", "app.lipsync.sync",
        "mediapipe.tasks.python.vision.face_landmarker", "PySide6.QtSvg",
        "app.cues.model", "app.cues.importers", "app.cues.karaoke", "openpyxl",
        "app.export.bwf", "app.export.delivery", "app.i18n", *collect_submodules("aaf2"),
    ],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="VOX",
    icon=str(ROOT / "packaging" / "vox.ico"),
    console=False,
    disable_windowed_traceback=False,
    version=str(ROOT / "packaging" / "version_info.txt"),
)
coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="VOX",
)
