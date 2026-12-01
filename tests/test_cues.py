from pathlib import Path

import numpy as np
import pytest

from app.cues import importers, karaoke
from app.cues.model import Cue, CueList, format_timecode, parse_timecode


def test_timecodes():
    assert parse_timecode("01:00:02:12", 25) == pytest.approx(3602.48)
    assert parse_timecode("00:00:01,500") == pytest.approx(1.5)
    assert parse_timecode("00:01.25") == pytest.approx(1.25)
    assert parse_timecode("12.5") == pytest.approx(12.5)
    assert parse_timecode("00:00:01:30", 25) is None  # frame 30 does not exist at 25 fps
    assert format_timecode(3602.48, 25) == "01:00:02:12"


SRT = """1
00:00:01,000 --> 00:00:02,500
ANNA: Where were you?

2
00:00:03,000 --> 00:00:04,000
<i>Nowhere.</i>

3
00:00:05,000 --> 00:00:06,000
- Hi.
- Hello.
"""


def test_srt(tmp_path: Path):
    p = tmp_path / "a.srt"
    p.write_text(SRT, encoding="utf-8")
    cl = importers.load_cue_list(p)
    assert len(cl) == 3
    assert cl.cues[0].character == "ANNA" and cl.cues[0].text == "Where were you?"
    assert cl.cues[1].text == "Nowhere."
    assert cl.cues[2].text == "- Hi. - Hello."
    assert cl.cues[0].number == "1"
    assert cl.at(1.2).uid == cl.cues[0].uid
    assert cl.upcoming(2.6, 1.0).uid == cl.cues[1].uid
    assert cl.next_after(1.0).uid == cl.cues[1].uid
    assert cl.prev_before(3.0).uid == cl.cues[0].uid


def test_csv_with_russian_header_and_hour_offset(tmp_path: Path):
    p = tmp_path / "sheet.csv"
    p.write_text(
        "№;Персонаж;ТК вход;ТК выход;Реплика\n"
        "1;АННА;10:00:01:00;10:00:02:12;Где ты был?\n"
        "2;ИВАН;10:00:03:00;;Нигде.\n",
        encoding="cp1251",
    )
    cl = importers.load_cue_list(p, fps=25, video_duration=120.0)
    assert [c.character for c in cl] == ["АННА", "ИВАН"]
    assert cl.cues[0].start == pytest.approx(1.0) and cl.cues[0].end == pytest.approx(2.48)
    assert cl.cues[1].end > cl.cues[1].start  # TC out estimated from the text
    assert cl.cues[1].number == "2"


def test_headerless_table_guessed_by_content(tmp_path: Path):
    p = tmp_path / "s.tsv"
    p.write_text(
        "00:00:01:00\t00:00:02:00\tANNA\tWhere were you all night long?\n"
        "00:00:03:00\t00:00:04:00\tIVAN\tNowhere, I swear it on my life.\n"
        "00:00:05:00\t00:00:06:00\tANNA\tYou are lying to me again.\n",
        encoding="utf-8",
    )
    table = importers.read_script(p)
    assert not table.has_header
    assert table.mapping["start"] == 0 and table.mapping["end"] == 1
    assert table.mapping["text"] == 3 and table.mapping["character"] == 2


def test_xlsx(tmp_path: Path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Cue", "Character", "TC In", "TC Out", "Dialogue"])
    ws.append([1, "ANNA", "00:00:01:00", "00:00:02:00", "Hello there"])
    ws.append([2, "IVAN", "00:00:03:00", "00:00:04:00", "Hi"])
    p = tmp_path / "s.xlsx"
    wb.save(p)
    cl = importers.load_cue_list(p)
    assert [c.number for c in cl] == ["1", "2"]
    assert cl.cues[1].text == "Hi"


def test_roundtrip_and_report(tmp_path: Path):
    cl = CueList([Cue(1.0, 2.0, "a", "X", status="approved", takes=2)], fps=24)
    back = CueList.from_json(cl.to_json())
    assert back.cues[0].status == "approved" and back.fps == 24
    importers.export_report(back, tmp_path / "r.csv")
    assert "approved" in (tmp_path / "r.csv").read_text(encoding="utf-8-sig")


def test_wipe_follows_the_original_voice():
    sr = 16000
    t = np.arange(int(sr * 2.0)) / sr
    x = np.zeros_like(t, dtype=np.float32)
    x[t < 0.8] = 0.3 * np.sin(2 * np.pi * 220 * t[t < 0.8])  # talking, then silence
    curve = karaoke.speech_curve(x, sr, 0.0, 2.0)
    assert curve is not None
    # most of the line is already covered when the voice stops at 0.8 s
    assert karaoke.progress(0.0, 2.0, 0.9, curve) > 0.85
    assert karaoke.progress(0.0, 2.0, 1.0) == pytest.approx(0.5)
    assert karaoke.chars_spoken("ab cd", 1.0) == 5
    assert karaoke.chars_spoken("ab cd", 0.0) == 0
