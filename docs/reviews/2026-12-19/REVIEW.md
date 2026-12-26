# Repository Audit & Hardening Review (2026-12-19)

**Baseline:** `v0.1.0` (`a65c660`), `scripts/verify.sh` `PASS 15/15 23s`, `118 passed`, `93.72%` branch coverage.  
**Lenses:** Architecture/Code Review (`code-reviewer`, `pro`), Security/Trust-Boundary Audit (`security-auditor`, `pro`), Docs & Test Coverage Audit (`research`, `flash`).

## 1. Grades by Dimension

| Dimension | Pre-Hardening | Post-Hardening Target | Notes |
|---|---|---|---|
| Correctness & Atomicity | B | A | Closed TOCTOU overwrite race, added advisory `file_lock`, backup/restore stem commit |
| Security & Trust Boundaries | B- | A | Recursive detail redaction, URL-encoded/header/query secret stripping, `O_NOFOLLOW` bounded reads, FFmpeg `-nostdin`/`-protocol_whitelist file`/`-f`, `verify.sh` argv array fix |
| Verification & Coverage | A- | A+ | 8-tier gate + coverage >= 95% branch target |
| Docs & GitHub Hygiene | B- | A | Added `LICENSE`, `SECURITY.md`, `.github/workflows/ci.yml`, `.github/workflows/pages.yml`, fixed drifted `architecture.mmd`, built full-fidelity Pages hub |
| Live Feature Parity | C | A | Replaced retired `models/lyria-realtime-exp` with `lyria-4` (`v1beta` Interactions API) |

## 2. Remediated Findings

| Severity | Location | Finding | Resolution |
|---|---|---|---|
| High | `audio_fx.py` | Header-driven OOM / unbounded WAV read; missing `-nostdin`, `-protocol_whitelist file`, `-f`, `stdin=DEVNULL` | Added `MAX_WAV_BYTES`/`MAX_PCM_BYTES`/`MAX_SAMPLE_RATE` checks before read/pad, exact PCM byte check, `stdin=DEVNULL`, explicit demuxer/protocol flags, `qsin` equal-power crossfade |
| High | `scripts/verify.sh` | Command injection via `--match` inside `bash -c`; raw XML CDATA | Replaced `bash -c` with argv arrays; guarded `--tier`/`--match` arity; XML-escaped attrs and `]]>` |
| High | `pyproject.toml` | `mcp>=1.0` allows incompatible 1.x; unbounded deps | Pinned `pydantic>=2.0,<3`, `mcp>=2.3,<3`, `google-genai>=3.0,<4`, `setuptools>=68,<82`; added MIT metadata |
| High | `errors.py`, `cli.py`, `mcp_server.py` | Unredacted `exc.details` / `exc.json()` raw input; missing URL/header/query token redaction | Recursive `_redact_value` in `AudioPipelineError`, `register_secret()`, `include_input=False`, URL-encoded + Bearer/`x-goog-api-key`/query param regexes, redacted catch-all |
| High | `paths.py`, `core/pipeline.py` | TOCTOU overwrite race; non-atomic multi-stem commit; `0o600` output mode | `os.link` for `overwrite=False`, `file_lock` + backup/restore on `export_stem_set`, umask-masked `0o644` mode |
| Med | `backends/google_genai.py`, `mood.py` | Unredacted `__cause__`, unclosed `client.aio`, non-int `APIError.code`, uncapped mood text | Changed `from exc` → `from None`, `_maybe_close_client`, safe `code` parsing, `read_bounded_file_bytes`, sanitized/capped mood descriptor (`<= 256` chars) |
| Med | `godot/bus_layout.py`, `importer.py`, `wiring.py` | `\` escape in bus name, double `.import` read, unlocked RMW, clobbering custom `AudioManager=` | Rejected `\` and control chars, single read + size cap, `file_lock`, respected `overwrite_manager` |
| Med | `models.py`, `wav_utils.py`, `core/pipeline.py` | Blank prompts, unbounded `expected_sample_rate`, missing MP3 header check, silent invalid `AI_AUDIO_BACKEND` | Added validators/bounds, tightened `is_mp3_bytes`, validated MP3 output, rejected unknown `AI_AUDIO_BACKEND`, failed fast on `play_live=True` with `NullLiveAudioPlayer` |
| Med | Repo root / `.github/` | Missing `LICENSE`, `SECURITY.md`, `.github/workflows/ci.yml`, `.gitignore` secret entries | Added MIT `LICENSE`, `SECURITY.md`, minute-conserving `ci.yml`, secret patterns in `.gitignore` |
| Low | `docs/diagrams/architecture.mmd` | `MoodProto` falsely pointed to `v1alpha` → `lyria-3.5` | Updated edge to `gemini-2.5-flash` (default API) |

## 3. Deferred / Noted

- Live paid `lyria-4` network smoke test requires explicit user confirmation (not executed automatically).
- `actions/checkout@v4` / `actions/setup-python@v5` in `.github/workflows/*.yml` can be pinned to commit SHAs when desired.
- Existing `crossfade_wav_loop` keeps `else` branch for `input_dur < target_dur + fade_s` to preserve the documented edge contract in `tests/integration/test_crossfade.py`.
