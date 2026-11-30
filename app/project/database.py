"""SQLite-backed project storage for .voxproj files.

Audio lives in take files (``<name>_audio/*.wav``) next to the project; the
database stores only references (relative to the project folder when possible).
Projects from the first VOX versions (samples as JSON in ``takes.data_json``)
still load; their audio is moved to files on the next save.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

import numpy as np

from app.plugins.host import PluginSlot
from app.timeline.model import Clip, Marker, Take, Timeline, Track

SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS tracks (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        color TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS clips (
        id INTEGER PRIMARY KEY,
        track_id INTEGER NOT NULL,
        start REAL NOT NULL,
        end REAL NOT NULL,
        FOREIGN KEY(track_id) REFERENCES tracks(id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS takes (
        id INTEGER PRIMARY KEY,
        clip_id INTEGER NOT NULL,
        idx INTEGER NOT NULL,
        start REAL NOT NULL,
        end REAL NOT NULL,
        active INTEGER NOT NULL,
        data_json TEXT NOT NULL,
        FOREIGN KEY(clip_id) REFERENCES clips(id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS markers (
        id INTEGER PRIMARY KEY,
        position REAL NOT NULL,
        name TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS assets (
        id INTEGER PRIMARY KEY,
        path TEXT NOT NULL,
        role TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS fx_chains (
        id INTEGER PRIMARY KEY,
        track_id INTEGER,
        data TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS versions (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """,
]

# columns added after the first schema version: (table, column, ddl)
MIGRATIONS = [
    ("takes", "file", "TEXT"),
    ("takes", "lufs", "REAL"),
    ("tracks", "kind", "TEXT NOT NULL DEFAULT 'audio'"),
    ("tracks", "muted", "INTEGER NOT NULL DEFAULT 0"),
    ("tracks", "solo", "INTEGER NOT NULL DEFAULT 0"),
    ("tracks", "volume_db", "REAL NOT NULL DEFAULT 0"),
    ("tracks", "monitor_processed", "INTEGER NOT NULL DEFAULT 0"),
    ("tracks", "plugins", "TEXT"),
]


@dataclass
class ProjectMeta:
    path: Path
    autosave_slots: int = 5
    autosave_interval_sec: int = 300


def audio_dir_for(project_path: Path) -> Path:
    """Folder holding a project's take files: ``<name>_audio`` next to ``<name>.voxproj``."""
    project_path = Path(project_path)
    return project_path.parent / f"{project_path.stem}_audio"


