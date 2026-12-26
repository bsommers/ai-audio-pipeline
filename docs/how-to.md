# How-To Recipes & Troubleshooting

Concrete workflows for `ai-audio-pipeline` using verified CLI flags and defaults. Replace `/path/to/godot_project` with your Godot 4 project directory.

---

## Recipe 1: Generate a Full BGM Track (`lyria-3.5` WAV)

`lyria-3.5` defaults to `--kind bgm` and `--audio-format wav`. Because the API returns `audio/mpeg` (`ID3...`), `generate-music` decodes the payload to 44.1 kHz 16-bit stereo PCM WAV via `ffmpeg` and writes `assets/audio/music/bgm_<name>_full.wav` plus its `.import` sidecar (`edit/loop_mode=1`).

```bash
.venv/bin/ai-audio --json generate-music \
  --project-root /path/to/godot_project \
  --prompt "melancholic orchestral piano and warm strings boss arena theme" \
  --name boss_arena \
  --duration-seconds 60 \
  --crossfade-ms 500
```

Add `--fake` to test output placement and `.import` generation offline without hitting the Google GenAI API.

---

## Recipe 2: Generate a Rapid 30s MP3 Loop (`lyria-3-clip-preview`)

`lyria-3-clip-preview` strictly requires `--kind loop`, `--audio-format mp3`, and `--duration-seconds <= 30.0` (with `--crossfade-ms 0`, the default). Outputs `assets/audio/music/loop_<name>.mp3` with `loop=true` in `.import`.

```bash
.venv/bin/ai-audio --json generate-music \
  --project-root /path/to/godot_project \
  --prompt "ambient cave water droplets and subtle crystalline synth drone" \
  --name crystal_cavern \
  --kind loop \
  --model lyria-3-clip-preview \
  --audio-format mp3 \
  --duration-seconds 30
```

---

## Recipe 3: Generate a One-Shot Stinger (`loop=false`)

Setting `--kind stinger` with `lyria-3.5` routes output to `assets/audio/sfx/stinger_<name>.wav` and automatically sets `edit/loop_mode=0` (looping disabled) in the generated `.import` file.

```bash
.venv/bin/ai-audio --json generate-music \
  --project-root /path/to/godot_project \
  --prompt "bright brass and timpani victory fanfare" \
  --name quest_complete \
  --kind stinger \
  --model lyria-3.5 \
  --audio-format wav \
  --duration-seconds 6
```

---

## Recipe 4: Crossfade an Existing WAV Loop

Smooth loop boundaries on an existing WAV inside `--project-root` using FFmpeg `acrossfade` with quarter-sine (`qsin`) curves. Both `--input-path` and `--output-path` must stay within `--project-root`, input duration must exceed `2 * crossfade_ms`, and `crossfade_ms` must be `10..5000` and `<= 25%` of target duration.

```bash
.venv/bin/ai-audio --json crossfade-loop \
  --project-root /path/to/godot_project \
  --input-path assets/audio/music/bgm_boss_arena_full.wav \
  --output-path assets/audio/music/loop_boss_arena_seamless.wav \
  --crossfade-ms 400 \
  --target-duration-seconds 30
```

Then configure its Godot `.import` sidecar for looping:

```bash
.venv/bin/ai-audio --json godot import-config \
  --project-root /path/to/godot_project \
  --audio-path assets/audio/music/loop_boss_arena_seamless.wav \
  --loop
```

---

## Recipe 5: Offline `--fake` (or Live `lyria-4`) Multi-Stem Export + Godot 4 Wiring

Use `--fake` (or `AI_AUDIO_BACKEND=fake`) to validate the complete interactive stem workflow locally at zero API cost (omit `--fake` to call live `lyria-4` on `v1beta`):

1. Export frame-locked 48 kHz stereo stems (`drums`, `bass`, `melody`) and wire `default_bus_layout.tres`, `.import` files, and `autoload/audio_manager.gd`:

   ```bash
   .venv/bin/ai-audio --fake --json export-stems \
     --project-root /path/to/godot_project \
     --track-id cyber_chase \
     --style-prompt "125 BPM dark synthwave" \
     --bpm 125 \
     --duration-seconds 12
   ```

2. Explicitly verify zero-frame drift across the exported stems:

   ```bash
   .venv/bin/ai-audio --json verify-sync \
     --project-root /path/to/godot_project \
     --track-id cyber_chase \
     --expected-duration-seconds 12 \
     --expected-sample-rate 48000 \
     --layers drums,bass,melody
   ```

3. Register `AudioManager` in `project.godot`'s `[autoload]` section and export Godot audio workflow rules for coding agents:

   ```bash
   .venv/bin/ai-audio --json godot wire \
     --project-root /path/to/godot_project \
     --track-id cyber_chase \
     --register-autoload

   .venv/bin/ai-audio --json godot export-rules \
     --project-root /path/to/godot_project \
     --filename AGENTS.md
   ```

