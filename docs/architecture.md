# System Architecture

`ai-audio-pipeline` is structured as a layered pipeline separating transport adapters (CLI and MCP), typed request/result contracts, unified command dispatch, pipeline orchestration, pluggable backends, audio DSP utilities, and Godot 4 asset emitters. See [diagrams/README.md](diagrams/README.md) for supplemental architecture diagrams.

## High-Level Component Flow

```mermaid
flowchart TD
    CLI["CLI: ai-audio (cli.py)"] --> DISP["Unified Dispatcher (dispatcher.py)"]
    MCP["MCP Server: google-lyria (mcp_server.py)"] --> DISP
    DISP --> PIPE["Pipeline Orchestrator (pipeline.py)"]
    DISP --> GODOT["Godot Integration (godot/*)"]
    PIPE --> PATHS["Path & Atomic I/O (paths.py)"]
    PIPE --> BACK["Backends (backends/*)"]
    PIPE --> FX["FFmpeg Audio FX (audio_fx.py)"]
    PIPE --> WAV["WAV & Sync Utils (wav_utils.py)"]
    PIPE --> GODOT
    BACK --> GENAI["GoogleGenAILyriaBackend (google_genai.py)"]
    BACK --> MOOD["MoodExtractor (mood.py)"]
    BACK --> FAKE["FakeLyriaBackend / FakeMoodExtractor (fake.py)"]
    BACK --> PLAY["LiveAudioPlayer (playback.py)"]
    GODOT --> PATHS
```

## Subsystems

| Subsystem | Primary Modules | Responsibility |
|---|---|---|
| Transport Surfaces | [`cli.py`](../src/ai_audio_pipeline/cli.py), [`mcp_server.py`](../src/ai_audio_pipeline/mcp_server.py) | Parse CLI flags or MCP tool args into frozen Pydantic requests; format JSON results and redacted errors. |
| Contracts & Errors | [`models.py`](../src/ai_audio_pipeline/models.py), [`errors.py`](../src/ai_audio_pipeline/errors.py) | Define the 9 `CommandName` variants, typed request/result models, `AudioPipelineError` hierarchy, `EXIT_CODES`, and `redact_secrets`. |
| Unified Dispatcher | [`dispatcher.py`](../src/ai_audio_pipeline/core/dispatcher.py) | Expose `COMMAND_REGISTRY`, async `dispatch()`, and sync `dispatch_sync()` routing all 9 commands to handlers. |
| Pipeline Orchestrator | [`pipeline.py`](../src/ai_audio_pipeline/core/pipeline.py) | Coordinate `generate_music`, `stream_realtime_music`, `export_stem_set`, `verify_stem_sync_cmd`, and `crossfade_loop_cmd` with `PipelineContext`. |
| Backends & Drivers | [`base.py`](../src/ai_audio_pipeline/backends/base.py), [`google_genai.py`](../src/ai_audio_pipeline/backends/google_genai.py), [`mood.py`](../src/ai_audio_pipeline/backends/mood.py), [`fake.py`](../src/ai_audio_pipeline/backends/fake.py), [`playback.py`](../src/ai_audio_pipeline/backends/playback.py) | Define `LyriaBackend`, `MoodExtractor`, `LiveAudioPlayer`, `FFmpegRunner` protocols and their live/fake/null implementations. |
| Audio Processing | [`audio_fx.py`](../src/ai_audio_pipeline/audio_fx.py), [`wav_utils.py`](../src/ai_audio_pipeline/wav_utils.py) | MP3-to-WAV decoding, FFmpeg loop-point crossfading, RIFF WAV validation, PCM wrapping, frame normalization, and stem sync verification. |
| Trust Boundaries & I/O | [`paths.py`](../src/ai_audio_pipeline/paths.py) | Identifier validation, `project_root` confinement, `res://` mapping, image validation, and atomic temp-file writes. |
| Godot 4 Integration | [`godot/`](../src/ai_audio_pipeline/godot/__init__.py) | `.import` sidecars, `default_bus_layout.tres`, `autoload/audio_manager.gd`, agent rules templates, and `project.godot` autoload registration. |

## Unified Dispatcher (`dispatch` / `dispatch_sync`)

[`dispatcher.py`](../src/ai_audio_pipeline/core/dispatcher.py) maps all 9 `CommandName` entries via `COMMAND_REGISTRY`:
- Pipeline commands: `generate_music`, `stream_realtime_music`, `export_stem_set`, `verify_stem_sync`, `crossfade_loop`
- Godot commands: `configure_godot_import`, `ensure_music_bus`, `wire_godot_project`, `export_agent_rules`