class ProjectDatabase:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.connection: Optional[sqlite3.Connection] = None
        self.missing_files: list[str] = []

    def connect(self) -> sqlite3.Connection:
        if self.connection is None:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            self.connection = sqlite3.connect(self.path)
            self.connection.row_factory = sqlite3.Row
        return self.connection

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def initialize(self) -> None:
        con = self.connect()
        for stmt in SCHEMA:
            con.execute(stmt)
        for table, column, ddl in MIGRATIONS:
            cols = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
            if column not in cols:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        con.commit()

    # ------------------------------------------------------------------ paths
    @staticmethod
    def _rel(file_path: str, base_dir: Path) -> str:
        p = Path(file_path)
        try:
            return p.resolve().relative_to(base_dir.resolve()).as_posix()
        except ValueError:
            return str(p)

    @staticmethod
    def _abs(stored: str, base_dir: Path) -> Path:
        p = Path(stored)
        return p if p.is_absolute() else (base_dir / p)

    # ------------------------------------------------------------------ timeline
    def save_timeline(
        self, timeline: Timeline, audio_dir: Path, base_dir: Optional[Path] = None, *, collect: bool = False
    ) -> None:
        """Persist the timeline. Takes without a backing file are written to *audio_dir* first.

        File paths are stored relative to *base_dir* (default: the project folder) when possible.
        With *collect*, files living outside *audio_dir* are copied in (Save As / self-contained project).
        """

        from app.audio.audiofile import new_take_path, open_take, write_take

        self.initialize()
        base_dir = Path(base_dir) if base_dir is not None else self.path.parent
        audio_dir = Path(audio_dir)
        copied: dict = {}
        for track in timeline.tracks.values():
            for clip in track.clips:
                for take in clip.takes:
                    if take.source and Path(take.source).exists():
                        src = Path(take.source).resolve()
                        if collect and src.parent != audio_dir.resolve():
                            dst = copied.get(src)
                            if dst is None:
                                audio_dir.mkdir(parents=True, exist_ok=True)
                                dst = audio_dir / src.name
                                if dst.exists():
                                    dst = new_take_path(audio_dir)
                                shutil.copy2(src, dst)
                                copied[src] = dst
                            take.source = str(dst.resolve())
                            take.data = open_take(dst)
                        continue
                    path = new_take_path(Path(audio_dir))
                    write_take(path, take.data, timeline.sample_rate)
                    take.source = str(path.resolve())
                    take.data = open_take(path)  # back the take by its file, free the RAM copy
        con = self.connect()
        cur = con.cursor()
        cur.execute("DELETE FROM tracks")
        cur.execute("DELETE FROM clips")
        cur.execute("DELETE FROM takes")
        cur.execute("DELETE FROM markers")
        for track in timeline.tracks.values():
            plugins = json.dumps([slot.to_json() for slot in track.plugins]) if track.plugins else None
            cur.execute(
                "INSERT INTO tracks(id, name, color, kind, muted, solo, volume_db, monitor_processed, plugins)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    track.id, track.name, track.color, track.kind,
                    int(track.muted), int(track.solo), float(track.volume_db), int(track.monitor_processed),
                    plugins,
                ),
            )
            for clip in track.clips:
                cur.execute(
                    "INSERT INTO clips(id, track_id, start, end) VALUES (?, ?, ?, ?)",
                    (clip.id, track.id, clip.start, clip.end),
                )
                for take in clip.takes:
                    lufs = take.lufs if take.lufs is not None and np.isfinite(take.lufs) else None
                    cur.execute(
                        "INSERT INTO takes(id, clip_id, idx, start, end, active, data_json, file, lufs)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            take.id, clip.id, take.index, take.start, take.end, 1 if take.active else 0, "",
                            self._rel(take.source, base_dir) if take.source else None, lufs,
                        ),
                    )
        for marker in timeline.markers.values():
            cur.execute("INSERT INTO markers(id, position, name) VALUES (?, ?, ?)", (marker.id, marker.position, marker.name))
        cur.execute(
            "INSERT INTO settings(key, value) VALUES('sample_rate', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (json.dumps({"sr": timeline.sample_rate}),),
        )
        con.commit()

    def load_timeline(self, base_dir: Optional[Path] = None) -> Timeline:
        from app.audio.audiofile import open_take

        self.initialize()
        base_dir = Path(base_dir) if base_dir is not None else self.path.parent
        self.missing_files = []
        sr_meta = self.load_setting("sample_rate", {"sr": 48000})
        timeline = Timeline(sample_rate=int(sr_meta.get("sr", 48000)))
        con = self.connect()
        cur = con.cursor()
        for row in cur.execute("SELECT * FROM tracks ORDER BY id"):
            kind = row["kind"] or "audio"
            if row["name"] == "Picture Lock":
                kind = "guide"
            track = Track(
                id=row["id"],
                name=row["name"],
                color=row["color"],
                kind=kind,
                muted=bool(row["muted"]),
                solo=bool(row["solo"]),
                volume_db=float(row["volume_db"] or 0.0),
                monitor_processed=bool(row["monitor_processed"]),
            )
            if row["plugins"]:
                try:
                    track.plugins = [PluginSlot.from_json(d) for d in json.loads(row["plugins"])]
                except (ValueError, TypeError):
                    track.plugins = []
            timeline.tracks[track.id] = track
        timeline._next_track_id = max(timeline.tracks.keys(), default=0) + 1
        clips_by_id = {}
        for row in cur.execute("SELECT id, track_id, start, end FROM clips ORDER BY id"):
            clip = Clip(id=row["id"], track_id=row["track_id"], start=row["start"], end=row["end"])
            timeline.tracks[clip.track_id].clips.append(clip)
            clips_by_id[clip.id] = clip
            timeline._next_clip_id = max(timeline._next_clip_id, clip.id + 1)
        for row in list(cur.execute("SELECT * FROM takes ORDER BY id")):
            source = None
            if row["file"]:
                path = self._abs(row["file"], base_dir)
                if path.exists():
                    data = open_take(path)
                    source = str(path.resolve())
                else:
                    self.missing_files.append(str(path))
                    data = np.zeros(int(max(0.0, row["end"] - row["start"]) * timeline.sample_rate), np.float32)
            else:
                raw = row["data_json"]
                data = np.asarray(json.loads(raw), dtype=np.float32) if raw else np.zeros(0, np.float32)
            take = Take(
                id=row["id"],
                clip_id=row["clip_id"],
                index=row["idx"],
                data=data,
                start=row["start"],
                end=row["end"],
                active=bool(row["active"]),
                source=source,
                lufs=row["lufs"],
            )
            timeline._next_take_id = max(timeline._next_take_id, take.id + 1)
            clip = clips_by_id.get(take.clip_id)
            if clip is not None:
                clip.takes.append(take)
        for row in cur.execute("SELECT id, position, name FROM markers ORDER BY id"):
            marker = Marker(id=row["id"], position=row["position"], name=row["name"])
            timeline.markers[marker.id] = marker
            timeline._next_marker_id = max(timeline._next_marker_id, marker.id + 1)
        return timeline

    # ------------------------------------------------------------------ settings
    def save_setting(self, key: str, value) -> None:
        con = self.connect()
        con.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )
        con.commit()

    def load_setting(self, key: str, default=None):
        con = self.connect()
        cur = con.execute("SELECT value FROM settings WHERE key=?", (key,))
        row = cur.fetchone()
        if row is None:
            return {} if default is None else default
        return json.loads(row[0])


