# Developer Guide

Architecture, contracts, extension recipes, verification gates, and SDK gotchas for `ai-audio-pipeline`.

## 1. Development Setup

Requires Python `>=3.11` (developed on 3.13) and [FFmpeg](running.md#macos-setup) for MP3 decoding, resampling and loop crossfading.

```bash
uv sync --locked --extra dev --python 3.13
```

Core tooling configured in [pyproject.toml](../pyproject.toml):

| Tool | Config / Usage | Notes |
|---|---|---|
| `pytest` | `asyncio_mode = "auto"`, `testpaths = ["tests"]` | `pytest-asyncio>=0.24`, `pytest-cov>=5.0` |
| `ruff` | `line-length = 100`, `target-version = "py311"` | Rules: `E`, `F`, `I`, `B`, `UP`, `S`, `RUF` (`S101` ignored; `S105`, `S106`, `S603` ignored in `tests/**`) |
| `mypy` | `strict = true`, `mypy_path = "src"` | `ignore_missing_imports = true` for `google.*` and `mcp.*` |

Entrypoints installed by editable setup:
- `ai-audio` → `ai_audio_pipeline.cli:main`
- `lyria-mcp` → `ai_audio_pipeline.mcp_server:main` (also via [lyria_mcp.py](../lyria_mcp.py))

## 2. Repository Layout & Dependency Boundaries

Dependencies flow strictly downward from surfaces to core, domain workers, and foundational leaf modules:

```text
Surfaces          cli.py  |  mcp_server.py  |  __init__.py (public API)
                    │            │
                    ▼            ▼
Dispatcher        core/dispatcher.py (COMMAND_REGISTRY, dispatch, dispatch_sync)
                    │
        ┌───────────┴───────────┐
        ▼                       ▼
Orchestration     core/pipeline.py      godot/{importer,bus_layout,templates,wiring}.py
                    │                           │
        ┌───────────┼───────────────┐           │
        ▼           ▼               ▼           │
Adapters/FX   backends/*      audio_fx.py   wav_utils.py
                    │               │           │
                    └───────────────┴─────┬─────┘
                                          ▼
Leaf Contracts    models.py  |  errors.py  |  paths.py
```

### Package Layout

| Path | Responsibility |
|---|---|
| [src/ai_audio_pipeline/__init__.py](../src/ai_audio_pipeline/__init__.py) | Public Python API exports and `__version__` |
| [src/ai_audio_pipeline/models.py](../src/ai_audio_pipeline/models.py) | Frozen Pydantic v2 request/result contracts, `CommandRequest`/`CommandResult` unions, domain enums |
| [src/ai_audio_pipeline/errors.py](../src/ai_audio_pipeline/errors.py) | `AudioPipelineError` hierarchy, `EXIT_CODES`, `redact_secrets()` |
| [src/ai_audio_pipeline/paths.py](../src/ai_audio_pipeline/paths.py) | `validate_identifier()`, `resolve_project_path()`, `to_res_path()`, `resolve_audio_output_path()`, `validate_image_paths()`, `atomic_write_bytes()` |
| [src/ai_audio_pipeline/wav_utils.py](../src/ai_audio_pipeline/wav_utils.py) | `pcm_to_wav_bytes()`, `inspect_wav_bytes()`, `inspect_wav()`, `normalize_wav_frames()`, `verify_stem_sync()` |
| [src/ai_audio_pipeline/audio_fx.py](../src/ai_audio_pipeline/audio_fx.py) | `SubprocessFFmpegRunner`, `is_mp3_bytes()`, `decode_mp3_to_wav_bytes()`, `validate_crossfade_ms()`, `crossfade_wav_loop()` |
| [src/ai_audio_pipeline/backends/](../src/ai_audio_pipeline/backends/__init__.py) | `base.py` protocols, `fake.py` deterministic backend, `google_genai.py` live Lyria backend, `mood.py`, `playback.py` |
| [src/ai_audio_pipeline/core/pipeline.py](../src/ai_audio_pipeline/core/pipeline.py) | `PipelineContext`, `default_context()`, `STEM_LAYER_SPECS`, `validate_music_routing()`, async/sync pipeline handlers |
| [src/ai_audio_pipeline/core/dispatcher.py](../src/ai_audio_pipeline/core/dispatcher.py) | `COMMAND_REGISTRY`, typed `@overload` `dispatch()` and `dispatch_sync()` |
| [src/ai_audio_pipeline/godot/](../src/ai_audio_pipeline/godot/__init__.py) | `importer.py` (`.import` sidecars), `bus_layout.py` (`default_bus_layout.tres`), `templates.py` (`AudioManager.gd` & rules), `wiring.py` |
| [src/ai_audio_pipeline/cli.py](../src/ai_audio_pipeline/cli.py) | `argparse` CLI (`CLI_COMMANDS`, `build_parser()`, `main()`) |
| [src/ai_audio_pipeline/mcp_server.py](../src/ai_audio_pipeline/mcp_server.py) | `mcp.server.mcpserver.MCPServer("google-lyria")` stdio server (`MCP_TOOL_NAMES`, `create_mcp_server()`) |

## 3. Contract Catalog

### Domain Enums ([models.py](../src/ai_audio_pipeline/models.py))

| Enum | Values |
|---|---|
| `MusicModel` | `LYRIA_4 = "lyria-4"`, `LYRIA_3_5 = "lyria-3.5"`, `LYRIA_3_CLIP = "lyria-3-clip-preview"`, `LYRIA_REALTIME = "models/lyria-realtime-exp"` |
| `AudioFormat` | `WAV = "wav"`, `MP3 = "mp3"` |
| `StemLayer` | `DRUMS = "drums"`, `BASS = "bass"`, `MELODY = "melody"`, `AMBIENT = "ambient"` |
| `LoopKind` | `BGM = "bgm"`, `LOOP = "loop"`, `STEM = "stem"`, `STINGER = "stinger"` |
| `CommandName` | 9 commands listed below |

### Command Matrix

Every `CommandName` is parity-tested across Python `dispatch()`, CLI `ai-audio`, and MCP `lyria-mcp`:

| `CommandName` | Request Model | Result Model | CLI Subcommand (`CLI_COMMANDS`) | MCP Tool Name |
|---|---|---|---|---|
| `GENERATE_MUSIC` | `GenerateMusicRequest` | `GenerateMusicResult` | `generate-music` | `generate_music` |
| `STREAM_REALTIME_MUSIC` | `StreamRealtimeRequest` | `StreamRealtimeResult` | `stream-realtime` | `stream_realtime_music` |
| `EXPORT_STEM_SET` | `ExportStemSetRequest` | `ExportStemSetResult` | `export-stems` | `export_stem_set` |
| `VERIFY_STEM_SYNC` | `VerifyStemSyncRequest` | `StemSyncReport` | `verify-sync` | `verify_stem_sync` |
| `CROSSFADE_LOOP` | `CrossfadeLoopRequest` | `CrossfadeLoopResult` | `crossfade-loop` | `crossfade_loop` |
| `CONFIGURE_GODOT_IMPORT` | `GodotImportRequest` | `GodotImportResult` | `godot import-config` | `configure_godot_import` |
| `ENSURE_MUSIC_BUS` | `EnsureMusicBusRequest` | `EnsureMusicBusResult` | `godot ensure-bus` | `ensure_music_bus` |
| `WIRE_GODOT_PROJECT` | `WireGodotProjectRequest` | `WireGodotProjectResult` | `godot wire` | `wire_godot_project` |
| `EXPORT_AGENT_RULES` | `ExportAgentRulesRequest` | `ExportAgentRulesResult` | `godot export-rules` | `export_agent_rules` |

Routing constraints enforced by [`validate_music_routing`](../src/ai_audio_pipeline/core/pipeline.py#L118-L157):
- `lyria-4` accepts `bgm`, `loop` and `stinger` up to 300 seconds. WAV output uses 48 kHz, 16-bit stereo PCM. MP3 output requires an MP3 response from the provider.
- `lyria-3.5`: requires `audio_format="wav"` and `kind` in `("bgm", "stinger")`.
- `lyria-3-clip-preview`: requires `audio_format="mp3"`, `kind="loop"`, and `duration_seconds <= 30.0`.
- `crossfade_ms > 0`: only valid for `audio_format="wav"`, `10 <= crossfade_ms <= 5000`, and `<= 25%` of `duration_seconds`.

### Error & Exit Code Mapping ([errors.py](../src/ai_audio_pipeline/errors.py))

All errors inherit from `AudioPipelineError` and pass messages through `redact_secrets()` (stripping `AIza...` patterns, `GEMINI_API_KEY`, `GOOGLE_API_KEY`, and explicit extra secrets):

| Exception Class | `code` | `EXIT_CODES` |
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

## 4. Backend Protocols & Fault Injection

Protocols in [src/ai_audio_pipeline/backends/base.py](../src/ai_audio_pipeline/backends/base.py) are injected via [`PipelineContext`](../src/ai_audio_pipeline/core/pipeline.py#L91-L99):

- **`LyriaBackend`**
  - `async def generate_music_bytes(*, model: str, prompt: str, audio_format: str, duration_seconds: float, image_paths: list[Path], timeout_seconds: float) -> bytes`
  - `async def stream_realtime_pcm(*, model: str, prompt: str, bpm: int, duration_seconds: float, mute_drums: bool, mute_bass: bool, timeout_seconds: float) -> bytes` (contract: raw `48 kHz`, `16-bit` signed LE, stereo PCM bytes)
  - Implementations: [`GoogleGenAILyriaBackend`](../src/ai_audio_pipeline/backends/google_genai.py), [`FakeLyriaBackend`](../src/ai_audio_pipeline/backends/fake.py)
- **`MoodExtractor`**
  - `async def extract_mood(self, image_paths: list[Path], timeout_seconds: float) -> str`
  - Implementations: [`GoogleGenAIMoodExtractor`](../src/ai_audio_pipeline/backends/mood.py), [`FakeMoodExtractor`](../src/ai_audio_pipeline/backends/mood.py)
- **`LiveAudioPlayer`**
  - `def play_pcm(self, pcm_bytes: bytes, sample_rate: int, channels: int, sample_width: int) -> None`
  - Implementations: [`NullLiveAudioPlayer`](../src/ai_audio_pipeline/backends/playback.py) (raises `AudioPlaybackUnavailableError`), [`RecordingLiveAudioPlayer`](../src/ai_audio_pipeline/backends/playback.py)
- **`FFmpegRunner`**
  - `def run(self, argv: list[str], timeout_seconds: float) -> tuple[int, str, str]`
  - Implementation: [`SubprocessFFmpegRunner`](../src/ai_audio_pipeline/audio_fx.py#L85-L107) (`shell=False`)

### `FakeLyriaBackend` Fault Injection

[`FakeLyriaBackend`](../src/ai_audio_pipeline/backends/fake.py#L84-L169) accepts `faults: dict[int, FaultKind] | None` keyed by 0-based `call_count` across both `generate_music_bytes` and `stream_realtime_pcm`, recording every call in `self.calls`:

| `FaultKind` Value | Behavior |
|---|---|
| Any `Exception` instance | Raised immediately on that `call_idx` (e.g., `BackendTimeoutError`, `BackendUnavailableError`) |
| `"corrupt_wav"` | Returns `b"CORRUPT"` from `generate_music_bytes` or `b"\x00\x01\x02"` from `stream_realtime_pcm` |
| `"frame_drift"` | Adds 1 extra stereo frame (`+4` bytes) to `stream_realtime_pcm` output to trigger/test `normalize_wav_frames` or `StemSyncError` |

## 5. Extension Recipes

### `lyria-4` (`v1beta`) Stem & Track Backend

[`GoogleGenAILyriaBackend.stream_realtime_pcm`](../src/ai_audio_pipeline/backends/google_genai.py) and `generate_music_bytes(..., model="lyria-4")` call `client.aio.interactions.create` on `api_version="v1beta"` (`store=False`), decode/resample audio outputs to `48000` Hz `16-bit` stereo PCM via `decode_audio_to_pcm_bytes`, bound payloads with `MAX_WAV_BYTES` / `MAX_PCM_BYTES`, enforce `asyncio.wait_for(..., timeout=timeout_seconds)`, close `client.aio`, and translate SDK errors via `translate_sdk_error(exc, api_key) from None`. Legacy `models/lyria-realtime-exp` calls are transparently aliased to `lyria-4`.

### Adding a New Command Across All Surfaces

`test_surface_registry_completeness` in [tests/system/test_surface_parity.py](../tests/system/test_surface_parity.py#L371-L381) enforces 1:1 registration across `CommandName`, `CLI_COMMANDS`, `MCP_TOOL_NAMES`, and `PARITY_CASES`:

1. **[models.py](../src/ai_audio_pipeline/models.py) & [__init__.py](../src/ai_audio_pipeline/__init__.py)**: add the `CommandName` member, frozen `<Cmd>Request` / `<Cmd>Result` models, add both to `CommandRequest` / `CommandResult` unions, and re-export in `__init__.py` (`__all__`).
2. **[core/pipeline.py](../src/ai_audio_pipeline/core/pipeline.py)** (or `godot/`): implement the handler taking `(req: <Cmd>Request, ctx: PipelineContext)` (or `(req)` if pure project-local), enforcing `resolve_project_path` / `validate_identifier` / `atomic_write_bytes`.
3. **[core/dispatcher.py](../src/ai_audio_pipeline/core/dispatcher.py)**: add `CommandName.<NEW>: <Cmd>Request` to `COMMAND_REGISTRY`, add `@overload` signatures for `dispatch()` and `dispatch_sync()`, and add the `isinstance(request, <Cmd>Request)` branch in `dispatch()`.
4. **[cli.py](../src/ai_audio_pipeline/cli.py)**: register the CLI subcommand path in `CLI_COMMANDS`, add `_build_<cmd>_request(args)`, and add the subparser in `build_parser()` with `parents=[global_opts]` and `set_defaults(request_builder=...)`.
5. **[mcp_server.py](../src/ai_audio_pipeline/mcp_server.py)**: add `@server.tool(name=CommandName.<NEW>.value, structured_output=True)` inside `create_mcp_server()`, delegating through `_execute_tool(ctx, lambda: <Cmd>Request(...))` with JSON-friendly parameter types (`str` paths converted via `Path(...)`).
6. **[tests/system/test_surface_parity.py](../tests/system/test_surface_parity.py)**: append a `ParityCase` to `PARITY_CASES` plus negative error cases if new validation/boundary rules apply.

## 6. Verification & 8-Tier Test Suite

All verification is orchestrated by [scripts/verify.sh](../scripts/verify.sh), which auto-discovers `lint` plus all `tests/<tier>/test_*.py` files:

| Tier | Discovered Stages | Focus |
|---|---|---|
| `lint` | `lint` | `ruff check . && mypy src tests` |
| `smoke` | `smoke:test_cli_and_mcp_boot` | CLI `--help` & MCP stdio server boot |
| `unit` | `unit:test_backends`, `unit:test_godot_emitters`, `unit:test_pipeline`, `unit:test_validation`, `unit:test_wav_utils` | Isolated unit logic, routing, WAV headers, Godot emitters |
| `integration` | `integration:test_crossfade`, `integration:test_godot_idempotency`, `integration:test_stem_workflow` | Real FFmpeg crossfades, Godot `.import`/`.tres` idempotency, multi-stem staging |
| `system` | `system:test_surface_parity` | API / CLI / MCP structured output & error code parity |
| `perf` | `perf:test_pipeline_budgets` | Latency and throughput budgets |
| `stress` | `stress:test_concurrency` | Concurrent dispatch safety |
| `torture` | `torture:test_fault_injection` | Mid-pipeline timeouts, drops, corrupt WAVs, zero orphaned files |
| `security` | `security:test_trust_boundaries` | Traversal, symlink escapes, NUL bytes, secret redaction |

### `scripts/verify.sh` Flags & Exit Codes

```bash
scripts/verify.sh                        # full 8-tier gate (all 15 stages)
scripts/verify.sh --quick                # fast gate: lint, smoke, unit
scripts/verify.sh --tier smoke,unit      # run comma-separated tiers
scripts/verify.sh --only unit:test_backends system:test_surface_parity
scripts/verify.sh --only unit:test_backends --match fake_backend
scripts/verify.sh --failed               # re-run only stages that failed last run
scripts/verify.sh --list                 # print stage<TAB>tier inventory
scripts/verify.sh --status               # print last one-line summary without running
scripts/verify.sh --report               # print target/verify/report.md
```

Exit codes: `0` all pass, `1` any fail, `2` CLI usage error or unmatched stage.

### Coverage Gate & Output Artifacts

Run branch coverage directly (required minimum `>= 90%`):

```bash
.venv/bin/pytest -q -rs --cov=ai_audio_pipeline --cov-branch --cov-fail-under=90 tests/
```

`scripts/verify.sh` writes hierarchical outputs under `target/verify/`:
- `target/verify/STATUS` — single word `PASS` or `FAIL`
- `target/verify/summary.tsv` — `stage<TAB>tier<TAB>PASS|FAIL<TAB>secs`
- `target/verify/report.md` — markdown summary table linking to logs/failure excerpts
- `target/verify/junit.xml` — JUnit XML report
- `target/verify/<stage>/status`, `target/verify/<stage>/fail.txt` (`<=40` lines on failure), `target/verify/<stage>/log`

## 7. Known API & SDK Gotchas

- **`v1alpha` API version required**: `models/lyria-3.5` and `models/lyria-3-clip-preview` return `404 NOT_FOUND` on default `v1`/`v1beta`. [`GoogleGenAILyriaBackend._build_client`](../src/ai_audio_pipeline/backends/google_genai.py#L125-L130) explicitly sets `http_options={"api_version": "v1alpha"}`.
- **`response_mime_type` rejected by Lyria**: `GenerateContentRequest` rejects `audio/*` in `response_mime_type`; pass only `types.GenerateContentConfig(response_modalities=["AUDIO"])` ([google_genai.py](../src/ai_audio_pipeline/backends/google_genai.py#L156-L157)).
- **MP3 bytes inside WAV requests**: `lyria-3.5` returns `audio/mpeg` (`ID3...`) even when `audio_format="wav"`. [`generate_music`](../src/ai_audio_pipeline/core/pipeline.py#L221-L226) detects MP3 headers via `is_mp3_bytes()` and transcodes via `decode_mp3_to_wav_bytes()` (FFmpeg `pcm_s16le`) before WAV inspection and crossfading.
- **`mcp 2.3.0` server class**: `mcp>=1.0` in `2.3.0` exposes `MCPServer` at `mcp.server.mcpserver.MCPServer` rather than legacy `FastMCP`; keep [mcp_server.py](../src/ai_audio_pipeline/mcp_server.py#L10) aligned with this import and `structured_output=True`.
- **`lyria-4` uses `v1beta` Interactions API**: `client.aio.interactions.create(model="lyria-4", input=..., store=False)` replaces the retired `models/lyria-realtime-exp` `BidiGenerateMusic` endpoint (shut down 2026-12-15); `decode_audio_to_pcm_bytes` normalizes WAV/MP3 outputs to 48 kHz 16-bit stereo PCM.
- **Transient empty audio response**: `lyria-3.5` has occasionally returned a `GenerateContentResponse` with no `inline_data.data` audio payload; `_extract_audio_bytes()` raises `BackendResponseError("Lyria backend returned no audio bytes")`, and callers should retry.
