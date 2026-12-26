# AGENTS.md

> **Bootstrap first.** Before using Game Factory tools in any game, read the [Game Factory Handbook](https://github.com/bilGameForge/game-factory-handbook#readme) and its [agent instructions](https://github.com/bilGameForge/game-factory-handbook/blob/main/AGENTS.md). Use its catalog to select tools, then follow the local setup instructions.

<!-- game-skills:start -->
## Game skills: everything stays coordinated

This applies to people and AI agents alike. Skills for this game factory live in [game-skills](https://github.com/bilGameForge/game-skills). Planned skill: `godot-adaptive-music`.

When you change a command, flag, format, paid behaviour or workflow here, update the skills that describe it in [game-skills](https://github.com/bilGameForge/game-skills) and this repo's [handbook](https://github.com/bilGameForge/game-factory-handbook) page in the same working session. If you cannot, write "game-skills update needed" or "Handbook update needed" in your pull request or checkpoint.

Check the [skill catalog](https://github.com/bilGameForge/game-skills/blob/HEAD/docs/CATALOG.md) before writing a new skill. New game skills go in game-skills, not here.
<!-- game-skills:end -->

## Fresh checkout

Install uv and FFmpeg. From the repository root run:

```bash
uv sync --locked --extra dev --python 3.13
scripts/verify.sh --quick
```

Use the fake provider for development. Local checks need no API key. The external swe-skills checkout, tool registry, build-tooling and cvm are optional. Use them when available for cross-platform work. Keep credentials out of sandbox inputs and request approval before paid runs.

## Credentials & Security
- Live Google GenAI/Lyria keys resolve lazily from `GEMINI_API_KEY` / `GOOGLE_API_KEY` env vars, then `AI_AUDIO_CREDENTIALS_FILE`, `$XDG_CONFIG_HOME/audio-build/credentials.toml`, or `~/.config/audio-build/credentials.toml`.
- Never print, log, or commit API keys; never pass `--dir` containing secrets to `cvm`.
- Ask before push, tag, publish, delete, or writes outside this repo.

## Gate Commands
```bash
# fast gate (lint + mypy + smoke + unit)
scripts/verify.sh --quick

# full 8-tier gate (lint, smoke, unit, integration, system, perf, stress, torture, security)
scripts/verify.sh

# coverage, lint & typecheck
.venv/bin/pytest -q -rs --cov=ai_audio_pipeline --cov-branch --cov-fail-under=90 tests/
.venv/bin/ruff check .
.venv/bin/mypy src tests
```

## Keep the Game Factory Handbook current

This repo is part of the Game Factory ecosystem, documented in the [Game Factory Handbook](https://github.com/bilGameForge/game-factory-handbook). When you change this repo's **purpose, CLI or entry points, status (for example released, published, renamed, made private), or its integration with other ecosystem repos**, update this repo's page in the handbook (`handbook/02-repos/<repo-id>.md`) and its entry in `catalog/repos.json`, in the same working session, and note it in your checkpoint. If you cannot edit the handbook from here, write the needed change in your checkpoint or hand-off under "Handbook update needed" so the orchestrator applies it. New repos: add a catalog entry, a page, and the README backlink (see the handbook's `docs/BACKLINK.md`). Never put secrets, build-host names or home-directory paths in handbook pages.

<!-- game-factory-handbook:start -->
## Game toolchain

Use the [handbook bootstrap](https://github.com/bilGameForge/game-factory-handbook/tree/docs/game-bootstrap/bootstrap) to find related tools.
With Node 20+ and the handbook’s `docs/game-bootstrap` branch, run this from the parent of both checkouts.

`node game-factory-handbook/scripts/bootstrap.mjs status --repo ai-audio-pipeline`.
Run the commands below inside `ai-audio-pipeline`. Preserve local project instructions.

### Test music integration with Godot 4

Use Python 3.11+ and follow this checkout's installation instructions. Inspect the offline stem workflow before choosing a project to modify.

```sh
.venv/bin/ai-audio --fake export-stems --help
```

Read [the Godot guide](docs/godot-integration.md) before wiring a project created by `game-factory`. Use `verify-sync` to check stem alignment and `crossfade-loop` with FFmpeg to smooth WAV loops. Plan separate sound effects in `audio-build-subsys`.

Agents should use a scratch project for fake exports. They can write audio, imports and project configuration even with `--fake`. Review changes before integrating them. Obtain budget approval before enabling a live provider.
<!-- game-factory-handbook:end -->
