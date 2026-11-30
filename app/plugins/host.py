"""VST3 plugin hosting (via Spotify's ``pedalboard``, which wraps JUCE).

Rules imposed by JUCE / pedalboard:

* plugins must be **loaded** on the main (GUI) thread;
* the plugin **editor** must be shown on the main thread. ``show_editor`` runs
  its own Windows message loop, which also keeps dispatching Qt's messages, so
  the app (timers, meters, audio threads) keeps running while it is open;
* audio may be processed from any thread with ``reset=False``.

Live monitoring uses one instance per insert slot (the one whose editor the
user tweaks). Offline export gets fresh instances restored from the saved state,
so it never fights the live render thread over the same plugin.
"""
from __future__ import annotations

import base64
import os
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np


def pedalboard_available() -> bool:
    try:
        import pedalboard  # noqa: F401
    except Exception:
        return False
    return True


# ---------------------------------------------------------------------------- model
@dataclass
class PluginSlot:
    """One insert on a track. Pure data — lives in the timeline and the project file."""

    path: str
    name: str = ""
    plugin_name: Optional[str] = None  # sub-plugin inside a multi-plugin .vst3 bundle
    state: Optional[bytes] = None  # plugin-private state blob (raw_state)
    enabled: bool = True
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)

    def to_json(self) -> dict:
        return {
            "uid": self.uid,
            "path": self.path,
            "name": self.name,
            "plugin_name": self.plugin_name,
            "enabled": self.enabled,
            "state": base64.b64encode(self.state).decode("ascii") if self.state else None,
        }

    @classmethod
    def from_json(cls, d: dict) -> "PluginSlot":
        state = d.get("state")
        return cls(
            path=d.get("path", ""),
            name=d.get("name", ""),
            plugin_name=d.get("plugin_name"),
            state=base64.b64decode(state) if state else None,
            enabled=bool(d.get("enabled", True)),
            uid=d.get("uid") or uuid.uuid4().hex,
        )


# ---------------------------------------------------------------------------- scanning
def default_plugin_dirs() -> List[Path]:
    dirs = []
    for env in ("COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)"):
        base = os.environ.get(env)
        if base:
            dirs.append(Path(base) / "VST3")
    local = os.environ.get("LOCALAPPDATA")
    if local:
        dirs.append(Path(local) / "Programs" / "Common" / "VST3")
    seen, out = set(), []
    for d in dirs:
        key = str(d).lower()
        if key not in seen and d.exists():
            seen.add(key)
            out.append(d)
    return out


def find_vst3(dirs: Optional[List[Path]] = None, max_depth: int = 4) -> List[Path]:
    """All ``*.vst3`` bundles/files under *dirs* (bundles are not descended into)."""
    found: List[Path] = []
    for root in dirs or default_plugin_dirs():
        root = Path(root)
        if root.suffix.lower() == ".vst3" and root.exists():
            found.append(root)
            continue
        base_depth = len(root.parts)
        for cur, subdirs, files in os.walk(root):
            depth = len(Path(cur).parts) - base_depth
            keep = []
            for d in subdirs:
                if d.lower().endswith(".vst3"):
                    found.append(Path(cur) / d)
                elif depth < max_depth:
                    keep.append(d)
            subdirs[:] = keep
            for f in files:
                if f.lower().endswith(".vst3"):
                    found.append(Path(cur) / f)
    return sorted(set(found), key=lambda p: p.name.lower())


# ---------------------------------------------------------------------------- instances
class LivePlugin:
    """A loaded plugin wrapped for block processing of a mono track."""

    def __init__(self, slot: PluginSlot, instance, sr: int) -> None:
        self.slot = slot
        self.instance = instance
        self.sr = sr
        self.channels = 1
        self._lock = threading.Lock()
        self._prepared = False
        self.latency = 0
        self._prepare()

    def _prepare(self) -> None:
        """Run one silent block so the plugin reports its latency at our sample rate."""
        zero = np.zeros((1, 256), dtype=np.float32)
        try:
            self.instance.process(zero, self.sr, reset=False)
            self.channels = 1
        except Exception:
            self.instance.process(np.zeros((2, 256), dtype=np.float32), self.sr, reset=False)
            self.channels = 2
        try:
            self.instance.reset()
        except Exception:
            pass
        self.latency = int(getattr(self.instance, "reported_latency_samples", 0) or 0)
        self._prepared = True

    def process(self, x: np.ndarray) -> np.ndarray:
        if len(x) == 0:
            return x
        buf = x.astype(np.float32, copy=False)[None, :]
        if self.channels == 2:
            buf = np.repeat(buf, 2, axis=0)
        with self._lock:
            y = self.instance.process(buf, self.sr, reset=False)
        if y.ndim == 2:
            y = y.mean(axis=0) if y.shape[0] > 1 else y[0]
        y = np.asarray(y, dtype=np.float32)
        if len(y) != len(x):  # defensive: never change the block size
            y = np.resize(y, len(x))
        return y

    def reset(self) -> None:
        with self._lock:
            try:
                self.instance.reset()
            except Exception:
                pass

    def capture_state(self) -> Optional[bytes]:
        try:
            return bytes(self.instance.raw_state)
        except Exception:
            return None


