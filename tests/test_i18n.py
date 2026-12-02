"""Interface translations: every tr() text has a Ukrainian and a Russian version with the same placeholders."""
import ast
import json
import re
from pathlib import Path

import pytest

from app import i18n

ROOT = Path(__file__).resolve().parents[1]


def _keys():
    keys = set()
    for p in (ROOT / "app").rglob("*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if (isinstance(n, ast.Call) and getattr(n.func, "id", None) == "tr" and n.args
                    and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)):
                keys.add(n.args[0].value)
    return keys


def _ph(s):
    return set(re.findall(r"(?<!\{)\{([A-Za-z_0-9]+)", s))


@pytest.mark.parametrize("code", ["uk", "ru"])
def test_catalog_complete(code):
    cat = json.loads((ROOT / "app" / "i18n" / f"{code}.json").read_text(encoding="utf-8"))
    missing = sorted(k for k in _keys() if k not in cat)
    assert not missing, f"{code}: {len(missing)} untranslated, e.g. {missing[:5]}"
    bad = [k for k, v in cat.items() if not _ph(v) <= _ph(k)]
    assert not bad, bad[:5]


def test_tr_switches_and_formats():
    try:
        assert i18n.set_language("uk") == "uk"
        assert i18n.tr("Deliver to the mix") == "Передати на зведення"
        assert i18n.tr("{n} files in {folder}", n=3, folder="X") == "Файлів: 3, у X"
        i18n.set_language("ru")
        assert i18n.tr("Script") == "Текст"
        assert i18n.tr("No such text {x}", x=1) == "No such text 1"
    finally:
        i18n.set_language("en")
    assert i18n.tr("Script") == "Script"