`dispatch(request, ctx=None)` resolves `default_context()` when `ctx` is omitted (selecting `FakeLyriaBackend` if `AI_AUDIO_BACKEND=fake`, otherwise `GoogleGenAILyriaBackend`) and routes by `isinstance(request, ...)` with `@overload` typing. `dispatch_sync()` guards against nested event loops (`asyncio.get_running_loop()`) before calling `asyncio.run(dispatch(...))`.

## Pipeline Orchestration & Staging Guarantee

### Batch Generation (`generate_music`)
1. Validates `name`, model/format/kind/crossfade routing (`validate_music_routing`), `image_paths`, and non-overwrite status (`_ensure_can_write`).
2. Requests `duration_seconds + crossfade_ms / 1000.0` from `ctx.backend.generate_music_bytes`.
3. For `audio_format="wav"`, detects MP3 bytes (`ID3` or `0xFF 0xE0` sync) returned by `lyria-3.5` and decodes via `decode_mp3_to_wav_bytes` (44.1 kHz, 2 ch, `pcm_s16le`), validates WAV headers, applies optional FFmpeg crossfade, writes atomically, and optionally creates `.import` (`loop_enabled = kind != "stinger"`).

### Interactive Stem Export (`export_stem_set`)

```mermaid
sequenceDiagram
    participant Caller as "Caller (CLI/MCP)"
    participant Pipe as "export_stem_set"
    participant Mood as "MoodExtractor"
    participant Back as "LyriaBackend"
    participant Temp as "Temp Staging + verify_stem_sync"
    participant Disk as "project_root + Godot"

    Caller->>Pipe: "ExportStemSetRequest"
    Pipe->>Pipe: "Validate track_id, layers, overwrite, images"
    opt "image_paths non-empty"
        Pipe->>Mood: "extract_mood(images)"
        Mood-->>Pipe: "mood_descriptor"
    end
    loop "For each layer in layers"
        Pipe->>Back: "stream_realtime_pcm(layer_prompt, mute_drums, mute_bass)"
        Back-->>Pipe: "48kHz 16-bit stereo PCM"
        Pipe->>Temp: "pcm_to_wav + crossfade + normalize_wav_frames"
    end
    Pipe->>Temp: "verify_stem_sync(staged_paths, raise_on_mismatch=True)"
    Temp-->>Pipe: "All stems frame-locked"
    Pipe->>Disk: "atomic_write_bytes per stem"
    opt "wire_godot=True"
        Pipe->>Disk: "wire_godot_project(track_id, audio_paths)"
    end
    Pipe-->>Caller: "ExportStemSetResult"
```

All stems are synthesized, optionally crossfaded, frame-normalized (`normalize_wav_frames`), and checked together by `verify_stem_sync` inside a temporary directory before any target file in `project_root` is touched.

## Backend Protocols & Fakes

[`backends/base.py`](../src/ai_audio_pipeline/backends/base.py) defines 4 structural `Protocol` interfaces injected via `PipelineContext`:
- `LyriaBackend`: `generate_music_bytes(...)` and `stream_realtime_pcm(...)`
  - **Production ([`GoogleGenAILyriaBackend`](../src/ai_audio_pipeline/backends/google_genai.py)):** Calls `client.aio.models.generate_content` with `api_version="v1alpha"` and `GenerateContentConfig(response_modalities=["AUDIO"])` (omitting `response_mime_type`) for `lyria-3.5` and `lyria-3-clip-preview`, and calls `client.aio.interactions.create` with `api_version="v1beta"` for `lyria-4` (tracks and isolated 48 kHz stereo stems, decoding/resampling via `decode_audio_to_pcm_bytes`). The retired `models/lyria-realtime-exp` identifier maps to `lyria-4` as a legacy alias.
  - **Fake ([`FakeLyriaBackend`](../src/ai_audio_pipeline/backends/fake.py)):** Synthesizes deterministic SHA-256-seeded stereo PCM WAV (44.1 kHz batch, 48 kHz realtime) or ID3+MPEG frames (`mp3`), tracks `calls`, and supports indexed fault injection (`Exception`, `"corrupt_wav"`, `"frame_drift"`).
