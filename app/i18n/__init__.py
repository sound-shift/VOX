"""Interface language: English source strings, Ukrainian and Russian catalogues.

``tr("Saved {n} files", n=3)`` looks the English text up in the active catalogue and
formats it. The language is chosen once at start-up (``set_language``) before the UI
modules build their widgets; switching it in Options takes effect after a restart.
"""
from __future__ import annotations

import json
import locale
from pathlib import Path
from typing import Dict, Optional

LANGUAGES = {"en": "English", "uk": "Українська", "ru": "Русский"}
_DIR = Path(__file__).resolve().parent
_catalog: Dict[str, str] = {}
_current = "en"


def load_catalog(code: str) -> Dict[str, str]:
    path = _DIR / f"{code}.json"
    if code == "en" or not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if isinstance(v, str) and v}


def system_language() -> str:
    try:
        from PySide6 import QtCore

        name = QtCore.QLocale.system().name()
    except Exception:
        name = locale.getlocale()[0] or ""
    code = (name or "").split("_")[0].lower()
    return code if code in LANGUAGES else "en"


def set_language(code: Optional[str]) -> str:
    """Activate *code* ('en', 'uk', 'ru'; None or 'auto' = the system's). Returns the active code."""
    global _catalog, _current
    if not code or code == "auto":
        code = system_language()
    if code not in LANGUAGES:
        code = "en"
    _catalog = load_catalog(code)
    _current = code
    return code


def current() -> str:
    return _current


def tr(text: str, /, **kw) -> str:
    s = _catalog.get(text, text)
    if kw:
        try:
            return s.format(**kw)
        except (KeyError, IndexError, ValueError):
            return text.format(**kw)
    return s


def install_qt_translations(app) -> None:
    """Qt's own strings (OK / Cancel / Yes / No, file dialogs) in the same language."""
    if _current == "en":
        return
    from PySide6 import QtCore

    import PySide6

    for folder in (Path(PySide6.__file__).resolve().parent / "translations", _DIR):
        tr_ = QtCore.QTranslator(app)
        if tr_.load(f"qtbase_{_current}", str(folder)):
            app.installTranslator(tr_)
            app._vox_qt_translator = tr_
            return


__all__ = ["tr", "set_language", "current", "LANGUAGES", "system_language", "install_qt_translations"]
