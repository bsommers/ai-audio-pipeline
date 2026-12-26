"""Shared prerequisites for tests that execute the real audio processor."""

import pytest

from ai_audio_pipeline.audio_fx import find_ffmpeg


@pytest.fixture
def require_ffmpeg() -> None:
    if find_ffmpeg() is None:
        pytest.skip("Install FFmpeg to run real crossfade and MP3 tests")
