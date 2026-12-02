"""Read dubbing scripts: subtitles (SRT, WebVTT) and cue sheets (CSV / TSV / Excel).

Cue sheets differ from studio to studio, so columns are recognised by their header
(English, Russian, Ukrainian) or, without a header, by what the cells look like.
The import dialog lets the user correct the guess.
"""
from __future__ import annotations

import csv
import html
import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from app.cues.model import Cue, CueList, estimate_end, looks_like_timecode, parse_timecode
from app.i18n import tr

FIELDS = ("start", "end", "character", "text", "number", "note")
FIELD_LABELS = {
    "start": tr("TC in"), "end": tr("TC out"), "character": tr("Character"), "text": tr("Line (text)"),
    "number": tr("Cue #"), "note": tr("Note"),
}

_SYNONYMS = {
    "start": ("start", "in", "tc in", "tc_in", "tcin", "timecode in", "time in", "timecode", "tc", "begin", "from",
              "start time", "начало", "вход", "тк", "тк вход", "таймкод", "таймкод вход", "початок", "вхід", "тк вхід"),
    "end": ("end", "out", "tc out", "tc_out", "tcout", "timecode out", "time out", "to", "end time", "stop",
            "конец", "выход", "тк выход", "таймкод выход", "кінець", "вихід", "тк вихід"),
    "character": ("character", "char", "role", "speaker", "name", "who", "персонаж", "роль", "герой", "кто", "имя",
                  "хто", "ім'я", "імя"),
    "text": ("text", "line", "dialogue", "dialog", "translation", "script", "subtitle", "текст", "реплика", "перевод",
             "фраза", "репліка", "переклад"),
    "number": ("#", "no", "no.", "num", "number", "cue", "cue #", "cue no", "id", "№", "номер", "n"),
    "note": ("note", "notes", "comment", "comments", "remark", "примечание", "комментарий", "примітка", "коментар"),
}

_SPEAKER = re.compile(r"^\s*(?:\[([^\]]{1,30})\]|([^\s:][^:]{0,28}?))\s*:\s+(.+)$", re.S)
_TAGS = re.compile(r"<[^>]+>|\{\\[^}]*\}")


@dataclass
class ScriptTable:
    """A cue sheet as rows of cells, plus the guessed column mapping."""

    rows: List[List[str]]
    mapping: Dict[str, int] = field(default_factory=dict)  # field -> column index
    has_header: bool = False
    kind: str = "table"  # "table" | "subtitles"
    cues: List[Cue] = field(default_factory=list)  # filled directly for subtitles

    @property
    def n_cols(self) -> int:
        return max((len(r) for r in self.rows), default=0)


# --------------------------------------------------------------------------- helpers
def _clean(text: str) -> str:
    text = html.unescape(_TAGS.sub("", text or ""))
    text = re.sub(r"[ \t]+", " ", text)
    return "\n".join(line.strip() for line in text.strip().splitlines() if line.strip())


def split_speaker(text: str) -> tuple[str, str]:
    """'ANNA: Where were you?' -> ('ANNA', 'Where were you?'); also '[ANNA] ...'."""
    t = text.strip()
    m = re.match(r"^\s*\[([^\]]{1,30})\]\s*(.+)$", t, re.S)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    m = _SPEAKER.match(t)
    if m:
        name = (m.group(1) or m.group(2) or "").strip()
        words = name.split()
        if 0 < len(words) <= 3 and not any(ch.isdigit() for ch in name) and name[:1].isupper():
            return name, m.group(3).strip()
    return "", t


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16"):
        try:
            text = raw.decode(enc)
            if enc == "utf-16" and not raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
                continue
            return text
        except UnicodeDecodeError:
            continue
    return raw.decode("cp1251", errors="replace")


# --------------------------------------------------------------------------- subtitles
_SRT_TIME = re.compile(
    r"(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}|\d{1,2}:\d{2}[,.]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}|\d{1,2}:\d{2}[,.]\d{1,3})"
)