def referenced_audio(timeline: Timeline) -> set:
    out = set()
    for track in timeline.tracks.values():
        for clip in track.clips:
            for take in clip.takes:
                if take.source:
                    out.add(str(Path(take.source).resolve()).lower())
    return out


def unused_audio_files(timeline: Timeline, audio_dir: Path, keep: Iterable[Timeline] = ()) -> list:
    """WAV files in *audio_dir* that neither *timeline* nor any timeline in *keep* references."""
    audio_dir = Path(audio_dir)
    if not audio_dir.exists():
        return []
    used = referenced_audio(timeline)
    for other in keep:
        used |= referenced_audio(other)
    return [p for p in sorted(audio_dir.glob("*.wav")) if str(p.resolve()).lower() not in used]


class AutosaveManager:
    """Rolling autosave slots in ``<project dir>/autosaves``.

    Autosaves are written by the autosave timer only (not by a manual save), and
    recovery is offered only when an autosave is newer than the project file.
    """

    def __init__(self, project_path: Path, slots: int = 5) -> None:
        self.project_path = Path(project_path)
        self.slots = max(5, slots)
        self.autosave_dir = self.project_path.parent / "autosaves"
        self.autosave_dir.mkdir(exist_ok=True)

    def _pattern(self) -> str:
        return f"{self.project_path.stem}-Autosave-*.voxproj"

    def autosave(self, source: Path, index: Optional[int] = None) -> Path:
        if index is None:
            index = self._next_index()
        target = self.autosave_dir / f"{self.project_path.stem}-Autosave-{index}.voxproj"
        shutil.copy2(source, target)
        return target

    def save_timeline(self, timeline: Timeline) -> Path:
        """Write the timeline straight into the next autosave slot (audio goes to the project's audio dir)."""
        target = self.autosave_dir / f"{self.project_path.stem}-Autosave-{self._next_index()}.voxproj"
        if target.exists():
            target.unlink()
        db = ProjectDatabase(target)
        try:
            db.initialize()
            db.save_timeline(timeline, audio_dir_for(self.project_path), base_dir=self.project_path.parent)
        finally:
            db.close()
        return target

    def _next_index(self) -> int:
        existing = list(self.autosave_dir.glob(self._pattern()))
        if not existing:
            return 1
        newest = max(existing, key=lambda p: p.stat().st_mtime)
        try:
            idx = int(newest.stem.split("-")[-1]) + 1
        except ValueError:
            idx = len(existing) + 1
        return 1 if idx > self.slots else idx

    def available(self) -> Iterable[Path]:
        return sorted(self.autosave_dir.glob(self._pattern()), key=lambda p: p.stat().st_mtime)

    def newer_than_project(self) -> Optional[Path]:
        candidates = list(self.available())
        if not candidates:
            return None
        latest = candidates[-1]
        try:
            project_mtime = self.project_path.stat().st_mtime
        except OSError:
            project_mtime = 0.0
        return latest if latest.stat().st_mtime > project_mtime + 1.0 else None


__all__ = ["ProjectDatabase", "ProjectMeta", "AutosaveManager", "audio_dir_for"]
