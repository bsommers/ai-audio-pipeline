"""FFmpeg loop-point crossfading and WAV duration normalization."""

from __future__ import annotations

import io
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import TYPE_CHECKING

from ai_audio_pipeline.errors import (
    BackendResponseError,
    BackendTimeoutError,
    BackendUnavailableError,
    CrossfadeError,
    ValidationError,
)
from ai_audio_pipeline.models import WavMetadata
from ai_audio_pipeline.paths import atomic_write_bytes
from ai_audio_pipeline.wav_utils import MAX_PCM_BYTES, MAX_SAMPLE_RATE, MAX_WAV_BYTES

if TYPE_CHECKING:
    from ai_audio_pipeline.backends.base import FFmpegRunner

_PCM_CODECS: dict[int, str] = {
    1: "pcm_u8",
    2: "pcm_s16le",
    3: "pcm_s24le",
    4: "pcm_s32le",
}


def is_mp3_bytes(data: bytes) -> bool:
    """Return True if data begins with an ID3 tag or valid MPEG audio frame sync header."""
    if data.startswith(b"ID3"):
        return True
    if len(data) < 4:
        return False
    b0, b1, b2 = data[0], data[1], data[2]
    return (
        b0 == 0xFF
        and (b1 & 0xE0) == 0xE0
        and (b1 & 0x18) != 0x08  # MPEG version != reserved
        and (b1 & 0x06) != 0x00  # layer != reserved
        and (b2 & 0xF0) != 0xF0  # bitrate index != bad
        and (b2 & 0x0C) != 0x0C  # sample rate index != reserved
    )


def _remap_decode_ffmpeg_error(exc: CrossfadeError) -> Exception:
    """Map FFmpeg runner errors during decode into backend error types."""
    msg = exc.message.lower()
    if "not found" in msg:
        return BackendUnavailableError(exc.message)
    if "timed out" in msg:
        return BackendTimeoutError(exc.message)
    return BackendResponseError(exc.message)


def decode_mp3_to_wav_bytes(
    mp3_bytes: bytes,
    *,
    sample_rate: int = 44100,
    channels: int = 2,
    runner: FFmpegRunner | None = None,
    timeout_seconds: float = 30.0,
) -> bytes:
    """Decode MP3 bytes into uncompressed 16-bit PCM WAV bytes via FFmpeg."""
    if not mp3_bytes:
        raise BackendResponseError("Cannot decode empty MP3 payload to WAV")
    if len(mp3_bytes) > MAX_WAV_BYTES:
        raise BackendResponseError(
            f"MP3 payload exceeds MAX_WAV_BYTES ({len(mp3_bytes)} > {MAX_WAV_BYTES})"
        )

    active_runner = runner if runner is not None else SubprocessFFmpegRunner()
    ffmpeg_bin = str(getattr(active_runner, "binary", "ffmpeg"))

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        tmp_in = tmp_path / "input.mp3"
        tmp_out = tmp_path / "output.wav"
        tmp_in.write_bytes(mp3_bytes)
        argv = [
            ffmpeg_bin,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-protocol_whitelist",
            "file",
            "-f",
            "mp3",
            "-i",
            str(tmp_in.resolve()),
            "-ar",
            str(sample_rate),
            "-ac",
            str(channels),
            "-c:a",
            "pcm_s16le",
            str(tmp_out),
        ]
        try:
            rc, _stdout, stderr = active_runner.run(argv, timeout_seconds)
        except CrossfadeError as exc:
            raise _remap_decode_ffmpeg_error(exc) from None
        if rc != 0:
            detail = stderr.strip() or f"exit code {rc}"
            raise BackendResponseError(f"ffmpeg MP3-to-WAV decode failed ({rc}): {detail}")
        if not tmp_out.exists() or tmp_out.stat().st_size == 0:
            raise BackendResponseError("ffmpeg produced missing or empty decoded WAV")
        if tmp_out.stat().st_size > MAX_WAV_BYTES:
            raise BackendResponseError(
                f"Decoded WAV exceeds MAX_WAV_BYTES ({tmp_out.stat().st_size} > {MAX_WAV_BYTES})"
            )
        return tmp_out.read_bytes()


def validate_crossfade_ms(crossfade_ms: int, duration_seconds: float) -> None:
    """Validate crossfade_ms bounds against 0, [10..5000], and <= 25% of duration."""
    if crossfade_ms < 0 or crossfade_ms > 5000:
        raise ValidationError(
            f"crossfade_ms must be between 0 and 5000, got {crossfade_ms}",
            field="crossfade_ms",
        )
    if crossfade_ms == 0:
        return
    if crossfade_ms < 10:
        raise ValidationError(
            f"crossfade_ms must be 0 or >= 10, got {crossfade_ms}",
            field="crossfade_ms",
        )
    max_ms = int((duration_seconds * 1000) / 4)
    if crossfade_ms > max_ms:
        raise ValidationError(
            f"crossfade_ms {crossfade_ms} exceeds 25% of duration ({max_ms}ms)",
            field="crossfade_ms",
        )


