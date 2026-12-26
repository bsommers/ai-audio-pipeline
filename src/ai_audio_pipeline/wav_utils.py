"""WAV header inspection, PCM wrapping, frame normalization, and stem sync verification."""

from __future__ import annotations

import io
import wave
from pathlib import Path

from ai_audio_pipeline.errors import BackendResponseError, StemSyncError
from ai_audio_pipeline.models import StemSyncReport, WavMetadata

MAX_PCM_BYTES = 200 * 1024 * 1024
MAX_WAV_BYTES = MAX_PCM_BYTES + 1024 * 1024
MAX_SAMPLE_RATE = 384000


def _validate_pcm_params(sample_rate: int, channels: int, sample_width: int) -> None:
    """Validate PCM audio parameters (16-bit mono/stereo with bounded positive sample rate)."""
    if sample_rate <= 0 or sample_rate > MAX_SAMPLE_RATE:
        raise BackendResponseError(
            f"Invalid sample_rate {sample_rate}: must be between 1 and {MAX_SAMPLE_RATE}",
            details={"sample_rate": sample_rate},
        )
    if channels not in (1, 2):
        raise BackendResponseError(
            f"Unsupported channel count {channels}: must be 1 or 2",
            details={"channels": channels},
        )
    if sample_width != 2:
        raise BackendResponseError(
            f"Unsupported sample_width {sample_width}: must be 2 (16-bit)",
            details={"sample_width": sample_width},
        )