def load_instance(slot: PluginSlot):
    """Load a plugin for *slot* (main thread only) and restore its state."""
    import pedalboard

    kwargs = {"plugin_name": slot.plugin_name} if slot.plugin_name else {}
    inst = pedalboard.load_plugin(slot.path, **kwargs)
    if slot.state:
        try:
            inst.raw_state = slot.state
        except Exception:
            pass
    return inst


def plugin_names(path: str) -> List[str]:
    """Names of the plugins inside a .vst3 file (main thread; loads the module)."""
    import pedalboard

    return list(pedalboard.VST3Plugin.get_plugin_names_for_file(str(path)))


class PluginHost:
    """Owns the live plugin instances, keyed by slot uid."""

    def __init__(self, sr: int) -> None:
        self.sr = sr
        self._live: Dict[str, LivePlugin] = {}
        self._failed: Dict[str, str] = {}
        self.editor_close: Optional[threading.Event] = None

    def live(self, slot: PluginSlot) -> Optional[LivePlugin]:
        lp = self._live.get(slot.uid)
        if lp is not None:
            return lp
        if slot.uid in self._failed:
            return None
        try:
            lp = LivePlugin(slot, load_instance(slot), self.sr)
        except Exception as exc:
            self._failed[slot.uid] = str(exc)
            return None
        self._live[slot.uid] = lp
        return lp

    def error(self, slot: PluginSlot) -> Optional[str]:
        return self._failed.get(slot.uid)

    def fresh(self, slot: PluginSlot) -> Optional[LivePlugin]:
        """A separate instance (for offline export), restored from the slot state."""
        state = self.capture(slot)
        tmp = PluginSlot(path=slot.path, name=slot.name, plugin_name=slot.plugin_name, state=state, uid=slot.uid)
        try:
            return LivePlugin(tmp, load_instance(tmp), self.sr)
        except Exception:
            return None

    def capture(self, slot: PluginSlot) -> Optional[bytes]:
        """Current state of the live instance (falls back to the saved one)."""
        lp = self._live.get(slot.uid)
        if lp is not None:
            state = lp.capture_state()
            if state:
                slot.state = state
        return slot.state

    def capture_all(self, slots: List[PluginSlot]) -> None:
        for slot in slots:
            self.capture(slot)

    def forget(self, uid: str) -> None:
        self._live.pop(uid, None)
        self._failed.pop(uid, None)

    def retain_only(self, uids: set) -> None:
        for uid in list(self._live):
            if uid not in uids:
                self._live.pop(uid, None)

    # ------------------------------------------------------------------ editor
    @property
    def editor_open(self) -> bool:
        return self.editor_close is not None

    def show_editor(self, slot: PluginSlot) -> bool:
        """Open the plugin's own window (blocks in a nested message loop). Main thread only."""
        if self.editor_open:
            return False
        lp = self.live(slot)
        if lp is None:
            raise RuntimeError(self._failed.get(slot.uid, "plugin could not be loaded"))
        self.editor_close = threading.Event()
        try:
            lp.instance.show_editor(self.editor_close)
        finally:
            self.editor_close = None
        self.capture(slot)
        return True

    def close_editor(self) -> None:
        if self.editor_close is not None:
            self.editor_close.set()


__all__ = [
    "PluginSlot",
    "PluginHost",
    "LivePlugin",
    "pedalboard_available",
    "default_plugin_dirs",
    "find_vst3",
    "plugin_names",
    "load_instance",
]