def find_ffmpeg() -> str | None:
    """Prefer PATH, then check Homebrew for macOS apps launched outside a shell."""
    binary = shutil.which("ffmpeg")
    if binary is None and sys.platform == "darwin":
        binary = shutil.which("ffmpeg", path="/opt/homebrew/bin:/usr/local/bin")
    return binary


class SubprocessFFmpegRunner:
    """FFmpegRunner backed by subprocess.run with shell=False."""

    def __init__(self, binary: str | None = None) -> None:
        self.binary = binary if binary is not None else (find_ffmpeg() or "ffmpeg")

    def run(self, argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
        """Execute FFmpeg argv without shell expansion."""
        cmd = (
            [self.binary, *argv[1:]]
            if argv and argv[0] == "ffmpeg" and self.binary != "ffmpeg"
            else list(argv)
        )
        try:
            proc = subprocess.run(  # noqa: S603
                cmd,
                shell=False,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except FileNotFoundError as exc:
            hint = "Install FFmpeg and add it to PATH."
            if sys.platform == "darwin":
                hint = "Install FFmpeg with 'brew install ffmpeg' or add it to PATH."
            raise CrossfadeError(f"ffmpeg binary not found ({cmd[0]}). {hint}") from exc
        except PermissionError as exc:
            raise CrossfadeError(f"Cannot execute ffmpeg binary ({cmd[0]})") from exc
        except subprocess.TimeoutExpired as exc:
            raise CrossfadeError("ffmpeg timed out") from exc
        return proc.returncode, proc.stdout, proc.stderr


def _read_wav(wav_path: Path) -> tuple[WavMetadata, bytes]:
    """Read WAV header metadata and bounded raw PCM frames via stdlib wave."""
    try:
        file_size = wav_path.stat().st_size
    except FileNotFoundError as exc:
        raise CrossfadeError(f"WAV file not found: {wav_path}") from exc
    except OSError as exc:
        raise CrossfadeError(f"Cannot stat WAV file '{wav_path}': {exc}") from exc

    if file_size > MAX_WAV_BYTES:
        raise CrossfadeError(
            f"WAV file exceeds MAX_WAV_BYTES ({file_size} > {MAX_WAV_BYTES}): '{wav_path}'"
        )

    try:
        with wave.open(str(wav_path), "rb") as wf:
            channels = wf.getnchannels()
            sample_width = wf.getsampwidth()
            sample_rate = wf.getframerate()
            frame_count = wf.getnframes()
            if (
                sample_rate <= 0
                or sample_rate > MAX_SAMPLE_RATE
                or channels not in (1, 2)
                or sample_width not in _PCM_CODECS
                or frame_count <= 0
            ):
                raise CrossfadeError(f"Unsupported or empty WAV parameters in '{wav_path}'")
            expected_bytes = frame_count * channels * sample_width
            if expected_bytes > MAX_PCM_BYTES:
                raise CrossfadeError(
                    f"WAV PCM payload exceeds MAX_PCM_BYTES in '{wav_path}'"
                )
            frames = wf.readframes(frame_count)
    except CrossfadeError:
        raise
    except FileNotFoundError as exc:
        raise CrossfadeError(f"WAV file not found: {wav_path}") from exc
    except (OSError, wave.Error, EOFError) as exc:
        raise CrossfadeError(f"Invalid WAV file '{wav_path}': {exc}") from exc

    if len(frames) != expected_bytes:
        raise CrossfadeError(
            f"Truncated WAV PCM payload in '{wav_path}': got {len(frames)} of {expected_bytes}"
        )

    meta = WavMetadata(
        path=wav_path,
        sample_rate=sample_rate,
        channels=channels,
        sample_width=sample_width,
        frame_count=frame_count,
        duration_seconds=frame_count / sample_rate,
    )
    return meta, frames


def _normalize_frames(
    raw_frames: bytes,
    target_frames: int,
    channels: int,
    sample_width: int,
) -> bytes:
    """Trim or zero-pad PCM frame bytes to match target_frames exactly."""
    frame_size = channels * sample_width
    target_bytes = target_frames * frame_size
    if target_bytes > MAX_PCM_BYTES:
        raise CrossfadeError(
            f"Target normalized PCM exceeds MAX_PCM_BYTES ({target_bytes} > {MAX_PCM_BYTES})"
        )
    if len(raw_frames) > target_bytes:
        return raw_frames[:target_bytes]
    if len(raw_frames) < target_bytes:
        silence_byte = b"\x80" if sample_width == 1 else b"\x00"
        return raw_frames + (silence_byte * (target_bytes - len(raw_frames)))
    return raw_frames


def _encode_wav_bytes(
    frames: bytes,
    sample_rate: int,
    channels: int,
    sample_width: int,
) -> bytes:
    """Encode PCM frames into a WAV byte payload."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sample_width)
        wf.setframerate(sample_rate)
        wf.writeframes(frames)
    return buf.getvalue()


def _build_filter_complex(
    input_dur: float,
    target_dur: float,
    fade_s: float,
) -> str:
    """Build numeric-only FFmpeg filter_complex graph for seamless loop crossfading."""
    if input_dur >= target_dur + fade_s:
        head_end = fade_s
        body_start = fade_s
        body_end = target_dur
        tail_start = target_dur
        tail_end = target_dur + fade_s
    else:
        head_end = fade_s
        body_start = fade_s
        body_end = input_dur - fade_s
        tail_start = input_dur - fade_s
        tail_end = input_dur

    return (
        f"[0:a]asplit=3[h][b][t];"
        f"[h]atrim=start=0:end={head_end:.6f},asetpts=PTS-STARTPTS[head];"
        f"[b]atrim=start={body_start:.6f}:end={body_end:.6f},asetpts=PTS-STARTPTS[body];"
        f"[t]atrim=start={tail_start:.6f}:end={tail_end:.6f},asetpts=PTS-STARTPTS[tail];"
        f"[tail][head]acrossfade=d={fade_s:.6f}:c1=qsin:c2=qsin[xf];"
        f"[xf][body]concat=n=2:v=0:a=1[out]"
    )


def crossfade_wav_loop(
    input_path: Path,
    output_path: Path,
    crossfade_ms: int,
    *,
    target_duration_seconds: float | None = None,
    runner: FFmpegRunner | None = None,
    timeout_seconds: float = 30.0,
) -> WavMetadata:
    """Crossfade loop boundary of input_path via FFmpeg and atomically write output_path."""
    input_meta, input_frames = _read_wav(input_path)
    input_dur = input_meta.duration_seconds
    target_dur = (
        target_duration_seconds
        if target_duration_seconds is not None
        else max(0.5, input_dur - crossfade_ms / 1000.0)
    )
    if target_dur <= 0:
        raise ValidationError(
            "target_duration_seconds must be positive",
            field="target_duration_seconds",
        )

    validate_crossfade_ms(crossfade_ms, target_dur)
    target_frames = round(target_dur * input_meta.sample_rate)
    if target_frames <= 0:
        raise ValidationError(
            "target_duration_seconds yields zero frames",
            field="target_duration_seconds",
        )

    if crossfade_ms == 0:
        normalized = _normalize_frames(
            input_frames,
            target_frames,
            input_meta.channels,
            input_meta.sample_width,
        )
        wav_bytes = _encode_wav_bytes(
            normalized,
            input_meta.sample_rate,
            input_meta.channels,
            input_meta.sample_width,
        )
        atomic_write_bytes(output_path, wav_bytes)
        return WavMetadata(
            path=output_path,
            sample_rate=input_meta.sample_rate,
            channels=input_meta.channels,
            sample_width=input_meta.sample_width,
            frame_count=target_frames,
            duration_seconds=target_frames / input_meta.sample_rate,
        )

    fade_s = crossfade_ms / 1000.0
    if input_dur <= fade_s * 2:
        raise CrossfadeError(
            f"Input duration ({input_dur:.3f}s) must exceed 2x crossfade ({fade_s * 2:.3f}s)"
        )

    active_runner = runner if runner is not None else SubprocessFFmpegRunner()
    ffmpeg_bin = str(getattr(active_runner, "binary", "ffmpeg"))
    codec = _PCM_CODECS[input_meta.sample_width]
    filter_complex = _build_filter_complex(input_dur, target_dur, fade_s)

    with tempfile.TemporaryDirectory() as tmp_dir:
        temp_out = Path(tmp_dir) / "crossfaded.wav"
        argv = [
            ffmpeg_bin,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-protocol_whitelist",
            "file",
            "-f",
            "wav",
            "-i",
            str(input_path.resolve()),
            "-filter_complex",
            filter_complex,
            "-map",
            "[out]",
            "-ar",
            str(input_meta.sample_rate),
            "-ac",
            str(input_meta.channels),
            "-c:a",
            codec,
            str(temp_out),
        ]
        rc, _stdout, stderr = active_runner.run(argv, timeout_seconds)
        if rc != 0:
            detail = stderr.strip() or f"exit code {rc}"
            raise CrossfadeError(f"ffmpeg crossfade failed ({rc}): {detail}")
        if not temp_out.exists() or temp_out.stat().st_size == 0:
            raise CrossfadeError("ffmpeg produced missing or empty output WAV")

        out_meta, out_frames = _read_wav(temp_out)

    if (
        out_meta.sample_rate != input_meta.sample_rate
        or out_meta.channels != input_meta.channels
        or out_meta.sample_width != input_meta.sample_width
    ):
        raise CrossfadeError("ffmpeg output WAV format mismatch")

    normalized = _normalize_frames(
        out_frames,
        target_frames,
        input_meta.channels,
        input_meta.sample_width,
    )
    wav_bytes = _encode_wav_bytes(
        normalized,
        input_meta.sample_rate,
        input_meta.channels,
        input_meta.sample_width,
    )
    atomic_write_bytes(output_path, wav_bytes)
    return WavMetadata(
        path=output_path,
        sample_rate=input_meta.sample_rate,
        channels=input_meta.channels,
        sample_width=input_meta.sample_width,
        frame_count=target_frames,
        duration_seconds=target_frames / input_meta.sample_rate,
    )


def decode_audio_to_pcm_bytes(
    audio_bytes: bytes,
    *,
    mime_type: str | None = None,
    sample_rate: int = 48000,
    channels: int = 2,
    runner: FFmpegRunner | None = None,
    timeout_seconds: float = 30.0,
) -> bytes:
    """Decode/resample WAV or MP3 audio bytes into raw 16-bit signed LE PCM bytes."""
    if not audio_bytes:
        raise BackendResponseError("Cannot decode empty audio payload to PCM")
    if len(audio_bytes) > MAX_WAV_BYTES:
        raise BackendResponseError(
            f"Audio payload exceeds MAX_WAV_BYTES ({len(audio_bytes)} > {MAX_WAV_BYTES})"
        )
    if sample_rate <= 0 or sample_rate > MAX_SAMPLE_RATE or channels not in (1, 2):
        raise ValidationError(
            f"Invalid target PCM format: {sample_rate}Hz/{channels}ch",
            field="sample_rate",
        )

    norm_mime = (mime_type or "").split(";", 1)[0].strip().lower()
    is_riff = len(audio_bytes) >= 12 and audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE"
    if is_riff:
        try:
            with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
                in_sr = wf.getframerate()
                in_ch = wf.getnchannels()
                in_sw = wf.getsampwidth()
                in_frames = wf.getnframes()
                expected_bytes = in_frames * in_ch * in_sw
                if (
                    in_sr == sample_rate
                    and in_ch == channels
                    and in_sw == 2
                    and in_frames > 0
                    and expected_bytes <= MAX_PCM_BYTES
                ):
                    pcm = wf.readframes(in_frames)
                    if len(pcm) == expected_bytes:
                        return pcm
        except (wave.Error, EOFError, OSError):
            pass

    if is_mp3_bytes(audio_bytes) or norm_mime in ("audio/mp3", "audio/mpeg"):
        input_format = "mp3"
        input_suffix = ".mp3"
    elif is_riff or norm_mime == "audio/wav":
        input_format = "wav"
        input_suffix = ".wav"
    else:
        raise BackendResponseError(
            f"Unsupported audio payload format for PCM decode (mime_type={norm_mime!r})"
        )

    active_runner = runner if runner is not None else SubprocessFFmpegRunner()
    ffmpeg_bin = str(getattr(active_runner, "binary", "ffmpeg"))

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        tmp_in = tmp_path / f"input{input_suffix}"
        tmp_out = tmp_path / "output.wav"
        tmp_in.write_bytes(audio_bytes)
        argv = [
            ffmpeg_bin,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-protocol_whitelist",
            "file",
            "-f",
            input_format,
            "-i",
            str(tmp_in.resolve()),
            "-ar",
            str(sample_rate),
            "-ac",
            str(channels),
            "-c:a",
            "pcm_s16le",
            str(tmp_out),
        ]
        try:
            rc, _stdout, stderr = active_runner.run(argv, timeout_seconds)
        except CrossfadeError as exc:
            raise _remap_decode_ffmpeg_error(exc) from None
        if rc != 0:
            detail = stderr.strip() or f"exit code {rc}"
            raise BackendResponseError(f"ffmpeg audio-to-PCM decode failed ({rc}): {detail}")
        if not tmp_out.exists() or tmp_out.stat().st_size == 0:
            raise BackendResponseError("ffmpeg produced missing or empty decoded WAV")
        out_meta, pcm = _read_wav(tmp_out)

    if (
        out_meta.sample_rate != sample_rate
        or out_meta.channels != channels
        or out_meta.sample_width != 2
    ):
        raise BackendResponseError("ffmpeg decoded PCM format mismatch")
    if len(pcm) > MAX_PCM_BYTES:
        raise BackendResponseError(
            f"Decoded PCM exceeds MAX_PCM_BYTES ({len(pcm)} > {MAX_PCM_BYTES})"
        )
    return pcm
