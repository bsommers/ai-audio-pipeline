"""Google GenAI (Lyria) backend for batch music generation and realtime PCM streaming."""

from __future__ import annotations

import asyncio
import base64
import binascii
import os
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from ai_audio_pipeline.audio_fx import decode_audio_to_pcm_bytes
from ai_audio_pipeline.backends.base import FFmpegRunner
from ai_audio_pipeline.errors import (
    AudioPipelineError,
    BackendResponseError,
    BackendTimeoutError,
    BackendUnavailableError,
    ValidationError,
    redact_secrets,
    register_secret,
)
from ai_audio_pipeline.models import MusicModel
from ai_audio_pipeline.paths import MAX_IMAGE_BYTES, read_bounded_file_bytes
from ai_audio_pipeline.wav_utils import MAX_PCM_BYTES as MAX_PCM_BYTES
from ai_audio_pipeline.wav_utils import MAX_WAV_BYTES

_MAX_CREDENTIAL_BYTES = 64 * 1024
_REALTIME_SAMPLE_RATE = 48000
_REALTIME_CHANNELS = 2
_BYTES_PER_FRAME = 4  # 16-bit stereo

_IMAGE_MIME_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


_CREDENTIAL_KEYS = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "gemini_api_key", "google_api_key")


def default_credentials_path() -> Path:
    """Resolve the default TOML credentials path for Lyria/Gemini API keys."""
    override = os.environ.get("AI_AUDIO_CREDENTIALS_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser() / "audio-build" / "credentials.toml"
    return Path.home() / ".config" / "audio-build" / "credentials.toml"


def _extract_key_from_mapping(data: dict[str, Any]) -> str | None:
    for key in _CREDENTIAL_KEYS:
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for section in ("gemini", "google"):
        nested = data.get(section)
        if isinstance(nested, dict):
            for key in _CREDENTIAL_KEYS:
                val = nested.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
    return None


def read_api_key(*, credentials_path: Path | None = None) -> str:
    """Lazily read GEMINI_API_KEY or GOOGLE_API_KEY from env or credentials.toml."""
    for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        value = os.environ.get(env_name, "").strip()
        if value:
            register_secret(value)
            return value

    explicit_override = os.environ.get("AI_AUDIO_CREDENTIALS_FILE", "").strip()
    cred_path = credentials_path if credentials_path is not None else default_credentials_path()
    if explicit_override and credentials_path is None and not cred_path.is_file():
        raise BackendUnavailableError(
            f"Configured AI_AUDIO_CREDENTIALS_FILE does not exist: {cred_path.name}"
        )
    if cred_path.is_file():
        try:
            raw_bytes = read_bounded_file_bytes(
                cred_path, _MAX_CREDENTIAL_BYTES, field="credentials_path"
            )
            parsed = tomllib.loads(raw_bytes.decode("utf-8"))
        except (ValidationError, OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            raise BackendUnavailableError(
                f"Failed to read credentials file {cred_path.name}"
            ) from None
        if isinstance(parsed, dict):
            found = _extract_key_from_mapping(parsed)
            if found:
                register_secret(found)
                return found

    raise BackendUnavailableError(
        "Missing GEMINI_API_KEY or GOOGLE_API_KEY in environment or "
        "~/.config/audio-build/credentials.toml"
    )


def image_mime_type(path: Path) -> str:
    """Return MIME type for a validated image extension."""
    return _IMAGE_MIME_TYPES.get(path.suffix.lower(), "application/octet-stream")


def translate_sdk_error(exc: Exception, api_key: str) -> AudioPipelineError:
    """Wrap SDK/network exceptions into typed pipeline errors with secret redaction."""
    safe_detail = redact_secrets(str(exc), [api_key])
    if isinstance(exc, (OSError, ConnectionError)):
        return BackendUnavailableError(f"Lyria backend network error: {safe_detail}")
    if isinstance(exc, genai_errors.APIError):
        raw_code = getattr(exc, "code", 0)
        code_int = 0
        if isinstance(raw_code, int):
            code_int = raw_code
        elif isinstance(raw_code, str) and raw_code.isdigit():
            code_int = int(raw_code)
        if code_int in (401, 403, 429) or code_int >= 500:
            return BackendUnavailableError(f"Lyria backend unavailable ({raw_code}): {safe_detail}")
        return BackendResponseError(f"Lyria backend API error ({raw_code}): {safe_detail}")
    return BackendResponseError(f"Lyria backend failed: {safe_detail}")


def _extract_audio_bytes(response: object) -> bytes:
    """Extract inline audio bytes from a GenerateContentResponse-like object."""
    candidates = getattr(response, "candidates", None) or []
    for candidate in candidates:
        content = getattr(candidate, "content", None)
        parts = getattr(content, "parts", None) or []
        for part in parts:
            inline = getattr(part, "inline_data", None)
            data = getattr(inline, "data", None) if inline is not None else None
            if isinstance(data, (bytes, bytearray)) and len(data) > 0:
                if len(data) > MAX_WAV_BYTES:
                    raise BackendResponseError(
                        f"Lyria audio payload exceeds MAX_WAV_BYTES ({len(data)} > {MAX_WAV_BYTES})"
                    )
                return bytes(data)
    raise BackendResponseError("Lyria backend returned no audio bytes")


async def _maybe_close_client(client: Any) -> None:
    """Best-effort close of async SDK client sessions."""
    aio = getattr(client, "aio", None)
    aclose = getattr(aio, "aclose", None)
    if callable(aclose):
        try:
            await aclose()
        except Exception:  # noqa: S110
            pass


def _extract_interaction_audio_bytes(interaction: object) -> tuple[bytes, str | None]:
    """Extract raw audio bytes and MIME type from an Interactions API response."""
    output_audio = getattr(interaction, "output_audio", None)
    data = getattr(output_audio, "data", None) if output_audio is not None else None
    mime_type = getattr(output_audio, "mime_type", None) if output_audio is not None else None

    if isinstance(data, (bytes, bytearray)):
        raw = bytes(data)
    elif isinstance(data, str) and data.strip():
        try:
            raw = base64.b64decode(data, validate=True)
        except (ValueError, binascii.Error):
            raise BackendResponseError(
                "Lyria 4 interaction returned invalid base64 audio data"
            ) from None
    else:
        raise BackendResponseError("Lyria 4 interaction returned no output_audio data")

    if not raw:
        raise BackendResponseError("Lyria 4 interaction returned empty audio payload")
    if len(raw) > MAX_WAV_BYTES:
        raise BackendResponseError(
            f"Lyria 4 audio payload exceeds MAX_WAV_BYTES ({len(raw)} > {MAX_WAV_BYTES})"
        )
    return raw, str(mime_type) if isinstance(mime_type, str) else None


class GoogleGenAILyriaBackend:
    """Production Lyria backend powered by google.genai.Client."""

    def __init__(
        self,
        *,
        client_factory: Callable[[str], Any] | None = None,
        ffmpeg_runner: FFmpegRunner | None = None,
    ) -> None:
        self._client_factory = client_factory
        self._ffmpeg_runner = ffmpeg_runner

    def _build_client(self, api_key: str, *, api_version: str | None = None) -> Any:
        if self._client_factory is not None:
            return self._client_factory(api_key)
        if api_version is not None:
            return genai.Client(api_key=api_key, http_options={"api_version": api_version})
        return genai.Client(api_key=api_key)

    async def _generate_lyria4_interaction(
        self,
        *,
        api_key: str,
        model: str,
        prompt: str,
        timeout_seconds: float,
    ) -> tuple[bytes, str | None]:
        """Run a Lyria 4 Interactions API call on v1beta with timeout and cleanup."""
        client = self._build_client(api_key, api_version="v1beta")

        async def _call() -> tuple[bytes, str | None]:
            interaction = await client.aio.interactions.create(
                model=model,
                input=prompt,
                store=False,
                timeout=timeout_seconds,
            )
            return _extract_interaction_audio_bytes(interaction)

        try:
            return await asyncio.wait_for(_call(), timeout=timeout_seconds)
        except TimeoutError:
            raise BackendTimeoutError(
                redact_secrets(
                    f"Lyria 4 request timed out after {timeout_seconds}s",
                    [api_key],
                )
            ) from None
        except AudioPipelineError:
            raise
        except Exception as exc:
            raise translate_sdk_error(exc, api_key) from None
        finally:
            await _maybe_close_client(client)

    async def generate_music_bytes(
        self,
        *,
        model: str,
        prompt: str,
        audio_format: str,
        duration_seconds: float,
        image_paths: list[Path],
        timeout_seconds: float,
    ) -> bytes:
        """Generate a complete WAV or MP3 track via Lyria 3.x (v1alpha) or Lyria 4 (v1beta)."""
        _ = audio_format
        api_key = read_api_key()

        if model == MusicModel.LYRIA_4.value:
            lyria4_prompt = f"{prompt} (target duration: {duration_seconds:.1f} seconds)"
            raw_audio, _mime = await self._generate_lyria4_interaction(
                api_key=api_key,
                model=model,
                prompt=lyria4_prompt,
                timeout_seconds=timeout_seconds,
            )
            return raw_audio

        contents: list[Any] = [prompt]
        for img_path in image_paths:
            try:
                raw_bytes = read_bounded_file_bytes(img_path, MAX_IMAGE_BYTES, field="image_paths")
            except (ValidationError, OSError) as exc:
                raise BackendResponseError(
                    redact_secrets(f"Failed to read mood image: {exc}", [api_key])
                ) from None
            contents.append(
                types.Part.from_bytes(data=raw_bytes, mime_type=image_mime_type(img_path))
            )

        # Lyria 3.5 and 3-clip-preview generate_content endpoints are served on v1alpha.
        client = self._build_client(api_key, api_version="v1alpha")
        # Gemini/Lyria GenerateContentRequest rejects audio/* in response_mime_type.
        config = types.GenerateContentConfig(response_modalities=["AUDIO"])

        async def _call() -> bytes:
            response = await client.aio.models.generate_content(
                model=model,
                contents=contents,
                config=config,
            )
            return _extract_audio_bytes(response)

        try:
            return await asyncio.wait_for(_call(), timeout=timeout_seconds)
        except TimeoutError:
            raise BackendTimeoutError(
                redact_secrets(
                    f"Lyria generate_music timed out after {timeout_seconds}s",
                    [api_key],
                )
            ) from None
        except AudioPipelineError:
            raise
        except Exception as exc:
            raise translate_sdk_error(exc, api_key) from None
        finally:
            await _maybe_close_client(client)

    async def stream_realtime_pcm(
        self,
        *,
        model: str,
        prompt: str,
        bpm: int,
        duration_seconds: float,
        mute_drums: bool,
        mute_bass: bool,
        timeout_seconds: float,
    ) -> bytes:
        """Generate 48 kHz 16-bit stereo stem PCM via Lyria 4 Interactions API (v1beta)."""
        api_key = read_api_key()
        effective_model = (
            MusicModel.LYRIA_4.value
            if model in (MusicModel.LYRIA_4.value, MusicModel.LYRIA_REALTIME.value)
            else model
        )
        directives = [
            prompt,
            f"{bpm} BPM",
            f"duration {duration_seconds:.1f} seconds",
            "isolated 48 kHz studio stem",
        ]
        if mute_drums:
            directives.append("no drums or percussion")
        if mute_bass:
            directives.append("no bassline or sub-bass")
        stem_prompt = ", ".join(directives)

        raw_audio, mime_type = await self._generate_lyria4_interaction(
            api_key=api_key,
            model=effective_model,
            prompt=stem_prompt,
            timeout_seconds=timeout_seconds,
        )
        pcm = decode_audio_to_pcm_bytes(
            raw_audio,
            mime_type=mime_type,
            sample_rate=_REALTIME_SAMPLE_RATE,
            channels=_REALTIME_CHANNELS,
            runner=self._ffmpeg_runner,
            timeout_seconds=timeout_seconds,
        )
        target_bytes = min(
            round(duration_seconds * _REALTIME_SAMPLE_RATE) * _BYTES_PER_FRAME,
            MAX_PCM_BYTES,
        )
        return pcm[:target_bytes]
