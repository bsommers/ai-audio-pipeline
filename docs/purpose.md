# Purpose, Invariants, and Threat Model

## Problem Statement

Game audio production for Godot 4 requires coordinating AI music generation, multimodal concept-art mood matching, sample-accurate stem alignment, loop-boundary crossfading, and Godot engine asset wiring (`.import` sidecars, `default_bus_layout.tres`, `AudioStreamSynchronized` autoload controllers, and `project.godot`). Hand-executing these steps causes asset drift, double-encoding artifacts, broken loop points, frame-count drift across interactive stems, and accidental clobbering of Godot project state or UIDs.

`ai-audio-pipeline` automates this workflow behind a single typed command contract ([`models.py`](../src/ai_audio_pipeline/models.py)) exposed uniformly via the `ai-audio` CLI ([`cli.py`](../src/ai_audio_pipeline/cli.py)) and the `google-lyria` MCP server ([`mcp_server.py`](../src/ai_audio_pipeline/mcp_server.py)), derived from [the Godot 4 build specification](../spec/01-build-spec.md).

## Goals & Non-Goals

### Goals
- **Deterministic Model & Format Routing:** Enforce `lyria-4` (`v1beta` Interactions API, `wav`/`mp3` for `bgm`/`loop`/`stinger`), `lyria-3.5` (`v1alpha`, `wav` for `bgm`/`stinger`), and `lyria-3-clip-preview` (`v1alpha`, `mp3` for `loop` up to 30.0s) via `validate_music_routing` in [`pipeline.py`](../src/ai_audio_pipeline/core/pipeline.py).
- **Lossless WAV Normalization for Godot:** Decode MP3 payloads returned by `lyria-3.5` (detected via `is_mp3_bytes`) into 44.1 kHz, 16-bit signed LE stereo PCM WAV via `decode_mp3_to_wav_bytes` in [`audio_fx.py`](../src/ai_audio_pipeline/audio_fx.py) before Godot compression.
- **Frame-Locked Interactive Stem Sets:** Stage multi-layer stems (`drums`, `bass`, `melody`, `ambient`), normalize frame counts (`normalize_wav_frames`), and verify zero-frame drift (`verify_stem_sync`) before atomic commit.
- **Seamless Loop Crossfading:** Crossfade WAV loop boundaries (`crossfade_wav_loop`) using FFmpeg `acrossfade` with equal-power quarter-sine (`qsin`) curves while preserving target duration and PCM format.
- **Non-Destructive Godot 4 Integration:** Update `.import` sidecars (preserving `uid://` and unknown keys), add the `"Music"` bus to `default_bus_layout.tres`, emit `autoload/audio_manager.gd`, and optionally register the autoload in `project.godot`.
- **Offline Determinism & Testability:** Execute all 9 commands deterministically in `--fake` / `AI_AUDIO_BACKEND=fake` mode via [`FakeLyriaBackend`](../src/ai_audio_pipeline/backends/fake.py) and [`FakeMoodExtractor`](../src/ai_audio_pipeline/backends/mood.py).

### Non-Goals
- **Live DAW / Interactive Audio Engine:** Not a real-time mixer or synthesizer; hardware auditioning defaults to [`NullLiveAudioPlayer`](../src/ai_audio_pipeline/backends/playback.py) which raises `AudioPlaybackUnavailableError`.
- **Arbitrary Path Writing:** Never writes outside the caller-supplied `project_root`.
- **Interactive Scene Editing:** Does not parse or mutate `.tscn` scene files; wiring targets `.import`, `default_bus_layout.tres`, `autoload/audio_manager.gd`, and `project.godot` `[autoload]`.

## Design Invariants

1. **Strict Routing & Identifier Grammar:** All asset `name` and `track_id` values must match `^[a-z][a-z0-9_]{0,63}$` (`IDENTIFIER_RE` in [`paths.py`](../src/ai_audio_pipeline/paths.py)). Duration is bounded to `[1.0, 300.0]` seconds (`<= 30.0` for `lyria-3-clip-preview`), BPM to `[40, 240]`, and `crossfade_ms` to `0` or `[10, 5000]` and `<= 25%` of duration.
2. **Project-Root Path Confinement:** All output paths, input audio paths, mood images, and Godot config files resolve through `resolve_project_path` (`Path.resolve()` + `is_relative_to(root_resolved)`).
3. **Atomic File Replacement:** Every artifact and Godot config file is written via `atomic_write_bytes` / `atomic_write_text` (sibling `tempfile.mkstemp`, `os.fsync`, `os.replace`) so partial writes never corrupt project files.
4. **No Clobber by Default:** Overwriting existing audio files, `autoload/audio_manager.gd`, or exported agent rules requires explicit `overwrite=True` / `overwrite_manager=True`.
5. **All-or-Nothing Stem Sets:** `export_stem_set` stages and verifies all stem layers in a `tempfile.TemporaryDirectory()` via `verify_stem_sync(..., raise_on_mismatch=True)` before any stem is written to `project_root`.
6. **Uniform Dispatcher:** CLI and MCP handlers both construct typed Pydantic requests and call `dispatch` / `dispatch_sync` in [`dispatcher.py`](../src/ai_audio_pipeline/core/dispatcher.py).
7. **Secret Hygiene:** API keys (`GEMINI_API_KEY`, `GOOGLE_API_KEY`, or `credentials.toml`) are loaded lazily in [`read_api_key`](../src/ai_audio_pipeline/backends/google_genai.py) and stripped from exceptions and JSON error payloads by [`redact_secrets`](../src/ai_audio_pipeline/errors.py).

