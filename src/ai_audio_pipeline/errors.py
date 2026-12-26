"""Typed error hierarchy and secret redaction for ai-audio-pipeline."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from urllib.parse import quote

_KEY_PATTERN = re.compile(r"AIza[0-9A-Za-z_-]{20,}")
_QUERY_SECRET_PATTERN = re.compile(
    r"([?&](?:key|api_key|access_token)=)[^&\s\"']+",
    re.IGNORECASE,
)
_HEADER_KEY_PATTERN = re.compile(r"(x-goog-api-key:\s*)[^\s\"']+", re.IGNORECASE)
_BEARER_PATTERN = re.compile(r"(Bearer\s+)[^\s\"']+", re.IGNORECASE)

_REGISTERED_SECRETS: set[str] = set()


def register_secret(secret: str) -> None:
    """Register an in-process secret (e.g. loaded from credentials.toml) for redaction."""
    cleaned = secret.strip()
    if len(cleaned) >= 4:
        _REGISTERED_SECRETS.add(cleaned)


def redact_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Strip Google/Gemini API keys, auth headers/params, and known secrets from text."""
    result = _KEY_PATTERN.sub("***REDACTED***", text)
    result = _QUERY_SECRET_PATTERN.sub(r"\1***REDACTED***", result)
    result = _HEADER_KEY_PATTERN.sub(r"\1***REDACTED***", result)
    result = _BEARER_PATTERN.sub(r"\1***REDACTED***", result)

    candidates: list[str] = list(_REGISTERED_SECRETS)
    for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = os.environ.get(env_name, "").strip()
        if val:
            candidates.append(val)
    for item in extra_secrets:
        cleaned = item.strip()
        if cleaned:
            candidates.append(cleaned)

    expanded: set[str] = set()
    for secret in candidates:
        if len(secret) >= 4:
            expanded.add(secret)
            encoded = quote(secret, safe="")
            if len(encoded) >= 4:
                expanded.add(encoded)

    for secret in sorted(expanded, key=len, reverse=True):
        result = result.replace(secret, "***REDACTED***")
    return result


def _redact_value(value: object, extra_secrets: Iterable[str] = ()) -> object:
    """Recursively redact secrets inside error detail containers."""
    if isinstance(value, str):
        return redact_secrets(value, extra_secrets)
    if isinstance(value, dict):
        return {k: _redact_value(v, extra_secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(v, extra_secrets) for v in value]
    if isinstance(value, tuple):
        return tuple(_redact_value(v, extra_secrets) for v in value)
    return value


class AudioPipelineError(Exception):
    """Base error for all pipeline failures with structured code and details."""

    code: str = "PIPELINE_ERROR"

    def __init__(self, message: str, *, details: dict[str, object] | None = None) -> None:
        safe_msg = redact_secrets(message)
        super().__init__(safe_msg)
        self.message = safe_msg
        raw_details = dict(details) if details else {}
        redacted = _redact_value(raw_details)
        self.details: dict[str, object] = redacted if isinstance(redacted, dict) else {}


class ValidationError(AudioPipelineError):
    """Raised when request fields, identifiers, or routing rules fail validation."""

    code: str = "VALIDATION_ERROR"

    def __init__(
        self,
        message: str,
        *,
        field: str = "",
        details: dict[str, object] | None = None,
    ) -> None:
        merged = dict(details) if details else {}
        if field:
            merged.setdefault("field", field)
        super().__init__(message, details=merged)
        self.field = field


class PathBoundaryError(AudioPipelineError):
    """Raised when a path escapes project_root or violates trust boundaries."""

    code: str = "PATH_BOUNDARY_ERROR"

    def __init__(
        self,
        message: str,
        *,
        path: str = "",
        details: dict[str, object] | None = None,
    ) -> None:
        merged = dict(details) if details else {}
        if path:
            merged.setdefault("path", redact_secrets(path))
        super().__init__(message, details=merged)
        self.path = redact_secrets(path)


class BackendUnavailableError(AudioPipelineError):
    """Raised when the audio generation backend or credentials are unavailable."""

    code: str = "BACKEND_UNAVAILABLE"


class BackendTimeoutError(AudioPipelineError):
    """Raised when a backend API call exceeds its configured deadline."""

    code: str = "BACKEND_TIMEOUT"


class BackendResponseError(AudioPipelineError):
    """Raised when a backend or audio payload is malformed or corrupt."""

    code: str = "BACKEND_RESPONSE_ERROR"


class StemSyncError(AudioPipelineError):
    """Raised when stems fail sample-rate, format, or frame-count alignment."""

    code: str = "STEM_SYNC_ERROR"


class CrossfadeError(AudioPipelineError):
    """Raised when FFmpeg loop-point crossfading fails or times out."""

    code: str = "CROSSFADE_ERROR"


class GodotIntegrationError(AudioPipelineError):
    """Raised when Godot project config or asset wiring fails."""

    code: str = "GODOT_INTEGRATION_ERROR"


class AudioPlaybackUnavailableError(AudioPipelineError):
    """Raised when live audio playback is requested without an available device."""

    code: str = "PLAYBACK_UNAVAILABLE"


EXIT_CODES: dict[str, int] = {
    AudioPipelineError.code: 1,
    ValidationError.code: 2,
    PathBoundaryError.code: 3,
    BackendUnavailableError.code: 4,
    BackendTimeoutError.code: 5,
    BackendResponseError.code: 6,
    StemSyncError.code: 7,
    CrossfadeError.code: 8,
    GodotIntegrationError.code: 9,
    AudioPlaybackUnavailableError.code: 10,
}
