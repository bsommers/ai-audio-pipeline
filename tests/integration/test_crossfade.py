"""Integration and unit tests for FFmpeg loop crossfading (TC-07)."""

from __future__ import annotations

import math
import struct
import sys
import wave
from pathlib import Path

import pytest

from ai_audio_pipeline.audio_fx import (
    SubprocessFFmpegRunner,
    crossfade_wav_loop,
    validate_crossfade_ms,
)
from ai_audio_pipeline.errors import CrossfadeError, ValidationError


def _write_sine_wav(
    path: Path,
    duration_seconds: float,
    *,
    sample_rate: int = 48000,
    channels: int = 2,
    sample_width: int = 2,
) -> None:
    """Create a deterministic PCM WAV test fixture."""
    frame_count = round(duration_seconds * sample_rate)
    buf = bytearray()
    for i in range(frame_count):
        t = i / sample_rate
        left = int(12000 * math.sin(2.0 * math.pi * 440.0 * t))
        if channels == 2:
            right = int(12000 * math.sin(2.0 * math.pi * 554.37 * t))
            buf.extend(struct.pack("<hh", left, right))
        else:
            buf.extend(struct.pack("<h", left))

    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sample_width)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(buf))


def test_validate_crossfade_ms_boundaries() -> None:
    validate_crossfade_ms(0, 0.5)
    validate_crossfade_ms(10, 1.0)
    validate_crossfade_ms(250, 1.0)
    validate_crossfade_ms(1000, 4.0)
    validate_crossfade_ms(5000, 20.0)

    for invalid in (-1, 1, 9, 251, 5001):
        dur = 60.0 if invalid == 5001 else 1.0
        with pytest.raises(ValidationError) as exc_info:
            validate_crossfade_ms(invalid, dur)
        assert exc_info.value.field == "crossfade_ms"

    with pytest.raises(ValidationError) as exc_info:
        validate_crossfade_ms(1001, 4.0)
    assert exc_info.value.field == "crossfade_ms"
    assert "25%" in exc_info.value.message


@pytest.mark.usefixtures("require_ffmpeg")
def test_real_ffmpeg_crossfade_48khz_stereo_default_target(tmp_path: Path) -> None:
    in_wav = tmp_path / "Game Audio" / "intro café.wav"
    out_wav = tmp_path / "loop_4_0s.wav"
    _write_sine_wav(in_wav, 4.25, sample_rate=48000, channels=2, sample_width=2)

    runner = SubprocessFFmpegRunner()
    meta = crossfade_wav_loop(in_wav, out_wav, 250, runner=runner)

    assert meta.path == out_wav
    assert meta.sample_rate == 48000
    assert meta.channels == 2
    assert meta.sample_width == 2
    assert meta.frame_count == 192000
    assert meta.duration_seconds == pytest.approx(4.0)

    with wave.open(str(out_wav), "rb") as wf:
        assert wf.getframerate() == 48000
        assert wf.getnchannels() == 2
        assert wf.getsampwidth() == 2
        assert wf.getnframes() == 192000
        frames = wf.readframes(wf.getnframes())
        assert any(frames)


@pytest.mark.usefixtures("require_ffmpeg")
@pytest.mark.parametrize(
    ("input_dur", "crossfade_ms"),
    [
        (4.01, 10),
        (5.0, 1000),
        (4.0, 1000),
    ],
)
def test_real_ffmpeg_crossfade_edges_on_4s_target(
    tmp_path: Path,
    input_dur: float,
    crossfade_ms: int,
) -> None:
    in_wav = tmp_path / f"in_{crossfade_ms}.wav"
    out_wav = tmp_path / f"out_{crossfade_ms}.wav"
    _write_sine_wav(in_wav, input_dur, sample_rate=48000, channels=2, sample_width=2)

    runner = SubprocessFFmpegRunner()
    meta = crossfade_wav_loop(
        in_wav,
        out_wav,
        crossfade_ms,
        target_duration_seconds=4.0,
        runner=runner,
    )

    assert meta.frame_count == 192000
    assert meta.duration_seconds == pytest.approx(4.0)
    with wave.open(str(out_wav), "rb") as wf:
        assert wf.getnframes() == 192000


