# Running & Reference

Complete operational reference for installing, authenticating, invoking, and automating `ai-audio-pipeline` via the `ai-audio` CLI and `lyria-mcp` MCP stdio server.

## Prerequisites

| Dependency | Requirement | Notes |
|---|---|---|
| Python | `>=3.11` | Verified on Python 3.13 via `uv` |
| `uv` | Current CLI | Virtualenv & editable dependency install |
| `ffmpeg` | On `PATH` or in a standard macOS Homebrew location | Required for MP3 decoding, resampling, and nonzero crossfades |
| Google GenAI API Key | Optional (live mode only) | Not required when running with `--fake` or `AI_AUDIO_BACKEND=fake` |

## macOS setup

With Homebrew installed, run `brew install uv ffmpeg` and check `ffmpeg -version`.
The CLI and MCP server prefer the first `ffmpeg` on `PATH`. Desktop apps may start
with a shorter search path, so on macOS the runner also checks `/opt/homebrew/bin`
and `/usr/local/bin`, in that order. For a custom installation, add its bin directory
to the MCP client's environment. Use the absolute path to `.venv/bin/lyria-mcp`
as the server command.

The fake backend can export stems without FFmpeg when the crossfade is zero.
Tests that invoke FFmpeg skip when it is missing. Run `.venv/bin/pytest -q -rs`
to see skips and install FFmpeg for full coverage.

## Installation

```bash
uv sync --locked --extra dev --python 3.13
```

Editable installation registers two console scripts in `.venv/bin/`:
- `.venv/bin/ai-audio` — [`ai_audio_pipeline.cli:main`](../src/ai_audio_pipeline/cli.py)
- `.venv/bin/lyria-mcp` — [`ai_audio_pipeline.mcp_server:main`](../src/ai_audio_pipeline/mcp_server.py) (also callable via root shim [`lyria_mcp.py`](../lyria_mcp.py))

## Credentials & Environment Variables

### Backend Selection

Generation defaults to live Google requests when `AI_AUDIO_BACKEND` is unset or set to `live`. These requests can incur charges. A live `export-stems` run makes one music request per layer, plus a mood extraction request if you supply images. Fake exports still write local files and can update Godot configuration.

- `AI_AUDIO_BACKEND=fake` — forces deterministic offline backends (`FakeLyriaBackend`, `FakeMoodExtractor`, `NullLiveAudioPlayer`, `SubprocessFFmpegRunner`) when `default_context()` is called without an explicit `--fake` flag.
- CLI `--fake` and MCP `--fake` override `AI_AUDIO_BACKEND` and always select fake backends.

### API Key Resolution Order

[`read_api_key`](../src/ai_audio_pipeline/backends/google_genai.py) resolves credentials lazily (only when a live Google GenAI call executes) in this exact order:

1. `GEMINI_API_KEY` environment variable
2. `GOOGLE_API_KEY` environment variable
3. `AI_AUDIO_CREDENTIALS_FILE` environment variable (TOML file path)
4. `$XDG_CONFIG_HOME/audio-build/credentials.toml` (when `XDG_CONFIG_HOME` is set)
5. `~/.config/audio-build/credentials.toml`

