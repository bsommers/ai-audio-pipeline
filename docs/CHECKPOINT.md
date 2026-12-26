---
status: COMPLETE — audit hardening, GitHub Pages site, and Lyria 4 (v1beta) backend verified locally
next: Review diff and approve commit/push/tag v0.2.0 (and optional paid live lyria-4 smoke test)
depends: []
---

# Checkpoint — ai-audio-pipeline Status

**Timestamp:** 2026-12-25  
**Branch / Remote:** `main` → `origin` (`https://github.com/bilGameForge/ai-audio-pipeline.git`, base `11e59f7`, tag `v0.1.0` at `a65c660`)  
**Review Report:** [`docs/reviews/2026-12-19/REVIEW.md`](reviews/2026-12-19/REVIEW.md)  
**Plan:** [`docs/plans/01-ai-audio-pipeline-plan.md`](plans/01-ai-audio-pipeline-plan.md)

## Status
Completed user-requested sequence **2 (audit & harden) → 3 (GitHub Pages docs site) → 1 (replace retired `models/lyria-realtime-exp` with `lyria-4` `v1beta`)**:

1. **Audit & Hardening (Item 2):**
   - 3-lens audit (`code-reviewer`, `security-auditor`, `research`) recorded in `docs/reviews/2026-12-19/REVIEW.md`.
   - Security & correctness fixes across `errors.py` (recursive detail redaction, URL/Bearer/header/query regexes, `register_secret`), `cli.py`/`mcp_server.py` (`include_input=False`, redacted catch-all), `wav_utils.py`/`audio_fx.py` (`MAX_PCM_BYTES`/`MAX_WAV_BYTES`/`MAX_SAMPLE_RATE` pre-read caps, `stdin=DEVNULL`, `-nostdin`, `-protocol_whitelist file`, `-f mp3`/`-f wav`, tightened `is_mp3_bytes`, equal-power `qsin` crossfade), `paths.py` (`read_bounded_file_bytes` with `O_NOFOLLOW`, `os.link` for `overwrite=False`, `file_lock`, umask-masked `0o644`), `core/pipeline.py` (validated `AI_AUDIO_BACKEND`, backup/restore multi-stem commit, fail-fast `play_live` guard), `godot/*.py` (reject `\`/control chars in bus names, `file_lock`, single `.import` read, respect `overwrite_manager`, `RegEx` guard in `AudioManager.gd`), `backends/{google_genai,mood}.py` (`from None` error stripping, `client.aio.aclose()`, sanitized mood text cap).
   - Hardened `scripts/verify.sh` (argv arrays instead of `bash -c`, `--tier`/`--match` arity checks, XML escaping, empty-summary check), `pyproject.toml` (compatible bounds + MIT metadata + Ruff `S101` scoped to `tests/**`), `.gitignore` (secret patterns + `site-src/node_modules/`).
   - Added `LICENSE`, `SECURITY.md`, `.github/workflows/ci.yml`, `.github/workflows/pages.yml`.

2. **GitHub Pages Docs Site (Item 3):**
   - Built offline-bundled TypeScript viewer in `site-src/` (`md-viewer.ts` → `docs/assets/js/md-viewer.js` `182K` + split Mermaid chunks) with vendored `github-markdown-dark.css`, `hljs.css`, `katex.min.css`, and `fonts/`.
   - Created `docs/.nojekyll`, `docs/index.html` (obsidian/neon-cyan theme, 9-command explorer, diagrams switcher, quickstart recipes, doc hub cards with sibling raw/download links, `#md-viewer`), `tests/unit/test_docs_pages.py`, and bidirectional links in `README.md` / `docs/README.md`.
   - Headless Playwright fidelity test (`chrome-headless-shell`) passed inside sandbox (`PLAYWRIGHT_FIDELITY: PASS`, including XSS stripping, link rewrites, Mermaid SVG, KaTeX, GFM alerts, footnotes, path traversal rejection).

3. **Lyria 4 (`v1beta`) Replacement (Item 1):**
   - Added `MusicModel.LYRIA_4 = "lyria-4"` (`models/lyria-realtime-exp` retained as deprecated legacy alias) and expanded `GenerateMusicRequest.model` across Python API, CLI (`ai-audio`), and MCP (`lyria-mcp`).
   - Added `decode_audio_to_pcm_bytes()` in `audio_fx.py` (48 kHz 16-bit stereo WAV fast-path + FFmpeg decode/resample).
   - Implemented `lyria-4` `v1beta` Interactions API (`client.aio.interactions.create(..., store=False)`) in `GoogleGenAILyriaBackend` for both `generate_music_bytes` and `stream_realtime_pcm`, removing the disabled commented-out `BidiGenerateMusic` block.
   - Updated `FakeLyriaBackend`, `core/pipeline.py`, `godot/templates.py`, `README.md`, `docs/*.md`, `docs/diagrams/*`, and `docs/index.html`.

## Verified Gate Outputs
- `scripts/verify.sh` → `PASS 19/19 18s` (lint + smoke + unit + integration + system + perf + stress + torture + security)
- `.venv/bin/pytest -q -rs --cov=ai_audio_pipeline --cov-branch --cov-fail-under=90 tests/` → `143 passed`, `95.32%` branch coverage

## Handbook update needed / game-skills update needed
- `game-factory-handbook` (`handbook/02-repos/ai-audio-pipeline.md`, `catalog/repos.json`): update realtime status from disabled `models/lyria-realtime-exp` to active `lyria-4` (`v1beta` Interactions API) and note GitHub Pages docs site (`https://bilgameforge.github.io/ai-audio-pipeline/`).
- `game-skills`: reflect `lyria-4` (`v1beta`) model support and macOS Homebrew FFmpeg auto-discovery when authoring planned skill `godot-adaptive-music`.
- `.venv/bin/pytest -q -rs --cov=ai_audio_pipeline --cov-branch --cov-fail-under=95 tests/` → `130 passed in 22.90s`, **`95.25%` branch coverage**
- `npm --prefix site-src run typecheck` → exit `0`
- Headless Playwright Markdown fidelity smoke test → `PLAYWRIGHT_FIDELITY: PASS`
- Secret & absolute local path scan → zero `/home/bill/` paths or live API keys (only synthetic test strings in `tests/`)

## Working Tree Notes
- All changes are local and uncommitted. No `git push`, tags, or paid live `lyria-4` API calls have been executed.
- `site-src/node_modules/` is gitignored.

## Next Steps
1. Review `git status` / `git diff` and confirm commit + `git push` + optional `v0.2.0` tag.
2. Enable GitHub Pages (Source: GitHub Actions or `main` `/docs`) if not yet enabled in repository settings.
3. Optionally run a paid live `lyria-4` (`v1beta`) smoke test once approved.
