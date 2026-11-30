# VoiceOverXeaven (VOX)

Desktop app for recording and polishing voice-over: podcasts, audiobooks, and **ADR** (dubbing to picture). Built on PySide6 with a Logic Pro–inspired dark UI and the **Unify** DSP engine (scipy/numpy).

---

## Quick start

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate

pip install -r requirements.txt
python -m app.main
```

**Optional ML isolation (Demucs):** heavier install (~2 GB with PyTorch):

```bash
pip install -r requirements-ml.txt
```

Then enable **ML separation (Demucs)** in the Channel Strip. Without it, HPSS heuristic isolation still works.

**Requirements:** Python 3.10+, **FFmpeg** on PATH (or in `third_party/ffmpeg/`) for MP3 export, video import, and some audio formats. Audio I/O uses PortAudio via `sounddevice` (bundled in the wheel on Windows/macOS).

On Windows you can simply run `start.bat`: it creates the environment on the local disk and installs everything.

---

## How audio works

* **Live engine.** One full-duplex stream plays the timeline mix and records the microphone at the same time (WASAPI by default on Windows; driver, devices and buffer in *Options → Preferences → Audio*).
* **Record until you stop.** `*` starts recording at the playhead, `*` / Space / ■ stops it. Recording starts with a pre-roll (default 3 s) so you hear the cue; the count-in beeps go to your headphones only and never end up in the take.
* **Latency compensated.** Each recorded block is placed where it was *heard*, using the driver's timestamps; a manual offset is available for fine-tuning.
* **Crash-safe takes.** Audio is streamed to a WAV file while you record. Takes live next to the project in `<Project>_audio/`; the `.voxproj` file stores only references. Files are memory-mapped, so hour-long takes don't fill the RAM.
* **Real-time processing.** *Monitor Processed* runs the selected track through the processing chain live — every knob is heard within ~0.15 s, nothing is pre-rendered or cached. Export runs the **same** chain offline, then normalizes loudness, so the export sounds exactly like the monitor.
* **Default project** is `Documents/VOX/Default.voxproj` (always on the local disk). Projects from earlier VOX versions (samples stored inside the project) still open and are converted to take files on the next save.

---

## Interface at a glance

```
┌─────────────────────────────────────────────────────────────┐
│  PICTURE LOCK  (ADR) — video preview, click to scrub        │
├─────────────────────────────────────────────────────────────┤
│  Workflow hint bar                                          │
├──────────────────────────────┬──────────────────────────────┤
│  Arrange view                │  Channel Strip               │
│  • waveforms + take lanes    │  • Match EQ + Picture Lock   │
│  • loop region (orange)      │  • Noise print / Demucs ML   │
│  • playhead, markers         │  • Deverb / gate             │
├──────────────────────────────┴──────────────────────────────┤
│  Transport: ■ ▶ ● R  Blade Marker  [ ] ↻ P                  │
└─────────────────────────────────────────────────────────────┘
```

| Area | What it does |
|------|----------------|
| **Start screen** | Pick workflow (Podcast / Audiobook / **ADR**) and voice preset |
| **Arrange view** | Timeline; click take lanes **A/B/C** to comp; loop region highlighted |
| **Channel Strip** | Processing; **Use Picture Lock as Reference** for ADR Match EQ |
| **Transport bar** | `[` loop in, `]` loop out, `\` toggle loop, **P** punch-in, IN/OUT level meters (red LED = clipping, click to reset) |
| **Track header** | **R** arm (opens the mic, IN meter shows level), **M** mute, **S** solo |
| **Picture Lock** | Video preview; **click video** to move playhead |

First launch shows a **Quick tour** (View → Quick Tour to replay).

---

## Workflows

### Podcast
1. Select **Voice** track → **R** (arm) → check the IN meter (peaks around −12…−6 dBFS)
2. **Record** (`*`) → speak → `*` to stop
3. **Monitor Processed** and adjust the knobs while it plays → **Export** (WAV/FLAC/MP3, −23 LUFS)

### Audiobook
- Longer takes, gate/deverb defaults
- **Blade (B)** · click take lanes or **L** to cycle

### ADR (dub to picture)
1. Start → **ADR — dub to picture**
2. **Import Video** → click picture to scrub playhead
3. Set loop **`[` / `]`**, toggle **`\\`**, rehearse line
4. **Capture @ Playhead** on noise-only moment
5. Arm **Dialog** → **P** punch-in (pre-roll, records the loop region, stops by itself; the result is a new take, the old one stays in the lanes) or **`*`** free take
6. **Use Picture Lock as Reference** → Match EQ
7. **Export**

---

## Hotkeys (defaults)

| Action | Key |
|--------|-----|
| Play / Pause | Space |
| Record / stop recording | `*` |
| Punch-in (loop region, auto stop) | P |
| Arm track | R |
| Blade | B |
| Marker | M |
| Loop in / out | `[` / `]` |
| Toggle loop | `\` |
| Cycle takes | L |
| Undo / Redo | Ctrl+Z / Ctrl+Shift+Z |
| Save / Export | Ctrl+S / Ctrl+E |

Remap in **Options → Preferences → Hotkeys**.

---

## Processing (Channel Strip)

| Control | Purpose |
|---------|---------|
| **Match** | Spectral EQ toward reference (*Options → Set Reference* or Picture Lock button) |
| **Capture @ Playhead** | ~0.5 s noise sample for profile denoise |
| **Isolate** (knob) | Live HPSS heuristic in the chain |
| **Isolate take → new take** | Offline extraction of the take at the playhead — Demucs ML if `requirements-ml.txt` is installed, HPSS otherwise |
| **Bypass FX** | Raw signal for comparison |

Presets: Male/Female Low/High + **ADR / Dialog**.

Settings: `~/.vox/settings.json`

---

## Audio I/O

| Action | Formats |
|--------|---------|
| **Import audio** | WAV, FLAC, MP3, OGG, M4A |
| **Import video** | MP4, MOV, MKV, AVI, WebM |
| **Export** | WAV/FLAC 24-bit, MP3 (−23 LUFS, ≤ −1 dBTP). Exports the whole project (or the loop region when loop is on); guide/Picture Lock audio is never included |

---

## Development

```bash
pytest          # unit tests
```

Key modules:

| Path | Role |
|------|------|
| `app/ui/` | Shell, arrange view, transport, quick tour |
| `app/timeline/undo.py` | Undo/redo stack |
| `app/dsp/realtime.py` | Streaming processing chain (live monitor = export) |
| `app/dsp/render.py` | Timeline mixer (live blocks and offline export) |
| `app/dsp/loudness.py` | BS.1770 loudness, true peak, normalization |
| `app/dsp/pipeline.py` | Channel-strip settings → chain parameters, match EQ |
| `app/dsp/ml_separation.py` | Optional Demucs vocals (offline) |
| `app/audio/device_engine.py` | Live audio engine (sounddevice): playback + recording |
| `app/audio/engine.py` | Take commit / punch-in logic, count-in |
| `app/audio/audiofile.py` | Take files (float WAV, memory-mapped) |
| `app/legacy/unify/` | Original UnifyAudio core |

---

## Credits

- **Unify Audio** — `app/legacy/unify/`
- **Demucs** (optional) — Meta AI, vocal separation
- **FFmpeg** — [ffmpeg.org](https://ffmpeg.org/)
- **PySide6**, **numpy**, **scipy**, **soundfile**, **pyloudnorm**