---

## Recipe 6: Condition Generation on Mood Concept Art (`--image-path`)

Attach up to 10 concept art / screenshot images (`.png`, `.jpg`, `.jpeg`, `.webp`, each `<= 20 MiB` and located inside `--project-root`) to guide `generate-music`:

```bash
.venv/bin/ai-audio --json generate-music \
  --project-root /path/to/godot_project \
  --prompt "tense exploration music matching this ruined cathedral" \
  --name sunken_cathedral \
  --image-path assets/concept/cathedral_interior.png \
  --image-path assets/concept/cathedral_boss.webp \
  --duration-seconds 30
```

When used with `export-stems --fake`, `FakeMoodExtractor` derives a deterministic style descriptor from the sorted image basenames and injects it into each stem prompt.

---

## Recipe 7: Run Local Verification Gates & CI Checks

Always run local verification before pushing:

```bash
# Fast gate: lint (ruff + mypy) + smoke + unit
scripts/verify.sh --quick

# Full 8-tier gate: lint, smoke, unit, integration, system, perf, stress, torture, security
scripts/verify.sh

# Inspect stages, last result, or markdown report
scripts/verify.sh --list
scripts/verify.sh --status
scripts/verify.sh --report

# Targeted tier or failure re-run
scripts/verify.sh --tier perf,stress,torture
scripts/verify.sh --only unit:test_pipeline --match "crossfade"
scripts/verify.sh --failed

# Full branch coverage + lint + strict typecheck
.venv/bin/pytest -q -rs --cov=ai_audio_pipeline --cov-branch --cov-fail-under=90 tests/
.venv/bin/ruff check .
.venv/bin/mypy src tests
```

Verification artifacts are written under `target/verify/` (`STATUS`, `summary.tsv`, `report.md`, `junit.xml`, and per-stage `log` / `fail.txt`).

---

## Debugging & Troubleshooting Matrix

| Symptom / Error Code | Exit Code | Root Cause | Resolution |
|---|---|---|---|
| `BACKEND_UNAVAILABLE`: Missing `GEMINI_API_KEY` or `GOOGLE_API_KEY` | `4` | No API key in env or credentials TOML | Set `GEMINI_API_KEY` / `GOOGLE_API_KEY`, or configure `~/.config/audio-build/credentials.toml` (or `AI_AUDIO_CREDENTIALS_FILE`) |
| `BACKEND_RESPONSE_ERROR`: `ffmpeg MP3-to-WAV decode failed` or `Lyria backend returned no audio bytes` | `6` | Missing/broken `ffmpeg`, or transient empty response from `lyria-3.5` | Ensure `ffmpeg -version` succeeds on `PATH`; retry transient empty `generate-music` responses |
| `CROSSFADE_ERROR`: `ffmpeg binary not found` or `Input duration must exceed 2x crossfade` | `8` | `ffmpeg` missing from `PATH`, corrupt WAV, or `--crossfade-ms` too large for clip length | Install `ffmpeg` or lower `--crossfade-ms` so `input_duration > 2 * crossfade_ms / 1000` |
| `VALIDATION_ERROR`: routing mismatch (`lyria-3.5` vs `lyria-3-clip-preview`) | `2` | Invalid model/format/kind/duration combo | Use `lyria-3.5` + `wav` + `bgm`/`stinger`, or `lyria-3-clip-preview` + `mp3` + `loop` + `<=30s` |
| `VALIDATION_ERROR`: `Invalid name` / `Invalid track_id` or `already exists` | `2` | Uppercase/hyphens/spaces in identifier, or target exists without `--overwrite` | Use lowercase `snake_case` (`^[a-z][a-z0-9_]{0,63}$`); pass `--overwrite` (or `--overwrite-manager`) when intentional |
| `PATH_BOUNDARY_ERROR` | `3` | `--input-path`, `--output-path`, `--audio-path`, or `--image-path` resolves outside `--project-root` (including symlinks) | Keep all referenced assets inside `--project-root` |
| `STEM_SYNC_ERROR` | `7` | Stems differ in sample rate, channel count, 16-bit sample width, or frame count | Re-export stems with frame normalization enabled (omit `--no-normalize-frames`) |
| `PLAYBACK_UNAVAILABLE` | `10` | `--play-live` / `play_live=True` used with default headless `NullLiveAudioPlayer` | Omit `--play-live` unless a custom `LiveAudioPlayer` is injected via Python `PipelineContext` |
| `GODOT_INTEGRATION_ERROR` | `9` | Existing `default_bus_layout.tres` is missing a `[resource]` section | Restore `[resource]` in `default_bus_layout.tres` or remove the corrupt file so `ensure-bus` recreates it |
| `BACKEND_TIMEOUT` | `5` | Google GenAI / mood call exceeded `60.0`s `PipelineContext.timeout_seconds` | Retry request or increase `PipelineContext.timeout_seconds` in Python callers |