## Threat Model & Security Controls

| Trust Boundary / Asset | Threat | Enforced Control | Implementation |
|---|---|---|---|
| Caller-supplied file paths (`output_path`, `input_path`, `audio_path`, `image_paths`) | Path traversal (`..`), symlink escape outside `project_root`, NUL byte injection | Reject `\x00`; resolve symlinks (`resolve()`) and require `resolved == root_resolved` or `is_relative_to(root_resolved)` | [`resolve_project_path`](../src/ai_audio_pipeline/paths.py#L31-L62) |
| Asset identifiers & Godot bus names | Directory injection, INI/GDScript string breakout, control characters | Enforce `^[a-z][a-z0-9_]{0,63}$` on `name`/`track_id`; reject quotes, `\n`, `\r`, `\x00`, and blank values in `bus_name` | [`validate_identifier`](../src/ai_audio_pipeline/paths.py#L20-L28), [`_validate_bus_name`](../src/ai_audio_pipeline/godot/bus_layout.py#L17-L28) |
| Mood reference images (`image_paths`) | Excessive upload count, giant files (DoS), unsupported/non-regular files | Cap at `MAX_IMAGE_COUNT = 10`, `MAX_IMAGE_BYTES = 20 * 1024 * 1024` (20 MiB), regular files only, extensions `.png`, `.jpg`, `.jpeg`, `.webp` | [`validate_image_paths`](../src/ai_audio_pipeline/paths.py#L101-L132) |
| Google GenAI API credentials | Key leakage in exception messages, logs, or CLI/MCP stderr/JSON output | Lazy resolution; `redact_secrets` masks `AIza[0-9A-Za-z_-]{20,}`, env `GEMINI_API_KEY`/`GOOGLE_API_KEY`, and passed `extra_secrets` (`>= 4` chars) with `***REDACTED***` | [`redact_secrets`](../src/ai_audio_pipeline/errors.py#L12-L24), [`translate_sdk_error`](../src/ai_audio_pipeline/backends/google_genai.py#L84-L95) |
| External `ffmpeg` subprocess execution | Command injection via prompt/filename interpolation, hung processes | `subprocess.run(..., shell=False, timeout=timeout_seconds)` with argv list and numeric-only `filter_complex`; temp dir paths | [`SubprocessFFmpegRunner`](../src/ai_audio_pipeline/audio_fx.py#L97-L120), [`_build_filter_complex`](../src/ai_audio_pipeline/audio_fx.py#L186-L207) |
| Realtime PCM stream buffering & WAV parsing | Memory exhaustion from unbounded streams or malformed WAV headers | Hard cap `MAX_PCM_BYTES = 200 * 1024 * 1024` (200 MiB); validate `RIFF`/`WAVE` headers, channel/width bounds, and exact PCM byte length | [`MAX_PCM_BYTES`](../src/ai_audio_pipeline/wav_utils.py#L12), [`inspect_wav_bytes`](../src/ai_audio_pipeline/wav_utils.py#L64-L115) |
| Target workspace artifacts | Partial/corrupt writes on crash or concurrent access; accidental overwrite | Sibling temp file (`mkstemp`) + `fsync` + `os.replace`; `_ensure_can_write` blocks overwrites unless `overwrite=True` | [`atomic_write_bytes`](../src/ai_audio_pipeline/paths.py#L135-L149), [`_ensure_can_write`](../src/ai_audio_pipeline/core/pipeline.py#L172-L179) |

## Stem Backend Upgrade & Residual Risks

### Replaced Retired Realtime Backend (`models/lyria-realtime-exp` → `lyria-4`)
- Google retired the live `models/lyria-realtime-exp` endpoint (`BidiGenerateMusic` / `client.aio.live.music.connect`) on **2026-12-15**.
- [`GoogleGenAILyriaBackend.stream_realtime_pcm`](../src/ai_audio_pipeline/backends/google_genai.py) now routes stem generation to **`lyria-4`** via the `v1beta` Interactions API (`client.aio.interactions.create`), decoding/resampling outputs to 48 kHz 16-bit stereo PCM via `decode_audio_to_pcm_bytes` (with `models/lyria-realtime-exp` preserved as a legacy alias).
- Batch generation via `lyria-3.5` and `lyria-3-clip-preview` remains active on `api_version="v1alpha"` using `response_modalities=["AUDIO"]` (omitting `response_mime_type`); offline `--fake` / `AI_AUDIO_BACKEND=fake` remains fully supported.

### Residual Risks
- **System `ffmpeg` Dependency:** WAV decoding of `lyria-3.5` MP3 payloads and loop crossfading require an `ffmpeg` binary on `PATH` (failures raise `BackendResponseError` or `CrossfadeError`).
- **Symlink Parents on Non-Existent Destinations:** `resolve_project_path` resolves existing symlinks via `Path.resolve()`; if intermediate directories do not yet exist inside `project_root`, `mkdir(parents=True)` creates standard directories inside `project_root`.
- **Single-Host Concurrency:** Atomic writes prevent torn files, but no cross-process advisory file lock guards simultaneous writes to the same `project.godot` or `default_bus_layout.tres`.
- **Prompt/Image Cost & Latency:** Live `generate_music` and `GoogleGenAIMoodExtractor` (`gemini-2.5-flash`) calls are bounded only by `timeout_seconds` (default `60.0s`) and upstream API quotas.

See [Architecture](architecture.md) and [Godot Integration](godot-integration.md) for subsystem details.