def parse_subtitles(text: str) -> List[Cue]:
    """SRT and WebVTT. Block numbers become cue numbers; 'NAME: text' becomes the character."""
    cues: List[Cue] = []
    blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n"))
    for block in blocks:
        lines = [ln for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        idx = next((i for i, ln in enumerate(lines) if _SRT_TIME.search(ln)), None)
        if idx is None:
            continue
        m = _SRT_TIME.search(lines[idx])
        start, end = parse_timecode(m.group(1)), parse_timecode(m.group(2))
        if start is None or end is None:
            continue
        number = lines[idx - 1].strip() if idx >= 1 and lines[idx - 1].strip().isdigit() else ""
        body = _clean("\n".join(lines[idx + 1:]))
        if not body:
            continue
        character, body = split_speaker(body)
        if not character:
            # a two-speaker subtitle: "- Hi.\n- Hello." stays one cue
            body = body.replace("\n", " ")
        else:
            body = body.replace("\n", " ")
        cues.append(Cue(start=start, end=max(end, start + 0.1), text=body, character=character, number=number))
    return cues


def looks_like_subtitles(text: str) -> bool:
    return len(_SRT_TIME.findall(text[:20000])) >= 1


# --------------------------------------------------------------------------- tables
def _read_csv(text: str) -> List[List[str]]:
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t|")
        delim = dialect.delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in (";", "\t", ",", "|")}
        delim = max(counts, key=counts.get)
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    return [[c.strip() for c in row] for row in reader if any(c.strip() for c in row)]


def _read_xlsx(path: Path) -> List[List]:
    try:
        import openpyxl
    except ImportError as exc:  # pragma: no cover - dependency is in requirements
        raise RuntimeError(tr("Reading Excel files needs the 'openpyxl' package")) from exc
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    try:
        best: List[List] = []
        for ws in wb.worksheets:  # the sheet with the most filled rows is the script
            rows = []
            for row in ws.iter_rows(values_only=True):
                cells = ["" if v is None else v for v in row]
                if any(str(c).strip() for c in cells):
                    rows.append(cells)
            if len(rows) > len(best):
                best = rows
        return best
    finally:
        wb.close()


def _norm_header(cell) -> str:
    s = str(cell).strip().lower()
    s = re.sub(r"[\s_]+", " ", s)
    return s.strip(" :.")


def guess_mapping(rows: List[List]) -> tuple[Dict[str, int], bool]:
    """Recognise columns by header names, or by content when there is no header."""
    if not rows:
        return {}, False
    header = [_norm_header(c) for c in rows[0]]
    mapping: Dict[str, int] = {}
    for fld in FIELDS:
        for i, h in enumerate(header):
            if i in mapping.values():
                continue
            if h in _SYNONYMS[fld]:
                mapping[fld] = i
                break
    if mapping and ("start" in mapping or "text" in mapping):
        _fill_by_content(rows[1:], mapping)
        return mapping, True
    mapping = {}
    _fill_by_content(rows, mapping)
    return mapping, False


def _fill_by_content(rows: List[List], mapping: Dict[str, int]) -> None:
    body = rows[:200]
    if not body:
        return
    n_cols = max(len(r) for r in body)
    used = set(mapping.values())

    def col(i):
        return [r[i] if i < len(r) else "" for r in body]

    tc_cols = [i for i in range(n_cols) if i not in used
               and sum(looks_like_timecode(v) for v in col(i)) >= max(1, 0.6 * len(body))]
    for fld in ("start", "end"):
        if fld not in mapping and tc_cols:
            mapping[fld] = tc_cols.pop(0)
            used.add(mapping[fld])
    if "number" not in mapping:
        for i in range(n_cols):
            if i in used:
                continue
            vals = [str(v).strip() for v in col(i) if str(v).strip()]
            if vals and all(len(v) <= 8 and re.fullmatch(r"[A-Za-zА-Яа-я]{0,4}[-_ ]?\d{1,5}[a-z]?", v) for v in vals):
                mapping["number"] = i
                used.add(i)
                break
    rest = [i for i in range(n_cols) if i not in used]

    def avg_len(i):
        vals = [len(str(v)) for v in col(i) if str(v).strip()]
        return sum(vals) / len(vals) if vals else 0.0

    if "text" not in mapping and rest:
        mapping["text"] = max(rest, key=avg_len)
        rest.remove(mapping["text"])
    if "character" not in mapping and rest:
        # short names that repeat
        def score(i):
            vals = [str(v).strip() for v in col(i) if str(v).strip()]
            if not vals:
                return -1.0
            uniq = len(set(vals)) / len(vals)
            return (1.0 - uniq) * 2 + (1.0 if avg_len(i) <= 20 else 0.0)

        best = max(rest, key=score)
        if score(best) > 0.5:
            mapping["character"] = best
            rest.remove(best)


