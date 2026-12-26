# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| `0.1.x` / `0.2.x` | Yes |

## Reporting a Vulnerability

Please report security issues privately via GitHub Security Advisories at
<https://github.com/bilGameForge/ai-audio-pipeline/security/advisories/new>.
Do **not** open public issues containing API keys, exploit payloads, or credentials.

## Credential & Trust-Boundary Guarantees

- Live API keys (`GEMINI_API_KEY`, `GOOGLE_API_KEY`) are loaded lazily from environment variables
  or `credentials.toml` (capped at 64 KiB, `O_NOFOLLOW`), registered for recursive redaction in
  error messages, details, logs, and CLI/MCP JSON envelopes, and never written to disk.
- All file reads/writes are strictly confined inside `project_root` via resolved symlink checks.
- FFmpeg invocations strictly use `shell=False`, `-nostdin`, `-protocol_whitelist file`, explicit
  input demuxers (`-f mp3` / `-f wav`), and bounded PCM/WAV memory limits (`MAX_PCM_BYTES = 200 MiB`).
