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

* **Live engine.** One full-duplex stream plays the timeline mix and records the microphone at the same time (WASAPI by default on Windows; **ASIO** for audio interfaces; driver, devices, input channel and buffer in *Options → Preferences → Audio*).
* **Record until you stop.** `*` starts recording at the playhead, `*` / Space / ■ stops it. Recording starts with a pre-roll (default 3 s) so you hear the cue; the count-in beeps go to your headphones only and never end up in the take.
* **Latency compensated.** Each recorded block is placed where it was *heard*, using the driver's timestamps; a manual offset is available for fine-tuning.
* **Crash-safe takes.** Audio is streamed to a WAV file while you record. Takes live next to the project in `<Project>_audio/`; the `.voxproj` file stores only references. Files are memory-mapped, so hour-long takes don't fill the RAM.
* **Real-time processing.** *Monitor Processed* runs the selected track through the processing chain live — every knob is heard within ~0.15 s, nothing is pre-rendered or cached. Export runs the **same** chain offline, then normalizes loudness, so the export sounds exactly like the monitor.
* **Hear yourself while recording.** *Hear mic* in the Channel Strip: **Direct** (dry) or **Processed** — the armed track's EQ, gate/compressor/limiter and zero-latency plug-ins, computed right inside the audio callback (≈0.6 ms per block). Denoise, isolation and de-reverb need look-ahead, so they are heard on playback and export, not in the headphones. The take itself is always recorded dry. For the shortest delay use **ASIO** with the **Lowest** (128-sample) buffer.
* **Lip sync (Sync tab).** Importing a video builds a proxy and reads the lips on screen (Google MediaPipe Face Landmarker, runs locally, cached per video): the *Lip flaps* lane shows how open the speaking mouth is and marks every lip closure (p / b / m). **Align clip** makes a new, time-warped take — *same language* matches the dub to the original voice syllable by syllable (DTW + WSOLA, pitch untouched, like VocALign); *other language* moves and gently stretches phrases (0.75×–1.33×) to start and stop with the mouths and/or the original phrasing. **Check sync** grades every phrase in video frames (≤ 1 frame good, ≤ 3 close) against the original voice, or against the lips when the guide is silent. Clips nudge by one frame with Alt+← / Alt+→. Streamers (a white band ending in a flash on the cue frame) run across the picture before each take, with timecode burn-in and a REC badge.
* **Dubbing script (Script tab).** *File → Import Script* reads subtitles (SRT, WebVTT) or a studio cue sheet (Excel, CSV/TSV — columns are recognised by their English, Russian or Ukrainian headers, or by content; the import dialog shows the guess, the frame rate and the programme start, e.g. 10:00:00:00, with a preview). Every line gets a block on the timeline's *Script* lane and a card in the list: timecode, character colour, status (to do / recorded / approved) and number of takes. Filter by character to record one actor, search, hide approved lines. Click a line to go to it, double-click (or Enter) to loop and rehearse it, **Record line** records it once with pre-roll; a take marks the lines it covers as recorded. The line runs over the picture with a wipe that follows the original actor's voice (pauses included), the next line appears with a countdown, and streamers run before every line. PgUp / PgDown jump between lines, ← / → step one frame, Shift+← / → one second. *⋯ → Export status report* writes a CSV for the studio.
* **Deliver to the mix.** *File → Deliver to the Mix* writes every recorded line as its own Broadcast WAV (24-bit, not normalised) stamped with its timecode, with handles (1 s by default) before and after, so the mixer can extend the edit. Lines are split in the silence between them; a track named after a character only delivers that character's lines. Alternatively one file per clip, or one full-length stem per track. Sound as heard (channel strip, plug-ins, fader) or dry takes. Alongside: an **AAF** session with the audio embedded (Pro Tools, Nuendo, Resolve, Media Composer: one track per VOX track, every line at its timecode, handles hidden in the file), a CMX3600 **EDL** per track and a CSV line list. The picture start (e.g. 10:00:00:00) comes from the script import.
* **Ukrainian and Russian interface.** *Options → Preferences → Interface → Language*: English, Українська, Русский or the Windows language (the default). Qt's own buttons and file dialogs follow. Takes effect on the next start.
* **Cycle recording.** With the loop on, `*` records the loop region over and over; every complete pass becomes a take of the same clip (pick the best one in the take lanes).
* **VST3 plug-ins.** Each track has insert slots after the channel strip (hosted through Spotify's *pedalboard*). The plug-in's latency is compensated, its own window opens with **Edit** while playback keeps running, and its settings are saved in the project. Export uses separate instances restored from those settings.
* **Projects.** The start screen lists recent projects and creates new ones in their own folder (`Documents/VOX/<Name>/<Name>.voxproj` by default). Workflow, preset and every knob are saved with the project. *Save As* copies the audio into the new project's folder. *File → Clean Up Unused Audio* deletes takes nothing refers to any more. Projects from earlier VOX versions (samples stored inside the project) still open and are converted to take files on the next save.
* **Video proxies.** Imported video is played through a small H.264 proxy (540p, keyframe every 12 frames) cached in `<Project>_proxy/`, so scrubbing stays smooth and the audio keeps its CPU.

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
| **Start screen** | Recent projects, or a new project: name, folder, workflow (Podcast / Audiobook / **ADR**), voice preset |
| **Arrange view** | Timeline; click take lanes **A/B/C** to comp; loop region highlighted |
| **Channel Strip** | **Magic** (preset + one Clean-up knob) or **Advanced** (every stage); **Use Picture Lock as Reference** for ADR Match EQ; **Plug-ins (VST3)** inserts |
| **Transport bar** | `[` loop in, `]` loop out, `\` toggle loop, **P** punch-in, IN/OUT level meters (red LED = clipping, click to reset) |
| **Track header** | **R** arm (opens the mic, IN meter shows level), **M** mute, **S** solo, volume fader (drag, wheel, double-click = 0 dB) |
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
5. Arm **Dialog** → **P** punch-in (pre-roll, records the loop region once, stops by itself; the result is a new take, the old one stays in the lanes), **`*`** with the loop on = cycle recording (one take per pass), or **`*`** with the loop off = free take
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
| Step one frame / one second | ← → / Shift+← → |
| Previous / next script line | PgUp / PgDown |
| Nudge clip by a frame | Alt+← / Alt+→ |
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
| **Import script** | SRT, VTT, CSV, TSV, TXT, XLSX |
| **Deliver to the mix** | BWF 24-bit with timecode (per line with handles / per clip / stems), AAF with embedded audio, CMX3600 EDL, CSV line list |
| **Export** | WAV/FLAC 24-bit, MP3. Whole project, loop region, or **one file per marker region**. Loudness targets: EBU R128 −23, ACX audiobook −20 (peaks ≤ −3 dB), podcast −16, streaming −14 LUFS; a transparent peak limiter keeps true peak under the ceiling. Guide/Picture Lock audio is never included |

---

## Building the Windows installer

```bat
packaging\build.bat
```

* creates a separate build environment (`%LOCALAPPDATA%\VoiceOverXeaven\.buildvenv`), runs PyInstaller (`packaging\vox.spec`) and bundles `ffmpeg.exe` (from `PATH`, `FFMPEG_EXE` or `third_party\ffmpeg`);
* runs `dist\VOX\VOX.exe --selftest` (ffmpeg, audio drivers incl. ASIO, FLAC, VST3 host, DSP, video, main window — no window is shown) and stops if anything fails;
* with [Inno Setup](https://jrsoftware.org/isdl.php) 6 or 7 installed, packs `dist\VOX-Setup-<version>.exe`: per-user install without administrator rights, Start menu and optional desktop shortcut, clean uninstall (projects and settings are kept).

Users of the installer need neither Python nor ffmpeg. A crash of the packaged app is written to `%LOCALAPPDATA%\VOX\logs` and shown in a message box. Demucs (ML isolation) is not bundled.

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
| `app/plugins/host.py` | VST3 hosting (pedalboard): live and export instances, editor |
| `app/video/proxy.py` | Video proxies (ffmpeg) |
| `app/lipsync/` | Lip reading (MediaPipe), auto-align (DTW + WSOLA), sync measurement |
| `app/cues/` | Dubbing script: cue list, subtitle / cue-sheet import, text wipe timing |
| `app/ui/cue_panel.py`, `app/ui/script_mixin.py` | Script tab and the line-by-line workflow |
| `app/export/bwf.py`, `app/export/delivery.py` | Broadcast WAV writer; delivery to the mix (lines, handles, AAF, EDL) |
| `app/ui/delivery_dialog.py`, `app/ui/delivery_mixin.py` | Deliver to the Mix dialog and task |
| `app/i18n/` | `tr()` and the interface catalogues (`uk.json`, `ru.json`, keyed by the English text) |
| `app/ui/sync_panel.py`, `app/ui/icons.py` | Sync inspector, vector icon set |
| `app/ui/export_dialog.py` | Export scope, format, loudness target |
| `app/legacy/unify/` | Original UnifyAudio core |

---

## Credits

- **Unify Audio** — `app/legacy/unify/`
- **Demucs** (optional) — Meta AI, vocal separation
- **FFmpeg** — [ffmpeg.org](https://ffmpeg.org/)
- **pedalboard** — Spotify, VST3 hosting (GPLv3)
- **MediaPipe Face Landmarker** — Google, lip reading (Apache 2.0)
- **PySide6**, **numpy**, **scipy**, **soundfile**, **pyloudnorm**, **openpyxl**, **pyaaf2**