def read_script(path: Path) -> ScriptTable:
    path = Path(path)
    ext = path.suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        rows = _read_xlsx(path)
        mapping, has_header = guess_mapping(rows)
        return ScriptTable(rows=rows, mapping=mapping, has_header=has_header)
    text = _read_text(path)
    if ext in (".srt", ".vtt") or (ext == ".txt" and looks_like_subtitles(text)):
        cues = parse_subtitles(text)
        rows = [[c.number, c.start, c.end, c.character, c.text] for c in cues]
        return ScriptTable(rows=rows, kind="subtitles", cues=cues,
                           mapping={"number": 0, "start": 1, "end": 2, "character": 3, "text": 4})
    rows = _read_csv(text)
    mapping, has_header = guess_mapping(rows)
    return ScriptTable(rows=rows, mapping=mapping, has_header=has_header)


def cues_from_table(table: ScriptTable, fps: float = 25.0) -> List[Cue]:
    if table.kind == "subtitles":
        return [Cue(**{**c.to_json(), "uid": c.uid}) for c in table.cues]
    m = table.mapping
    if "start" not in m or "text" not in m:
        raise ValueError(tr("Pick at least the TC in and the Line columns"))
    rows = table.rows[1:] if table.has_header else table.rows

    def cell(r, fld):
        i = m.get(fld)
        if i is None or i >= len(r):
            return ""
        return r[i]

    raw = []
    for r in rows:
        start = parse_timecode(cell(r, "start"), fps)
        text = _clean(str(cell(r, "text") or ""))
        if start is None or not text:
            continue
        end = parse_timecode(cell(r, "end"), fps) if "end" in m else None
        character = str(cell(r, "character") or "").strip()
        if not character:
            character, text = split_speaker(text)
        number = cell(r, "number")
        if isinstance(number, float) and number.is_integer():
            number = int(number)
        raw.append(Cue(start=start, end=end if end is not None and end > start else -1.0,
                       text=text.replace("\n", " "), character=character,
                       number=str(number).strip(), note=str(cell(r, "note") or "").strip()))
    raw.sort(key=lambda c: c.start)
    for i, c in enumerate(raw):
        if c.end < 0:
            nxt = raw[i + 1].start if i + 1 < len(raw) else None
            c.end = estimate_end(c.start, c.text, nxt)
    return raw


def suggest_offset(cues: List[Cue], video_duration: Optional[float], fps: float = 25.0) -> float:
    """Scripts often run on the programme clock (01:00:00:00 or 10:00:00:00) while the picture file
    starts at zero. Return the whole hours to subtract, or 0."""
    if not cues:
        return 0.0
    first = min(c.start for c in cues)
    if first < 3600:
        return 0.0
    fps_i = max(1, int(round(fps)))
    # whole timecode hours (at 23.976 one timecode hour is 3603.6 real seconds)
    hours = int(round(first * fps) // (fps_i * 3600)) * 3600 * fps_i / float(fps)
    if video_duration is None or first > video_duration:
        return hours
    return 0.0


def apply_offset(cues: List[Cue], offset: float) -> List[Cue]:
    if offset:
        for c in cues:
            c.start = max(0.0, c.start - offset)
            c.end = max(c.start + 0.1, c.end - offset)
    return cues


def number_cues(cues: List[Cue]) -> None:
    for i, c in enumerate(cues, 1):
        if not c.number:
            c.number = str(i)


def load_cue_list(path: Path, fps: float = 25.0, offset: Optional[float] = None,
                  video_duration: Optional[float] = None) -> CueList:
    """One-call import with automatic guesses (used by tests and drag-and-drop)."""
    table = read_script(path)
    cues = cues_from_table(table, fps)
    off = suggest_offset(cues, video_duration, fps) if offset is None else offset
    apply_offset(cues, off)
    number_cues(cues)
    return CueList(cues, fps=fps, source=str(path), tc_start=off)


def export_report(cues: CueList, path: Path) -> None:
    """A CSV the studio can open in Excel: what is recorded, approved, how many takes."""
    from app.cues.model import format_timecode

    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["#", tr("TC in"), tr("TC out"), tr("Character"), tr("Line"), tr("Status"), tr("Takes"), tr("Note")])
        for c in cues:
            w.writerow([c.number, format_timecode(c.start, cues.fps), format_timecode(c.end, cues.fps),
                        c.character, c.text, tr(c.status), c.takes, c.note])


SCRIPT_FILTER = tr("Scripts and subtitles") + " (*.srt *.vtt *.csv *.tsv *.txt *.xlsx *.xlsm);;" + tr("All files") + " (*)"

__all__ = [
    "ScriptTable", "read_script", "cues_from_table", "guess_mapping", "parse_subtitles", "split_speaker",
    "suggest_offset", "apply_offset", "number_cues", "load_cue_list", "export_report",
    "FIELDS", "FIELD_LABELS", "SCRIPT_FILTER",
]