def test_crossfade_zero_ms_normalizes_without_ffmpeg(tmp_path: Path) -> None:
    class _FailIfCalledRunner:
        def run(self, argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
            raise AssertionError(f"ffmpeg should not be called for crossfade_ms=0: {argv}")

    in_wav = tmp_path / "in.wav"
    out_wav = tmp_path / "out.wav"
    _write_sine_wav(in_wav, 4.25, sample_rate=48000, channels=2, sample_width=2)

    meta = crossfade_wav_loop(
        in_wav,
        out_wav,
        0,
        target_duration_seconds=4.0,
        runner=_FailIfCalledRunner(),
    )
    assert meta.frame_count == 192000
    with wave.open(str(out_wav), "rb") as wf:
        assert wf.getnframes() == 192000


def test_fake_runner_failures_do_not_create_or_modify_output(tmp_path: Path) -> None:
    in_wav = tmp_path / "in.wav"
    _write_sine_wav(in_wav, 4.25)

    captured_argvs: list[list[str]] = []

    class _FailingRunner:
        def run(self, argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
            captured_argvs.append(argv)
            return 1, "", "boom"

    missing_out = tmp_path / "never_created.wav"
    with pytest.raises(CrossfadeError, match="boom"):
        crossfade_wav_loop(in_wav, missing_out, 250, runner=_FailingRunner())
    assert not missing_out.exists()

    assert len(captured_argvs) == 1
    argv = captured_argvs[0]
    assert argv[0] not in ("sh", "bash", "/bin/sh")
    assert "-c" not in argv
    forbidden_chars = ("|", "&", "$", "`", ">", "<", "\n", "\x00")
    for token in argv:
        assert not any(ch in token for ch in forbidden_chars), f"Unsafe char in {token!r}"

    existing_out = tmp_path / "existing.wav"
    existing_out.write_bytes(b"SENTINEL")

    class _TimeoutRunner:
        def run(self, argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
            raise CrossfadeError("ffmpeg timed out")

    with pytest.raises(CrossfadeError, match="timed out"):
        crossfade_wav_loop(in_wav, existing_out, 250, runner=_TimeoutRunner())
    assert existing_out.read_bytes() == b"SENTINEL"

    class _CorruptOutputRunner:
        def run(self, argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
            Path(argv[-1]).write_bytes(b"NOT_A_WAV")
            return 0, "", ""

    with pytest.raises(CrossfadeError):
        crossfade_wav_loop(in_wav, existing_out, 250, runner=_CorruptOutputRunner())
    assert existing_out.read_bytes() == b"SENTINEL"


def test_subprocess_runner_not_found_and_timeout() -> None:
    missing_runner = SubprocessFFmpegRunner(binary="/nonexistent/ffmpeg-not-here")
    with pytest.raises(CrossfadeError, match="not found"):
        missing_runner.run(["ffmpeg", "-version"], 2.0)

    slow_runner = SubprocessFFmpegRunner(binary=sys.executable)
    with pytest.raises(CrossfadeError, match="timed out"):
        slow_runner.run([sys.executable, "-c", "import time; time.sleep(2.0)"], 0.05)


def test_crossfade_invalid_and_short_inputs(tmp_path: Path) -> None:
    out_wav = tmp_path / "out.wav"

    with pytest.raises(CrossfadeError):
        crossfade_wav_loop(tmp_path / "missing.wav", out_wav, 250)

    corrupt = tmp_path / "corrupt.wav"
    corrupt.write_bytes(b"not-a-wav")
    with pytest.raises(CrossfadeError):
        crossfade_wav_loop(corrupt, out_wav, 250)

    short_wav = tmp_path / "short.wav"
    _write_sine_wav(short_wav, 1.0)
    with pytest.raises(CrossfadeError):
        crossfade_wav_loop(short_wav, out_wav, 500, target_duration_seconds=2.0)
    assert not out_wav.exists()
