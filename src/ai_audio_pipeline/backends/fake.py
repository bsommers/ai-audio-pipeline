"""Deterministic fake Lyria backend with call recording and fault injection."""

from __future__ import annotations

import hashlib
import io
import math
import struct
import wave
from pathlib import Path
from typing import Literal

from ai_audio_pipeline.errors import ValidationError

FaultKind = Exception | Literal["corrupt_wav", "frame_drift"]

_BATCH_SAMPLE_RATE = 44100
_REALTIME_SAMPLE_RATE = 48000
_CHANNELS = 2
_SAMPLE_WIDTH = 2
_BYTES_PER_FRAME = _CHANNELS * _SAMPLE_WIDTH


def _synthesize_stereo_pcm(seed_key: str, sample_rate: int, frame_count: int) -> bytes:
    """Synthesize deterministic 16-bit signed LE stereo PCM for frame_count frames."""
    if frame_count <= 0:
        return b""

    digest = hashlib.sha256(seed_key.encode("utf-8")).digest()
    freq_hz = 220.0 + float(digest[0])
    amplitude = 8000.0 + float(digest[1]) * 30.0
    phase_offset = (float(digest[2]) / 255.0) * math.pi

    # Build at most 1 second of audio, then tile to frame_count for O(1) synthesis cost.
    cycle_frames = min(frame_count, sample_rate)
    samples: list[int] = []
    two_pi_f = 2.0 * math.pi * freq_hz
    for idx in range(cycle_frames):
        t = idx / float(sample_rate)
        left = int(amplitude * math.sin(two_pi_f * t))
        right = int(amplitude * math.sin(two_pi_f * t + phase_offset))
        # Amplitude is at most 8000 + 255 * 30 = 15650, safely inside int16.
        samples.append(left)
        samples.append(right)

    cycle_bytes = struct.pack(f"<{len(samples)}h", *samples)
    total_bytes = frame_count * _BYTES_PER_FRAME
    if len(cycle_bytes) >= total_bytes:
        return cycle_bytes[:total_bytes]

    repeats, remainder = divmod(total_bytes, len(cycle_bytes))
    return (cycle_bytes * repeats) + cycle_bytes[:remainder]


def _encode_wav(pcm_bytes: bytes, sample_rate: int) -> bytes:
    """Wrap raw 16-bit stereo PCM bytes into a standard RIFF/WAVE container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(_CHANNELS)
        wf.setsampwidth(_SAMPLE_WIDTH)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _synthesize_mp3(seed_key: str, duration_seconds: float) -> bytes:
    """Synthesize deterministic MP3-like frame bytes with ID3 header and MPEG sync."""
    # ~38.28 MPEG-1 Layer 3 frames/sec at 44.1 kHz
    frame_count = max(1, round(duration_seconds * 38))
    id3_header = b"ID3\x03\x00\x00\x00\x00\x00\x00"
    frame_sync = b"\xff\xfb\x90\x00"
    payload_len = 413  # 417-byte total frame at 128 kbps / 44.1 kHz

    chunks: list[bytes] = [id3_header]
    seed_digest = hashlib.sha256(seed_key.encode("utf-8")).digest()
    for idx in range(frame_count):
        block = hashlib.sha256(seed_digest + idx.to_bytes(4, "little")).digest()
        repeats, rem = divmod(payload_len, len(block))
        chunks.append(frame_sync)
        chunks.append((block * repeats) + block[:rem])
    return b"".join(chunks)


class FakeLyriaBackend:
    """Deterministic fake Lyria backend supporting call tracking and fault injection."""

    def __init__(self, *, faults: dict[int, FaultKind] | None = None) -> None:
        self._faults: dict[int, FaultKind] = dict(faults) if faults else {}
        self.call_count: int = 0
        self.calls: list[dict[str, object]] = []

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
        """Synthesize deterministic WAV/MP3 bytes or inject configured faults."""
        call_idx = self.call_count
        self.call_count += 1
        self.calls.append(
            {
                "method": "generate_music_bytes",
                "model": model,
                "prompt": prompt,
                "audio_format": audio_format,
                "duration_seconds": duration_seconds,
                "image_paths": [p.name for p in image_paths],
                "timeout_seconds": timeout_seconds,
            }
        )

        fault = self._faults.get(call_idx)
        if isinstance(fault, Exception):
            raise fault
        if fault == "corrupt_wav":
            return b"CORRUPT"

        seed = f"batch|{model}|{prompt}|{audio_format}|{sorted(p.name for p in image_paths)}"
        if audio_format == "wav":
            sample_rate = _REALTIME_SAMPLE_RATE if model == "lyria-4" else _BATCH_SAMPLE_RATE
            frame_count = round(duration_seconds * sample_rate)
            pcm = _synthesize_stereo_pcm(seed, sample_rate, frame_count)
            return _encode_wav(pcm, sample_rate)
        if audio_format == "mp3":
            return _synthesize_mp3(seed, duration_seconds)
        raise ValidationError(f"Unsupported audio_format: {audio_format}", field="audio_format")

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
        """Synthesize deterministic 48 kHz 16-bit stereo PCM or inject configured faults."""
        call_idx = self.call_count
        self.call_count += 1
        self.calls.append(
            {
                "method": "stream_realtime_pcm",
                "model": model,
                "prompt": prompt,
                "bpm": bpm,
                "duration_seconds": duration_seconds,
                "mute_drums": mute_drums,
                "mute_bass": mute_bass,
                "timeout_seconds": timeout_seconds,
            }
        )

        fault = self._faults.get(call_idx)
        if isinstance(fault, Exception):
            raise fault
        if fault == "corrupt_wav":
            return b"\x00\x01\x02"

        frame_count = round(duration_seconds * _REALTIME_SAMPLE_RATE)
        if fault == "frame_drift":
            frame_count += 1

        seed = f"realtime|{model}|{prompt}|{bpm}|{mute_drums}|{mute_bass}"
        return _synthesize_stereo_pcm(seed, _REALTIME_SAMPLE_RATE, frame_count)