- `MoodExtractor`: [`GoogleGenAIMoodExtractor`](../src/ai_audio_pipeline/backends/mood.py) (`gemini-2.5-flash`) or [`FakeMoodExtractor`](../src/ai_audio_pipeline/backends/mood.py) (deterministic from sorted basenames).
- `LiveAudioPlayer`: [`NullLiveAudioPlayer`](../src/ai_audio_pipeline/backends/playback.py) (raises `AudioPlaybackUnavailableError`) or `RecordingLiveAudioPlayer`.
- `FFmpegRunner`: [`SubprocessFFmpegRunner`](../src/ai_audio_pipeline/audio_fx.py) (`subprocess.run(..., shell=False)`).

## Audio Processing (`audio_fx.py` & `wav_utils.py`)

- **MP3-to-WAV Decode (`decode_mp3_to_wav_bytes`):** Invokes `ffmpeg -ar 44100 -ac 2 -c:a pcm_s16le` via temp files when `is_mp3_bytes` matches `lyria-3.5` output.
- **Loop Crossfading (`crossfade_wav_loop`):** Validates `crossfade_ms` (`0` or `[10..5000]`, `<= 25%` of target duration), splits audio into head/body/tail via `_build_filter_complex`, applies equal-power `acrossfade=d=...:c1=qsin:c2=qsin` + `concat`, and normalizes output frames (`_normalize_frames`) while enforcing matching sample rate, channels, and sample width.
- **WAV & Sync Verification ([`wav_utils.py`](../src/ai_audio_pipeline/wav_utils.py)):** Enforces `MAX_PCM_BYTES = 200 MiB`, 16-bit mono/stereo validation, RIFF/WAVE header & byte-length checks (`inspect_wav_bytes`), deterministic trim/zero-pad (`normalize_wav_frames`), and `verify_stem_sync` (requires 2 channels, `sample_width=2`, matching `expected_sample_rate` and `expected_frame_count`, raising `StemSyncError` on mismatch).

## Output Storage & `res://` Layout

`resolve_audio_output_path` in [`paths.py`](../src/ai_audio_pipeline/paths.py) maps each `LoopKind` to deterministic paths under `project_root`:

| `LoopKind` | Relative Filesystem Path | Godot `res://` URI |
|---|---|---|
| `bgm` | `assets/audio/music/bgm_<name>_full.<fmt>` | `res://assets/audio/music/bgm_<name>_full.<fmt>` |
| `loop` | `assets/audio/music/loop_<name>.<fmt>` | `res://assets/audio/music/loop_<name>.<fmt>` |
| `stinger` | `assets/audio/sfx/stinger_<name>.<fmt>` | `res://assets/audio/sfx/stinger_<name>.<fmt>` |
| `stem` | `assets/audio/stems/<track_id>/<track_id>_<layer>.wav` | `res://assets/audio/stems/<track_id>/<track_id>_<layer>.wav` |

See [Godot Integration](godot-integration.md) for how `.import`, `default_bus_layout.tres`, `autoload/audio_manager.gd`, and `project.godot` are managed.

## Error Propagation & Exit Codes

All domain failures inherit from `AudioPipelineError` in [`errors.py`](../src/ai_audio_pipeline/errors.py), automatically passing error messages and `PathBoundaryError.path` through `redact_secrets`. Both [`cli.py`](../src/ai_audio_pipeline/cli.py) and [`mcp_server.py`](../src/ai_audio_pipeline/mcp_server.py) catch `pydantic.ValidationError` (mapped to `VALIDATION_ERROR`) and `AudioPipelineError`:

| Error Class | Code | CLI Exit Code |
|---|---|---|
| `AudioPipelineError` | `PIPELINE_ERROR` | `1` |
| `ValidationError` | `VALIDATION_ERROR` | `2` |
| `PathBoundaryError` | `PATH_BOUNDARY_ERROR` | `3` |
| `BackendUnavailableError` | `BACKEND_UNAVAILABLE` | `4` |
| `BackendTimeoutError` | `BACKEND_TIMEOUT` | `5` |
| `BackendResponseError` | `BACKEND_RESPONSE_ERROR` | `6` |
| `StemSyncError` | `STEM_SYNC_ERROR` | `7` |
| `CrossfadeError` | `CROSSFADE_ERROR` | `8` |
| `GodotIntegrationError` | `GODOT_INTEGRATION_ERROR` | `9` |
| `AudioPlaybackUnavailableError` | `PLAYBACK_UNAVAILABLE` | `10` |
