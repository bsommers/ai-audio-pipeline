# Documentation Hub

Documentation for `ai-audio-pipeline` — automated Google Lyria music generation, FFmpeg loop processing, stem sync verification, and Godot 4 audio wiring.

Preview the [interactive documentation](index.html) locally. From the repository root, run
`.venv/bin/python -m http.server 8000 --bind 127.0.0.1 --directory docs` and open
[the local site](http://127.0.0.1:8000/).

> [!NOTE]
> **Realtime Status:** `models/lyria-realtime-exp` (`BidiGenerateMusic` / `aio.live.music.connect`) was retired by Google on 2026-12-15 and replaced by **`lyria-4`** via the `v1beta` Interactions API (`client.aio.interactions.create`, decoded/resampled to 48 kHz 16-bit stereo PCM). `lyria-3.5` and `lyria-3-clip-preview` remain active via `generate_content` on `v1alpha`, and `--fake` / `AI_AUDIO_BACKEND=fake` works offline across all 9 commands.

## User Documentation

| Document | Contents |
|---|---|
| [Running & Reference](running.md) | Prerequisites, install, credentials resolution, all 9 CLI commands, MCP stdio tools, exit codes (`0`–`10`), JSON error envelope, fake vs live matrix |
| [How-To Recipes](how-to.md) | 7 step-by-step recipes (BGM, MP3 loop, stinger, WAV crossfade, `--fake` multi-stem + Godot wiring, mood images, `verify.sh`/CI) and troubleshooting matrix |

## System Documentation

| Document | Contents |
|---|---|
| [Purpose & Design Goals](purpose.md) | Problem statement, design constraints, model/format routing policy, and non-goals |
| [Architecture](architecture.md) | Unified dispatcher, pipeline orchestration, backend protocols, and trust boundaries |
| [Godot 4 Integration](godot-integration.md) | `.import` sidecars, `default_bus_layout.tres`, `AudioManager.gd` (`AudioStreamSynchronized`), and `project.godot` autoload wiring |

## Developer Documentation

| Document | Contents |
|---|---|
| [Developer Guide](developer.md) | Code layout, adding commands or backends, verification tiers, coverage, ruff, and strict mypy |

## Diagrams & Brand Assets

| Asset | Contents |
|---|---|
| [Diagrams Index](diagrams/README.md) | ASCII, Mermaid (`.mmd`), and draw.io (`.drawio`) architecture, execution, and trust diagrams |
| [Hero Banner](assets/logo.svg) / [PNG](assets/logo.png) | Wide `1200x360` brand banner (`scripts/generate_brand_assets.py`) |
| [App Icon](assets/icon.svg) / [PNG](../assets/logo.png) | Square `512x512` emblem icon (legible at `32x32`–`512x512`) |
| Subsystem Icons | [core](assets/icons/icon-core.svg) · [backends](assets/icons/icon-backends.svg) · [audio](assets/icons/icon-audio.svg) · [godot](assets/icons/icon-godot.svg) · [surfaces](assets/icons/icon-surfaces.svg) · [verify](assets/icons/icon-verify.svg) |

## Project Records & Specs

| Document | Contents |
|---|---|
| [Checkpoint](CHECKPOINT.md) | Latest verified status, live API findings (`v1alpha`, MP3->WAV decode, `lyria-realtime-exp` retirement), and gate results |
| [Implementation Plan](plans/01-ai-audio-pipeline-plan.md) | Contract-first architecture plan and pre-build test matrix |
| [Build Specification](../spec/01-build-spec.md) | Original specification for directory conventions, model routing, and Godot wiring |
