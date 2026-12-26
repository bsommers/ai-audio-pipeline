"""Mood extraction backends converting concept art into musical style descriptors."""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types

from ai_audio_pipeline.backends.google_genai import (
    _maybe_close_client,
    image_mime_type,
    read_api_key,
    translate_sdk_error,
)
from ai_audio_pipeline.errors import (
    AudioPipelineError,
    BackendResponseError,
    BackendTimeoutError,
    ValidationError,
    redact_secrets,
)
from ai_audio_pipeline.paths import MAX_IMAGE_BYTES, read_bounded_file_bytes

_MAX_MOOD_CHARS = 256

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_MOOD_PALETTES = (
    "atmospheric synth pads",
    "driving percussion pulse",
    "warm acoustic strings",
    "brooding low brass",
    "ethereal ambient textures",
    "crisp rhythmic arpeggios",
)


class FakeMoodExtractor:
    """Deterministic offline mood extractor derived strictly from sorted basenames."""

    def __init__(self) -> None:
        self.call_count: int = 0
        self.calls: list[list[str]] = []

    async def extract_mood(self, image_paths: list[Path], timeout_seconds: float) -> str:
        """Return a deterministic concise style descriptor without leaking directory paths."""
        _ = timeout_seconds
        basenames = sorted(p.name for p in image_paths)
        self.call_count += 1
        self.calls.append(basenames)

        if not basenames:
            return "atmospheric ambient instrumental, balanced dynamic texture"

        tokens: list[str] = []
        for name in basenames:
            stem = Path(name).stem.lower()
            tokens.extend(_TOKEN_RE.findall(stem))

        unique_tokens = list(dict.fromkeys(tokens))[:4]
        digest = hashlib.sha256("|".join(basenames).encode("utf-8")).digest()
        palette = _MOOD_PALETTES[digest[0] % len(_MOOD_PALETTES)]
        if unique_tokens:
            return f"{' '.join(unique_tokens)}, {palette}"
        return palette


class GoogleGenAIMoodExtractor:
    """Multimodal Gemini mood extractor guarded by env API key and timeout."""

    def __init__(
        self,
        *,
        model: str = "gemini-2.5-flash",
        client_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self._model = model
        self._client_factory = client_factory

    def _build_client(self, api_key: str) -> Any:
        if self._client_factory is not None:
            return self._client_factory(api_key)
        return genai.Client(api_key=api_key)

    async def extract_mood(self, image_paths: list[Path], timeout_seconds: float) -> str:
        """Analyze concept art / screenshots and return a concise musical mood descriptor."""
        if not image_paths:
            return "atmospheric ambient instrumental, balanced dynamic texture"
        api_key = read_api_key()

        contents: list[Any] = [
            "Describe the musical mood, instrumentation, tempo feel, and atmosphere "
            "implied by these game images in one concise comma-separated phrase under 25 words."
        ]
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

        client = self._build_client(api_key)

        async def _call() -> str:
            response = await client.aio.models.generate_content(
                model=self._model,
                contents=contents,
            )
            raw_text = getattr(response, "text", None) or ""
            cleaned = " ".join("".join(ch if ord(ch) >= 0x20 else " " for ch in raw_text).split())
            text = cleaned[:_MAX_MOOD_CHARS].strip()
            if not text:
                raise BackendResponseError("Mood extractor returned empty text")
            return text

        try:
            return await asyncio.wait_for(_call(), timeout=timeout_seconds)
        except TimeoutError:
            raise BackendTimeoutError(
                redact_secrets(
                    f"Mood extraction timed out after {timeout_seconds}s",
                    [api_key],
                )
            ) from None
        except AudioPipelineError:
            raise
        except Exception as exc:
            raise translate_sdk_error(exc, api_key) from None
        finally:
            await _maybe_close_client(client)
