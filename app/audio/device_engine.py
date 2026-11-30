"""Live audio engine (PortAudio via sounddevice).

One full-duplex stream plays the timeline mix and captures the microphone at
the same time. Threads:

* PortAudio callback — copies pre-rendered blocks to the output, measures
  levels, hands input blocks (tagged with their timeline position) to the writer.
* render thread — mixes tracks through the processing chain a little ahead.
* writer thread — streams the take straight to a WAV file on disk.

The UI never blocks on audio: it polls ``position_sec()``, ``take_meters()``
and ``poll_events()`` from a timer.

Latency compensation: each input block is placed on the timeline at the
position that was *audible* when it was captured (PortAudio's ADC/DAC
timestamps, or the stream's reported latency), plus a user offset.
"""
from __future__ import annotations

import collections
import os
import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

import numpy as np

from app.audio.audiofile import StreamingTakeWriter
from app.audio.engine import countdown_beeps, generate_beep
from app.dsp.render import BlockRenderer, MixSnapshot

# PortAudio's ASIO host API ships in sounddevice's Windows wheels but is only
# loaded when this is set before the first ``import sounddevice``.
os.environ.setdefault("SD_ENABLE_ASIO", "1")

CALLBACK_BLOCK = 512  # default; the buffer setting picks 128 / 256 / 512
RENDER_BLOCK = 2048
AHEAD_SAMPLES = 6144  # rendered audio queued ahead of the device (~128 ms at 48 kHz)
BLOCK_FOR_LATENCY = {"high": 512, "low": 256, "lowest": 128}

MONITOR_OFF = "off"
MONITOR_DIRECT = "direct"
MONITOR_PROCESSED = "processed"


class EngineError(RuntimeError):
    pass


@dataclass
class DeviceChoice:
    hostapi: str = "auto"  # "auto" or a PortAudio host API name
    input_name: Optional[str] = None  # None = host API default
    output_name: Optional[str] = None
    latency: str = "high"  # "high" (safe) | "low" | "lowest"
    latency_offset_ms: float = 0.0  # user fine-tune: positive moves recordings earlier
    input_channel: int = 1  # 1-based channel of the input device that carries the mic


@dataclass
class RecordingResult:
    start_sec: float
    path: Path
    frames: int
    overflows: int = 0
    cycle_len: Optional[int] = None  # cycle recording: samples per pass (file holds consecutive passes)


@dataclass
class _Recording:
    start_sample: int  # in *linear* (monotonic) samples — equals timeline samples unless looping
    path: Path
    end_sample: Optional[int] = None
    cycle: Optional[Tuple[int, int]] = None  # loop (timeline samples) for cycle recording
    writer: Optional[StreamingTakeWriter] = None
    written: int = 0
    last_input_end: int = 0
    queue: "queue.Queue" = field(default_factory=queue.Queue)
    thread: Optional[threading.Thread] = None
    done: threading.Event = field(default_factory=threading.Event)
    error: Optional[str] = None


def list_devices() -> dict:
    """{'hostapis': [names], 'inputs': [(hostapi, name)], 'outputs': [(hostapi, name)]}"""
    import sounddevice as sd

    apis = [h["name"] for h in sd.query_hostapis()]
    inputs, outputs = [], []
    for dev in sd.query_devices():
        api = apis[dev["hostapi"]]
        if dev["max_input_channels"] > 0:
            inputs.append((api, dev["name"]))
        if dev["max_output_channels"] > 0:
            outputs.append((api, dev["name"]))
    return {"hostapis": apis, "inputs": inputs, "outputs": outputs}