def pcm_to_wav_bytes(
    pcm: bytes,
    sample_rate: int = 48000,
    channels: int = 2,
    sample_width: int = 2,
) -> bytes:
    """Wrap raw 16-bit PCM bytes into a standard RIFF WAV container."""
    _validate_pcm_params(sample_rate, channels, sample_width)

    if len(pcm) > MAX_PCM_BYTES:
        raise BackendResponseError(
            f"PCM payload exceeds MAX_PCM_BYTES ({len(pcm)} > {MAX_PCM_BYTES})",
            details={"byte_length": len(pcm), "max_pcm_bytes": MAX_PCM_BYTES},
        )

    frame_size = channels * sample_width
    if len(pcm) % frame_size != 0:
        raise BackendResponseError(
            f"Misaligned PCM payload: {len(pcm)} bytes is not a multiple of {frame_size}",
            details={"byte_length": len(pcm), "frame_size": frame_size},
        )

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sample_width)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def inspect_wav_bytes(data: bytes, path: Path) -> WavMetadata:
    """Parse and validate in-memory RIFF WAV bytes using stdlib wave."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise BackendResponseError(
            f"Invalid or non-RIFF WAV header for {path}",
            details={"path": str(path)},
        )

    try:
        with wave.open(io.BytesIO(data), "rb") as wf:
            sample_rate = wf.getframerate()
            channels = wf.getnchannels()
            sample_width = wf.getsampwidth()
            frame_count = wf.getnframes()

            _validate_pcm_params(sample_rate, channels, sample_width)
            if frame_count <= 0:
                raise BackendResponseError(
                    f"WAV file has zero audio frames: {path}",
                    details={"path": str(path), "frame_count": frame_count},
                )

            expected_pcm_bytes = frame_count * channels * sample_width
            if expected_pcm_bytes > len(data):
                raise BackendResponseError(
                    f"Truncated WAV payload for {path}: expected {expected_pcm_bytes} PCM bytes",
                    details={"path": str(path), "expected_pcm_bytes": expected_pcm_bytes},
                )

            pcm = wf.readframes(frame_count)
    except BackendResponseError:
        raise
    except (wave.Error, EOFError, ValueError, OSError) as exc:
        raise BackendResponseError(
            f"Corrupt or unreadable WAV data for {path}: {exc}",
            details={"path": str(path)},
        ) from exc

    if len(pcm) != expected_pcm_bytes:
        raise BackendResponseError(
            f"Truncated WAV PCM frames for {path}: got {len(pcm)} of {expected_pcm_bytes} bytes",
            details={"path": str(path), "actual": len(pcm), "expected": expected_pcm_bytes},
        )

    return WavMetadata(
        path=path,
        sample_rate=sample_rate,
        channels=channels,
        sample_width=sample_width,
        frame_count=frame_count,
        duration_seconds=frame_count / sample_rate,
    )


def inspect_wav(path: Path) -> WavMetadata:
    """Read a WAV file from disk with size cap and validate its metadata."""
    try:
        st = path.stat()
        if not path.is_file():
            raise BackendResponseError(
                f"WAV path is not a regular file: {path}",
                details={"path": str(path)},
            )
        if st.st_size > MAX_WAV_BYTES:
            raise BackendResponseError(
                f"WAV file exceeds MAX_WAV_BYTES ({st.st_size} > {MAX_WAV_BYTES}): {path}",
                details={"path": str(path), "size": st.st_size},
            )
        data = path.read_bytes()
    except BackendResponseError:
        raise
    except OSError as exc:
        raise BackendResponseError(
            f"Cannot read WAV file {path}: {exc}",
            details={"path": str(path)},
        ) from exc
    return inspect_wav_bytes(data, path)


def normalize_wav_frames(
    wav_bytes: bytes,
    target_frames: int,
    *,
    expected_sample_rate: int = 48000,
    expected_channels: int = 2,
    expected_sample_width: int = 2,
) -> bytes:
    """Deterministically trim or zero-pad WAV audio to an exact frame count."""
    if target_frames <= 0:
        raise BackendResponseError(
            f"target_frames must be positive, got {target_frames}",
            details={"target_frames": target_frames},
        )
    _validate_pcm_params(expected_sample_rate, expected_channels, expected_sample_width)

    meta = inspect_wav_bytes(wav_bytes, Path("<memory>"))
    if (
        meta.sample_rate != expected_sample_rate
        or meta.channels != expected_channels
        or meta.sample_width != expected_sample_width
    ):
        raise BackendResponseError(
            (
                f"WAV format mismatch: expected {expected_sample_rate}Hz/"
                f"{expected_channels}ch/{expected_sample_width}B, got "
                f"{meta.sample_rate}Hz/{meta.channels}ch/{meta.sample_width}B"
            ),
            details={
                "sample_rate": meta.sample_rate,
                "channels": meta.channels,
                "sample_width": meta.sample_width,
            },
        )

    frame_bytes = expected_channels * expected_sample_width
    target_bytes = target_frames * frame_bytes
    if target_bytes > MAX_PCM_BYTES:
        raise BackendResponseError(
            f"Normalized PCM payload exceeds MAX_PCM_BYTES ({target_bytes} > {MAX_PCM_BYTES})",
            details={"target_bytes": target_bytes, "max_pcm_bytes": MAX_PCM_BYTES},
        )

    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        pcm = wf.readframes(meta.frame_count)

    if len(pcm) > target_bytes:
        pcm = pcm[:target_bytes]
    elif len(pcm) < target_bytes:
        pcm = pcm + (b"\x00" * (target_bytes - len(pcm)))

    return pcm_to_wav_bytes(
        pcm,
        sample_rate=expected_sample_rate,
        channels=expected_channels,
        sample_width=expected_sample_width,
    )


def verify_stem_sync(
    stem_paths: dict[str, Path],
    *,
    expected_sample_rate: int = 48000,
    expected_duration_seconds: float | None = None,
    raise_on_mismatch: bool = True,
) -> StemSyncReport:
    """Verify sample-rate, stereo 16-bit format, and zero-frame drift across stems."""
    stems: dict[str, WavMetadata] = {}
    for name, path in stem_paths.items():
        if not path.exists():
            raise StemSyncError(
                f"Missing stem file for '{name}': {path}",
                details={"layer": name, "path": str(path)},
            )
        stems[name] = inspect_wav(path)

    if expected_duration_seconds is not None:
        expected_frame_count = round(expected_duration_seconds * expected_sample_rate)
    elif stems:
        expected_frame_count = next(iter(stems.values())).frame_count
    else:
        expected_frame_count = 0

    mismatches: list[str] = []
    if not stems:
        mismatches.append("No stems provided for sync verification")

    for name, meta in stems.items():
        if meta.channels != 2:
            mismatches.append(f"{name}: expected 2 channels (stereo), got {meta.channels}")
        if meta.sample_width != 2:
            mismatches.append(
                f"{name}: expected sample_width=2 (16-bit), got {meta.sample_width}"
            )
        if meta.sample_rate != expected_sample_rate:
            mismatches.append(
                f"{name}: expected sample_rate={expected_sample_rate}, got {meta.sample_rate}"
            )
        if meta.frame_count != expected_frame_count:
            mismatches.append(
                f"{name}: expected {expected_frame_count} frames, got {meta.frame_count}"
            )

    in_sync = len(mismatches) == 0
    report = StemSyncReport(
        in_sync=in_sync,
        expected_sample_rate=expected_sample_rate,
        expected_frame_count=expected_frame_count,
        stems=stems,
        mismatches=mismatches,
    )

    if not in_sync and raise_on_mismatch:
        raise StemSyncError(
            f"Stem sync failed ({len(mismatches)} mismatch(es)): {'; '.join(mismatches)}",
            details={
                "mismatches": mismatches,
                "expected_sample_rate": expected_sample_rate,
                "expected_frame_count": expected_frame_count,
            },
        )
    return report