Both top-level keys and `[gemini]` / `[google]` TOML tables are supported (checking `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `gemini_api_key`, `google_api_key`):

```toml
# ~/.config/audio-build/credentials.toml (either top-level or nested)
GEMINI_API_KEY = "AIza..."

# OR:
[gemini]
api_key_unused = ""
gemini_api_key = "AIza..."
```

> [!IMPORTANT]
> Only keys named `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `gemini_api_key`, or `google_api_key` (top-level or under `[gemini]` / `[google]`) are read from TOML. If no key is found, `BackendUnavailableError` (`BACKEND_UNAVAILABLE`, exit code `4`) is raised.

## Stem & Batch Backend Status

[`GoogleGenAILyriaBackend.stream_realtime_pcm`](../src/ai_audio_pipeline/backends/google_genai.py) uses the Lyria 4 Interactions API (`v1beta`) for `stream-realtime` and `export-stems`. The backend accepts `models/lyria-realtime-exp` as a legacy alias. It receives a complete audio response and converts it to 48 kHz 16-bit stereo PCM. FFmpeg handles MP3 decoding and resampling when needed.

For `generate-music`, Lyria 4 uses the same Interactions API and converts image inputs to a mood description. Lyria 4 WAV output is 48 kHz 16-bit stereo PCM. For MP3 output, the pipeline passes through the provider’s MP3 bytes unchanged and rejects responses in other formats. Lyria 3.5 and `lyria-3-clip-preview` use `v1alpha` `generate_content`. The pipeline decodes Lyria 3.5 MP3 responses into 44.1 kHz 16-bit stereo WAV via FFmpeg.

---

## CLI Reference (`ai-audio`)

### Global Options

Both global flags are inherited by every subcommand and work before or after the subcommand name:

| Flag | Description |
|---|---|
| `--json` | Emit compact JSON on stdout and structured JSON error envelopes on stderr |
| `--fake` | Use deterministic fake backends instead of live Google GenAI APIs |

### Shared Conventions

- `--project-root PATH` (default `.`) — Godot 4 project root. All input/output paths are strictly confined within `project_root` (symlinks or `..` escaping `project_root` fail with `PATH_BOUNDARY_ERROR`, exit code `3`).
- Identifiers (`--name`, `--track-id`) must match `^[a-z][a-z0-9_]{0,63}$` (`snake_case`, lowercase ASCII start, max 64 chars).
- Existing target files are protected by default; pass `--overwrite` (or `--overwrite-manager` for `godot wire`) to replace them.

### 1. `ai-audio generate-music`

Generate a `bgm`, `loop`, or `stinger` audio track and optionally write its Godot `.import` sidecar.

| Flag | Type / Choices | Default | Constraints / Notes |
|---|---|---|---|
| `--project-root` | Path | `.` | Godot project root |
| `--prompt` | String | *required* | `1..4000` characters |
| `--name` | String | *required* | `^[a-z][a-z0-9_]{0,63}$` |
| `--kind` | `bgm`, `loop`, `stinger` | `bgm` | Determines output directory & `.import` loop (`false` only for `stinger`) |
| `--model` | `lyria-3.5`, `lyria-3-clip-preview`, `lyria-4` | `lyria-3.5` | See routing rules below |
| `--audio-format` | `wav`, `mp3` | `wav` | See routing rules below |
| `--duration-seconds` | Float | `30.0` | `1.0..300.0`; `<=30.0` required for `lyria-3-clip-preview` |
| `--image-path` | Path (repeatable) | `[]` | Up to 10 images in `project_root` (`.png`, `.jpg`, `.jpeg`, `.webp`; `<=20 MiB` each) |
| `--crossfade-ms` | Int | `0` | `0` or `10..5000`; `<=25%` of `duration-seconds`; `wav` only |
| `--no-godot-import` | Flag | `True` (enabled) | Disables writing `<output>.import` |
| `--overwrite` | Flag | `False` | Allow overwriting existing output file |

**Model & Output Routing Rules:**
- `lyria-4`: `v1beta` Interactions API; accepts `--audio-format wav|mp3`, `--kind bgm|loop|stinger`, `--duration-seconds <= 300.0` (`--image-path` routed via `MoodExtractor`).
- `lyria-3.5`: requires `--audio-format wav` and `--kind` in `("bgm", "stinger")`.
- `lyria-3-clip-preview`: requires `--audio-format mp3`, `--kind loop`, and `--duration-seconds <= 30.0`.
- Output paths:
  - `bgm`: `assets/audio/music/bgm_<name>_full.<fmt>` (`loop` enabled)
  - `loop`: `assets/audio/music/loop_<name>.<fmt>` (`loop` enabled)
  - `stinger`: `assets/audio/sfx/stinger_<name>.<fmt>` (`loop` disabled)

### 2. `ai-audio stream-realtime`

Generate a single 48 kHz 16-bit stereo stem WAV into `assets/audio/stems/<track_id>/<track_id>_<layer>.wav` via `lyria-4` (`v1beta` Interactions API) or offline `--fake` / `AI_AUDIO_BACKEND=fake`.

| Flag | Type / Choices | Default | Constraints / Notes |
|---|---|---|---|
| `--project-root` | Path | `.` | Godot project root |
| `--track-id` | String | *required* | `^[a-z][a-z0-9_]{0,63}$` |
| `--layer` | `drums`, `bass`, `melody`, `ambient` | *required* | Stem layer suffix |
| `--prompt` | String | *required* | `1..4000` characters |
| `--bpm` | Int | *required* | `40..240` |
| `--duration-seconds` | Float | `30.0` | `1.0..300.0` |
| `--mute-drums` | Flag | `False` | Passed to backend `stream_realtime_pcm` |
| `--mute-bass` | Flag | `False` | Passed to backend `stream_realtime_pcm` |
| `--play-live` | Flag | `False` | Default `NullLiveAudioPlayer` raises `PLAYBACK_UNAVAILABLE` (exit `10`) |
| `--crossfade-ms` | Int | `0` | `0` or `10..5000`; `<=25%` of `duration-seconds` |
| `--no-godot-import` | Flag | `True` (enabled) | Disables writing `<output>.import` |
| `--overwrite` | Flag | `False` | Allow overwriting existing stem WAV |

### 3. `ai-audio export-stems`

Export frame-locked interactive stems atomically via temp staging (`lyria-4` on `v1beta` or `--fake`), verify sync, and optionally wire Godot 4.

| Flag | Type / Choices | Default | Constraints / Notes |
|---|---|---|---|
| `--project-root` | Path | `.` | Godot project root |
| `--track-id` | String | *required* | `^[a-z][a-z0-9_]{0,63}$` |
| `--style-prompt` | String | *required* | `1..3500` characters |
| `--bpm` | Int | *required* | `40..240` |
| `--duration-seconds` | Float | `30.0` | `1.0..300.0` |
| `--layers` | CSV string | `drums,bass,melody` | Unique non-empty subset of `drums,bass,melody,ambient` |
| `--image-path` | Path (repeatable) | `[]` | Up to 10 mood images; triggers `MoodExtractor` |
| `--play-live` | Flag | `False` | Default `NullLiveAudioPlayer` raises `PLAYBACK_UNAVAILABLE` (exit `10`) |
| `--crossfade-ms` | Int | `0` | `0` or `10..5000`; `<=25%` of `duration-seconds` |
| `--no-normalize-frames` | Flag | `True` (enabled) | Disables trimming/zero-padding each stem to exact `round(duration * 48000)` frames |
| `--no-wire-godot` | Flag | `True` (enabled) | Skips `wire_godot_project` after sync verification |
| `--overwrite` | Flag | `False` | Allow overwriting existing stem WAVs |

### 4. `ai-audio verify-sync`

Verify sample rate, 16-bit stereo PCM format, and exact frame-count alignment across stem WAV files in `assets/audio/stems/<track_id>/`.

| Flag | Type / Choices | Default | Constraints / Notes |
|---|---|---|---|
| `--project-root` | Path | `.` | Godot project root |
| `--track-id` | String | *required* | `^[a-z][a-z0-9_]{0,63}$` |
| `--expected-duration-seconds` | Float | `None` | `1.0..300.0` when set; otherwise uses first stem's frame count |
| `--expected-sample-rate` | Int | `48000` | Required sample rate for all stems |
| `--layers` | CSV string | `drums,bass,melody` | Unique non-empty subset of `drums,bass,melody,ambient` |

### 5. `ai-audio crossfade-loop`

Apply an equal-power quarter-sine (`qsin`) FFmpeg loop-boundary crossfade to an existing WAV file.

| Flag | Type / Choices | Default | Constraints / Notes |
|---|---|---|---|
| `--project-root` | Path | `.` | Godot project root |
| `--input-path` | Path | *required* | Existing WAV file inside `project_root` |
| `--output-path` | Path | *required* | Destination WAV path inside `project_root` |
| `--crossfade-ms` | Int | *required* | `10..5000`; `<=25%` of target duration; input duration must exceed `2 * crossfade_ms` |
| `--target-duration-seconds` | Float | `None` | `0.5..300.0`; defaults to `max(0.5, input_dur - crossfade_ms / 1000.0)` |
| `--overwrite` | Flag | `False` | Allow overwriting existing output file |

### 6. `ai-audio godot import-config`

Create or non-destructively update a Godot 4 `.import` sidecar while preserving `uid://` and unknown keys.

| Flag | Type / Choices | Default | Constraints / Notes |
|---|---|---|---|
| `--project-root` | Path | `.` | Godot project root |
| `--audio-path` | Path | *required* | Path inside `project_root` ending in `.wav`, `.mp3`, or `.ogg` |
| `--loop` / `--no-loop` | Boolean flag | `--loop` (`True`) | Sets `edit/loop_mode=1|0` (`.wav`) or `loop=true|false` (`.mp3`/`.ogg`) |

### 7. `ai-audio godot ensure-bus`

Ensure a named audio bus exists in `default_bus_layout.tres` without clobbering existing buses.

| Flag | Type / Choices | Default | Constraints / Notes |
|---|---|---|---|
| `--project-root` | Path | `.` | Godot project root |
| `--bus-name` | String | `Music` | Non-empty; must not contain quotes, newlines, or NUL bytes |

### 8. `ai-audio godot wire`

Ensure `Music` bus in `default_bus_layout.tres`, write `autoload/audio_manager.gd`, configure `.import` sidecars (for explicit `--audio-path` files and any `assets/audio/stems/<track_id>/<track_id>_*.wav` files), and optionally register `AudioManager` in `project.godot`.

| Flag | Type / Choices | Default | Constraints / Notes |
|---|---|---|---|
| `--project-root` | Path | `.` | Godot project root |
| `--track-id` | String | `None` | Optional `snake_case` stem folder to scan under `assets/audio/stems/<track_id>/` |
| `--audio-path` | Path (repeatable) | `[]` | Additional audio paths inside `project_root` (`stinger_*` sets `loop=false`) |
| `--register-autoload` | Flag | `False` | Adds `AudioManager="*res://autoload/audio_manager.gd"` to `[autoload]` in `project.godot` if present |
| `--overwrite-manager` | Flag | `False` | Overwrite existing `autoload/audio_manager.gd` |

### 9. `ai-audio godot export-rules`

Write Godot 4 + Lyria audio workflow instructions into `project_root`.

| Flag | Type / Choices | Default | Constraints / Notes |
|---|---|---|---|
| `--project-root` | Path | `.` | Godot project root |
| `--filename` | `AGENTS.md`, `CLAUDE.md`, `.cursorrules` | `AGENTS.md` | Target filename at `project_root` |
| `--overwrite` | Flag | `False` | Allow overwriting existing rules file |

---

## MCP Stdio Server

Run via `.venv/bin/lyria-mcp [--fake]` or `.venv/bin/python lyria_mcp.py [--fake]`. Server identifier: `google-lyria` (`transport="stdio"`).

| MCP Tool | Parameters & Defaults |
|---|---|
| `generate_music` | `project_root`, `prompt`, `name`, `kind="bgm"`, `model="lyria-3.5"`, `audio_format="wav"`, `duration_seconds=30.0`, `image_paths=None`, `crossfade_ms=0`, `configure_godot_import=True`, `overwrite=False` |
| `stream_realtime_music` | `project_root`, `track_id`, `layer`, `prompt`, `bpm`, `duration_seconds=30.0`, `mute_drums=False`, `mute_bass=False`, `play_live=False`, `crossfade_ms=0`, `configure_godot_import=True`, `overwrite=False` |
| `export_stem_set` | `project_root`, `track_id`, `style_prompt`, `bpm`, `duration_seconds=30.0`, `layers=None` (defaults to `drums,bass,melody`), `image_paths=None`, `play_live=False`, `crossfade_ms=0`, `normalize_frames=True`, `wire_godot=True`, `overwrite=False` |
| `verify_stem_sync` | `project_root`, `track_id`, `expected_duration_seconds=None`, `expected_sample_rate=48000`, `layers=None` (defaults to `drums,bass,melody`) |
| `crossfade_loop` | `project_root`, `input_path`, `output_path`, `crossfade_ms`, `target_duration_seconds=None`, `overwrite=False` |
| `configure_godot_import` | `project_root`, `audio_path`, `loop_enabled` |
| `ensure_music_bus` | `project_root`, `bus_name="Music"` |
| `wire_godot_project` | `project_root`, `track_id=None`, `audio_paths=None`, `register_autoload=False`, `overwrite_manager=False` |
| `export_agent_rules` | `project_root`, `filename="AGENTS.md"`, `overwrite=False` |

---

## Exit Codes & Error Envelope

Defined in [`EXIT_CODES`](../src/ai_audio_pipeline/errors.py):

| Exit Code | Error Code | Exception Class | Meaning |
|---|---|---|---|
| `0` | — | — | Success |
| `1` | `PIPELINE_ERROR` | `AudioPipelineError` | Base / uncategorized pipeline error |
| `2` | `VALIDATION_ERROR` | `ValidationError` / Pydantic | Invalid field, identifier, routing rule, or existing file without `overwrite` |
| `3` | `PATH_BOUNDARY_ERROR` | `PathBoundaryError` | Path traversal, NUL byte, or symlink escaping `project_root` |
| `4` | `BACKEND_UNAVAILABLE` | `BackendUnavailableError` | Missing credentials, HTTP 401/403/429/5xx, network error, or missing FFmpeg during decoding |
| `5` | `BACKEND_TIMEOUT` | `BackendTimeoutError` | Google GenAI / mood extraction call exceeded `timeout_seconds` (`60.0`s default) |
| `6` | `BACKEND_RESPONSE_ERROR` | `BackendResponseError` | Empty/corrupt audio, FFmpeg MP3 decode failure, or invalid WAV header |
| `7` | `STEM_SYNC_ERROR` | `StemSyncError` | Stem sample-rate, channel/width, or frame-count mismatch |
| `8` | `CROSSFADE_ERROR` | `CrossfadeError` | Missing `ffmpeg`, FFmpeg timeout, or invalid WAV crossfade inputs |
| `9` | `GODOT_INTEGRATION_ERROR` | `GodotIntegrationError` | Malformed `default_bus_layout.tres` or Godot project config error |
| `10` | `PLAYBACK_UNAVAILABLE` | `AudioPlaybackUnavailableError` | `--play-live` / `play_live=True` invoked with headless `NullLiveAudioPlayer` |

### JSON Error Envelope

When `--json` is passed to `ai-audio`, errors print to `stderr` in this structure (and MCP tools return the same `dict` structure); API keys matching `AIza...` or `GEMINI_API_KEY` / `GOOGLE_API_KEY` values are replaced with `***REDACTED***`:

```json
{
  "error": {
    "code": "BACKEND_UNAVAILABLE",
    "message": "Missing GEMINI_API_KEY or GOOGLE_API_KEY in environment or ~/.config/audio-build/credentials.toml",
    "details": {}
  }
}
```

---

## Fake vs Live Execution Matrix

| Command | `--fake` / `AI_AUDIO_BACKEND=fake` | Live Mode (Default) | External Dependencies |
|---|---|---|---|
| `generate-music` (`lyria-4`) | Synthesizes a 48 kHz stereo WAV or deterministic MP3 fixture | `v1beta` Interactions API | GenAI key for live requests, FFmpeg for MP3 decoding, resampling and crossfades |
| `generate-music` (`lyria-3.5`) | Synthesizes deterministic 44.1 kHz WAV | Active (`v1alpha` `generate_content`) | GenAI key + `ffmpeg` (for MP3->WAV decode & crossfade) |
| `generate-music` (`lyria-3-clip-preview`) | Synthesizes deterministic MP3 frames | Active (`v1alpha` `generate_content`) | GenAI key |
| `stream-realtime` | Synthesizes deterministic 48 kHz stereo WAV | Lyria 4 via `v1beta` Interactions API | GenAI key for live requests, FFmpeg for MP3 decoding, resampling and crossfades |
| `export-stems` | Synthesizes stems, runs `FakeMoodExtractor`, verifies sync, wires Godot | Lyria 4 via `v1beta` Interactions API | GenAI key for live requests, FFmpeg for MP3 decoding, resampling and crossfades |
| `verify-sync` | Local WAV inspection | Local WAV inspection | None |
| `crossfade-loop` | Local FFmpeg execution | Local FFmpeg execution | `ffmpeg` |
| `godot import-config` | Local file update | Local file update | None |
| `godot ensure-bus` | Local file update | Local file update | None |
| `godot wire` | Local file update | Local file update | None |
| `godot export-rules` | Local file write | Local file write | None |