class AudioEngine:
    def __init__(self, sample_rate: int = 48000) -> None:
        self.sr = sample_rate
        self.choice = DeviceChoice()
        self._stream = None
        self._has_input = False
        self._out_channels = 2
        self._lock = threading.Lock()

        # transport state (guarded by _lock where it matters)
        self._epoch = 0
        self._playing = False
        self._start_sample = 0
        self._loop: Optional[Tuple[int, int]] = None
        self._snapshot: Optional[MixSnapshot] = None
        self._pending_snapshot: Optional[MixSnapshot] = None
        self._stop_after: Optional[int] = None  # auto-stop (punch-out + post-roll)
        self._beeps: List[Tuple[int, np.ndarray]] = []

        self._blocks: collections.deque = collections.deque()
        self._cb_pos: Optional[int] = None
        self._cb_epoch = -1
        self._in_col = 0
        self.block = CALLBACK_BLOCK
        # input monitoring (hear the mic in the headphones): (mode, processor or None)
        self._monitor: Tuple[str, object] = (MONITOR_OFF, None)
        self.monitor_gain = 1.0

        self._recording: Optional[_Recording] = None
        self._overflows = 0
        self._underflows = 0

        self._in_peak = 0.0
        self._out_peak = 0.0
        self._events: collections.deque = collections.deque()

        self._render_wake = threading.Event()
        self._alive = True
        self._render_thread = threading.Thread(target=self._render_loop, name="vox-render", daemon=True)
        self._render_thread.start()

    # ------------------------------------------------------------------ devices
    def configure(self, choice: DeviceChoice) -> None:
        was_open = self._stream is not None
        need_input = self._has_input
        self.close()
        self.choice = choice
        if was_open:
            self.open(need_input=need_input)

    def _resolve_devices(self, sd):
        apis = sd.query_hostapis()
        api_names = [h["name"] for h in apis]
        api_index = None
        if self.choice.hostapi and self.choice.hostapi != "auto" and self.choice.hostapi in api_names:
            api_index = api_names.index(self.choice.hostapi)
        elif self.choice.hostapi == "auto":
            for name in ("Windows WASAPI", "Core Audio", "ALSA"):
                if name in api_names:
                    api_index = api_names.index(name)
                    break
        devices = sd.query_devices()

        def pick(name: Optional[str], kind: str) -> Optional[int]:
            key = "max_input_channels" if kind == "input" else "max_output_channels"
            if name:
                for i, dev in enumerate(devices):
                    if dev["name"] == name and dev[key] > 0 and (api_index is None or dev["hostapi"] == api_index):
                        return i
            if api_index is not None:
                idx = apis[api_index]["default_input_device" if kind == "input" else "default_output_device"]
                if idx is not None and idx >= 0:
                    return idx
            default = sd.default.device[0 if kind == "input" else 1]
            return default if default is not None and default >= 0 else None

        return api_index, pick(self.choice.input_name, "input"), pick(self.choice.output_name, "output")

    def open(self, need_input: bool = True) -> None:
        if self._stream is not None and (self._has_input or not need_input):
            return
        self.close()
        try:
            import sounddevice as sd
        except Exception as exc:  # pragma: no cover - import guard
            raise EngineError(f"sounddevice is not installed: {exc}") from exc

        api_index, in_dev, out_dev = self._resolve_devices(sd)
        if out_dev is None:
            raise EngineError("No audio output device found")
        extra = None
        if api_index is not None and sd.query_hostapis()[api_index]["name"] == "Windows WASAPI":
            try:
                ws = sd.WasapiSettings(auto_convert=True)
                extra = (ws, ws)
            except TypeError:
                extra = None
        out_info = sd.query_devices(out_dev)
        self._out_channels = max(1, min(2, int(out_info["max_output_channels"])))
        latency = "high" if self.choice.latency == "high" else "low"
        self.block = BLOCK_FOR_LATENCY.get(self.choice.latency, CALLBACK_BLOCK)

        api_name = sd.query_hostapis()[api_index]["name"] if api_index is not None else ""
        want_ch = max(1, int(self.choice.input_channel or 1))
        attempts = []
        if need_input and in_dev is not None:
            max_in = int(sd.query_devices(in_dev)["max_input_channels"])
            want_ch = min(want_ch, max(1, max_in))
            if api_name == "ASIO":
                # ASIO: open just the wanted channel via a channel selector
                try:
                    asio_in = sd.AsioSettings(channel_selectors=[want_ch - 1])
                    attempts.append(("duplex", 1, (asio_in, None), 0))
                except Exception:
                    pass
            attempts.append(("duplex", want_ch, extra, want_ch - 1))
            if want_ch == 1:
                attempts.append(("duplex", 2, extra, 0))
        attempts.append(("output", 0, extra, 0))
        last_error = None
        for mode, in_ch, extra, in_col in attempts:
            try:
                if mode == "duplex":
                    stream = sd.Stream(
                        samplerate=self.sr,
                        blocksize=self.block,
                        device=(in_dev, out_dev),
                        channels=(in_ch, self._out_channels),
                        dtype="float32",
                        latency=latency,
                        extra_settings=extra,
                        callback=self._callback_duplex,
                    )
                    self._has_input = True
                    self._in_col = in_col
                else:
                    stream = sd.OutputStream(
                        samplerate=self.sr,
                        blocksize=self.block,
                        device=out_dev,
                        channels=self._out_channels,
                        dtype="float32",
                        latency=latency,
                        extra_settings=extra[1] if extra else None,
                        callback=self._callback_output,
                    )
                    self._has_input = False
                stream.start()
                self._stream = stream
                break
            except Exception as exc:
                last_error = exc
                self._stream = None
        if self._stream is None:
            raise EngineError(f"Could not open audio device: {last_error}")
        if need_input and not self._has_input:
            self._events.append(f"no_input:{last_error}" if last_error else "no_input")

    def close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        self._has_input = False

    @property
    def is_open(self) -> bool:
        return self._stream is not None

    @property
    def has_input(self) -> bool:
        return self._has_input

    def latency_info(self) -> Tuple[float, float]:
        """(input, output) latency in seconds as reported by the device."""
        if self._stream is None:
            return 0.0, 0.0
        lat = self._stream.latency
        if isinstance(lat, (tuple, list)):
            return float(lat[0]), float(lat[1])
        return 0.0, float(lat)

    def device_description(self) -> str:
        if self._stream is None:
            return "audio off"
        try:
            import sounddevice as sd

            dev = self._stream.device
            if isinstance(dev, (tuple, list)):
                names = [sd.query_devices(d)["name"] for d in dev]
                return f"in: {names[0]} · out: {names[1]}"
            return f"out: {sd.query_devices(dev)['name']}"
        except Exception:
            return "audio on"

    # ------------------------------------------------------------------ transport
    def start_playback(self, snapshot: MixSnapshot, start_sec: float, loop: Optional[Tuple[float, float]] = None) -> None:
        self.open(need_input=False)
        self._begin(snapshot, int(round(start_sec * self.sr)), loop=loop)

    def start_recording(
        self,
        snapshot: MixSnapshot,
        record_start_sec: float,
        path: Path,
        *,
        preroll_sec: float = 3.0,
        beeps: bool = True,
        punch_out_sec: Optional[float] = None,
        postroll_sec: float = 0.5,
        cycle: Optional[Tuple[float, float]] = None,
    ) -> None:
        """Record from *record_start_sec*. With *cycle* = (loop_in, loop_out) the loop repeats
        and the input is captured continuously; every pass becomes a take (see ``cycle_len``)."""
        self.open(need_input=True)
        if not self._has_input:
            raise EngineError("No microphone available (input device could not be opened)")
        sr = self.sr
        rec_start = int(round(record_start_sec * sr))
        if cycle is not None:
            record_start_sec = cycle[0]
            punch_out_sec = None
            rec_start = int(round(cycle[0] * sr))
        rec = _Recording(start_sample=rec_start, path=path)
        if cycle is not None:
            rec.cycle = (rec_start, int(round(cycle[1] * sr)))
        rec.writer = StreamingTakeWriter(path, sr)
        if punch_out_sec is not None:
            rec.end_sample = int(round(punch_out_sec * sr))
        rec.thread = threading.Thread(target=self._writer_loop, args=(rec,), name="vox-writer", daemon=True)
        rec.thread.start()
        beep_list: List[Tuple[int, np.ndarray]] = []
        if beeps and preroll_sec >= 1.0:
            for t_sec, freq in countdown_beeps(record_start_sec, preroll_sec):
                beep_list.append((int(round(t_sec * sr)), generate_beep(sr, freq=freq, duration=0.1)))
        stop_after = None
        if rec.end_sample is not None:
            stop_after = rec.end_sample + int(postroll_sec * sr)
        self._overflows = 0
        self._recording = rec
        self._begin(snapshot, rec_start - int(round(preroll_sec * sr)), loop=cycle, beeps=beep_list, stop_after=stop_after)

    def _begin(self, snapshot, start_sample, *, loop=None, beeps=None, stop_after=None) -> None:
        with self._lock:
            self._epoch += 1
            self._snapshot = snapshot
            self._pending_snapshot = None
            self._start_sample = start_sample
            self._loop = (int(round(loop[0] * self.sr)), int(round(loop[1] * self.sr))) if loop else None
            self._beeps = beeps or []
            self._stop_after = stop_after
            self._blocks.clear()
            self._cb_pos = None
            self._playing = True
        self._render_wake.set()

    def stop(self) -> Optional[RecordingResult]:
        """Stop the transport; finalize and return the recording if one was running."""
        with self._lock:
            self._playing = False
            self._epoch += 1
            self._blocks.clear()
        rec, self._recording = self._recording, None
        if rec is None:
            return None
        if rec.end_sample is None:
            rec.end_sample = max(rec.start_sample, rec.last_input_end)
        rec.queue.put(None)
        if rec.thread is not None:
            rec.thread.join(timeout=5.0)
        if rec.writer is not None:
            rec.writer.close()
        if rec.error:
            raise EngineError(f"Recording failed: {rec.error}")
        return RecordingResult(
            start_sec=rec.start_sample / self.sr,
            path=rec.path,
            frames=rec.written,
            overflows=self._overflows,
            cycle_len=(rec.cycle[1] - rec.cycle[0]) if rec.cycle else None,
        )

    def set_input_monitor(self, mode: str, processor=None) -> None:
        """Hear the microphone: off, direct (dry) or through *processor* (``.process(block)``).

        Runs inside the audio callback, so the processor must be cheap and have
        (near) zero latency — see ``app.dsp.realtime.MonitorChain``.
        """
        if mode == MONITOR_PROCESSED and processor is None:
            mode = MONITOR_DIRECT
        self._monitor = (mode, processor if mode == MONITOR_PROCESSED else None)

    @property
    def monitor_mode(self) -> str:
        return self._monitor[0]

    def monitor_latency_ms(self) -> float:
        """Mic-to-headphones delay: device input + output latency (+ chain look-ahead)."""
        lin, lout = self.latency_info()
        extra = 0
        proc = self._monitor[1]
        if proc is not None:
            extra = int(getattr(proc, "latency", 0))
        return (lin + lout) * 1000.0 + extra / self.sr * 1000.0

    def set_loop(self, loop: Optional[Tuple[float, float]]) -> None:
        with self._lock:
            self._loop = (int(round(loop[0] * self.sr)), int(round(loop[1] * self.sr))) if loop else None

    def update_snapshot(self, snapshot: MixSnapshot) -> None:
        """Timeline or processing changed: swap the mix (heard within ~0.15 s)."""
        with self._lock:
            if self._playing:
                self._pending_snapshot = snapshot
            self._snapshot = snapshot
        self._render_wake.set()

    @property
    def is_playing(self) -> bool:
        return self._playing

    @property
    def is_recording(self) -> bool:
        return self._recording is not None

    def recording_span(self) -> Optional[Tuple[float, float]]:
        rec = self._recording
        if rec is None:
            return None
        if rec.cycle is not None:
            length = max(1, rec.cycle[1] - rec.cycle[0])
            return rec.cycle[0] / self.sr, (rec.cycle[0] + rec.written % length) / self.sr
        end = max(rec.start_sample, rec.start_sample + rec.written)
        return rec.start_sample / self.sr, end / self.sr

    def cycle_pass(self) -> Optional[int]:
        """1-based number of the pass being recorded (cycle recording only)."""
        rec = self._recording
        if rec is None or rec.cycle is None:
            return None
        return 1 + rec.written // max(1, rec.cycle[1] - rec.cycle[0])

    def position_sec(self) -> float:
        """Timeline position currently heard (output latency compensated)."""
        pos = self._cb_pos
        if pos is None or self._cb_epoch != self._epoch:
            return self._start_sample / self.sr
        out_lat = self.latency_info()[1]
        return (pos - out_lat * self.sr) / self.sr

    def take_meters(self) -> Tuple[float, float]:
        a, b = self._in_peak, self._out_peak
        self._in_peak = 0.0
        self._out_peak = 0.0
        return a, b

    def poll_events(self) -> List[str]:
        out = []
        while self._events:
            out.append(self._events.popleft())
        return out

    def shutdown(self) -> None:
        if self._recording is not None:
            try:
                self.stop()
            except Exception:
                pass
        self._alive = False
        self._render_wake.set()
        self.close()

    # ------------------------------------------------------------------ render thread
    def _render_loop(self) -> None:
        renderer: Optional[BlockRenderer] = None
        epoch = -1
        linear = 0  # monotonic sample counter of the rendered stream (recording positions)
        while self._alive:
            if not self._playing:
                renderer = None
                self._render_wake.wait(0.05)
                self._render_wake.clear()
                continue
            with self._lock:
                cur_epoch = self._epoch
                snapshot = self._snapshot
                pending = self._pending_snapshot
                self._pending_snapshot = None
                loop = self._loop
                start = self._start_sample
                stop_after = self._stop_after
                beeps = self._beeps
            if snapshot is None:
                time.sleep(0.01)
                continue
            try:
                if cur_epoch != epoch or renderer is None:
                    renderer = BlockRenderer(snapshot, start)
                    epoch = cur_epoch
                    linear = start
                elif pending is not None:
                    renderer.replace_snapshot(pending)
                if len(self._blocks) * self.block >= AHEAD_SAMPLES:
                    self._render_wake.wait(0.004)
                    self._render_wake.clear()
                    continue
                pos = renderer.pos
                n = RENDER_BLOCK
                rec = self._recording
                looping = (
                    loop is not None
                    and loop[1] - loop[0] >= self.block
                    and (rec is None or rec.cycle is not None)
                )
                wrap_at = None
                if looping and pos >= loop[1]:
                    renderer.seek(loop[0])
                    pos = loop[0]
                if looping and pos < loop[1] < pos + n:
                    # wrap exactly at the loop end: [pos, loop_out) then [loop_in, ...)
                    wrap_at = loop[1] - pos
                    head = renderer.render(wrap_at)
                    renderer.seek(loop[0])
                    block = np.concatenate([head, renderer.render(n - wrap_at)])
                else:
                    block = renderer.render(n)
                if wrap_at is None:
                    for b_pos, beep in beeps:
                        a = max(pos, b_pos)
                        e = min(pos + n, b_pos + len(beep))
                        if e > a:
                            block[a - pos : e - pos] += beep[a - b_pos : e - b_pos]
                if cur_epoch != self._epoch:
                    continue  # transport restarted while rendering
                cb = self.block
                for i in range(0, n, cb):
                    tl = pos + i if wrap_at is None or i < wrap_at else loop[0] + (i - wrap_at)
                    self._blocks.append((cur_epoch, tl, linear + i, block[i : i + cb]))
                linear += n
                if stop_after is not None and pos + n >= stop_after:
                    with self._lock:
                        if self._stop_after == stop_after and cur_epoch == self._epoch:
                            self._stop_after = None
                            self._events.append("auto_stop")
            except Exception as exc:  # never kill the thread silently
                self._events.append(f"render_error:{exc}")
                time.sleep(0.05)

    # ------------------------------------------------------------------ callbacks
    def _next_output(self, frames: int) -> Tuple[np.ndarray, Optional[int]]:
        epoch = self._epoch
        while self._blocks:
            b_epoch, b_pos, b_lin, block = self._blocks.popleft()
            if b_epoch != epoch:
                continue
            if len(block) != frames:
                block = np.resize(block, frames)
            self._cb_pos = b_pos
            self._cb_epoch = b_epoch
            self._render_wake.set()
            return block, b_lin
        if self._playing:
            self._render_wake.set()
        return np.zeros(frames, dtype=np.float32), None

    def _write_output(self, outdata: np.ndarray, frames: int) -> Optional[int]:
        """Fill the output; returns the *linear* sample position of the block (None = silence)."""
        if self._playing:
            block, pos = self._next_output(frames)
        else:
            block, pos = np.zeros(frames, dtype=np.float32), None
        outdata[:] = block[:, None]
        peak = float(np.max(np.abs(block))) if frames else 0.0
        if peak > self._out_peak:
            self._out_peak = peak
        return pos

    def _callback_output(self, outdata, frames, time_info, status) -> None:
        if status.output_underflow:
            self._underflows += 1
        self._write_output(outdata, frames)

    def _callback_duplex(self, indata, outdata, frames, time_info, status) -> None:
        if status.input_overflow:
            self._overflows += 1
        if status.output_underflow:
            self._underflows += 1
        pos = self._write_output(outdata, frames)
        mic = indata[:, self._in_col] if indata.shape[1] > self._in_col else indata[:, 0]
        peak = float(np.max(np.abs(mic))) if frames else 0.0
        if peak > self._in_peak:
            self._in_peak = peak
        mode, proc = self._monitor
        if mode != MONITOR_OFF and frames:
            try:
                if proc is not None and frames % 32 == 0:
                    heard = proc.process(mic)
                else:
                    heard = mic
                if self.monitor_gain != 1.0:
                    heard = heard * np.float32(self.monitor_gain)
                outdata += np.asarray(heard, dtype=np.float32)[:, None]
                np.clip(outdata, -1.0, 1.0, out=outdata)
            except Exception as exc:  # never let monitoring kill the stream
                self._monitor = (MONITOR_DIRECT, None)
                self._events.append(f"monitor_error:{exc}")
        rec = self._recording
        if rec is None or pos is None:
            return
        # timeline position of the first input sample = what was audible when it was captured
        try:
            delta = float(time_info.outputBufferDacTime - time_info.inputBufferAdcTime)
        except Exception:
            delta = 0.0
        if not (0.0 < delta < 2.0):
            lin, lout = self.latency_info()
            delta = lin + lout
        delta += self.choice.latency_offset_ms / 1000.0
        in_pos = pos - int(round(delta * self.sr))
        rec.last_input_end = in_pos + frames
        rec.queue.put((in_pos, mic.copy()))

    # ------------------------------------------------------------------ writer thread
    def _writer_loop(self, rec: _Recording) -> None:
        try:
            while True:
                item = rec.queue.get()
                if item is None:
                    # drain what is already queued, then finish
                    while True:
                        try:
                            nxt = rec.queue.get_nowait()
                        except queue.Empty:
                            break
                        if nxt is not None:
                            self._write_chunk(rec, *nxt)
                    break
                self._write_chunk(rec, *item)
        except Exception as exc:
            rec.error = str(exc)
        finally:
            rec.done.set()

    def _write_chunk(self, rec: _Recording, in_pos: int, data: np.ndarray) -> None:
        start = rec.start_sample
        end = rec.end_sample
        a = max(in_pos, start + rec.written)
        b = in_pos + len(data)
        if end is not None:
            b = min(b, end)
        if b <= a:
            return
        expected = start + rec.written
        if a > expected:  # dropped input: keep sync with silence
            gap = np.zeros(a - expected, dtype=np.float32)
            rec.writer.write(gap)
            rec.written += len(gap)
        rec.writer.write(data[a - in_pos : b - in_pos])
        rec.written += b - a


__all__ = [
    "AudioEngine",
    "DeviceChoice",
    "RecordingResult",
    "EngineError",
    "list_devices",
    "MONITOR_OFF",
    "MONITOR_DIRECT",
    "MONITOR_PROCESSED",
]
