"""Focused tests for Lyria 4, audio_fx decoding, Godot edge cases, and Phase 1 hardening."""

from __future__ import annotations

import io
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ai_audio_pipeline import (
    BackendResponseError,
    BackendTimeoutError,
    BackendUnavailableError,
    CrossfadeError,
    EnsureMusicBusRequest,
    ExportStemSetRequest,
    GenerateMusicRequest,
    GodotImportRequest,
    GodotIntegrationError,
    PipelineContext,
    StemLayer,
    StemSyncError,
    ValidationError,
    WireGodotProjectRequest,
    default_context,
    dispatch,
)
from ai_audio_pipeline.audio_fx import (
    SubprocessFFmpegRunner,
    _remap_decode_ffmpeg_error,
    crossfade_wav_loop,
    decode_audio_to_pcm_bytes,
    decode_mp3_to_wav_bytes,
    is_mp3_bytes,
)
from ai_audio_pipeline.backends import (
    FakeLyriaBackend,
    FakeMoodExtractor,
    GoogleGenAIMoodExtractor,
    NullLiveAudioPlayer,
)
from ai_audio_pipeline.backends.google_genai import (
    _extract_audio_bytes,
    _extract_interaction_audio_bytes,
    _maybe_close_client,
    read_api_key,
    translate_sdk_error,
)
from ai_audio_pipeline.cli import main as cli_main
from ai_audio_pipeline.core.pipeline import _sanitize_mood_descriptor, validate_music_routing
from ai_audio_pipeline.errors import (
    AudioPipelineError,
    PathBoundaryError,
    redact_secrets,
    register_secret,
)
from ai_audio_pipeline.godot.bus_layout import ensure_music_bus
from ai_audio_pipeline.godot.importer import _extract_uid, configure_godot_import
from ai_audio_pipeline.godot.wiring import wire_godot_project
from ai_audio_pipeline.mcp_server import _execute_tool
from ai_audio_pipeline.mcp_server import main as mcp_main
from ai_audio_pipeline.models import CrossfadeLoopRequest, VerifyStemSyncRequest
from ai_audio_pipeline.paths import (
    atomic_write_bytes,
    read_bounded_file_bytes,
    resolve_audio_output_path,
    resolve_project_path,
    to_res_path,
    validate_image_paths,
)
from ai_audio_pipeline.wav_utils import (
    inspect_wav,
    inspect_wav_bytes,
    normalize_wav_frames,
    pcm_to_wav_bytes,
    verify_stem_sync,
)


def _wav_bytes(frames: int, sample_rate: int = 48000, channels: int = 2) -> bytes:
    pcm = b"\x05\x00" * (frames * channels)
    return pcm_to_wav_bytes(pcm, sample_rate=sample_rate, channels=channels, sample_width=2)


# --- audio_fx.py ---


def test_is_mp3_bytes_rejects_jpeg_and_short_sync() -> None:
    assert is_mp3_bytes(b"\xff\xe0\x00\x10JFIF") is False
    assert is_mp3_bytes(b"\xff\xfb") is False
    assert is_mp3_bytes(b"\xff\xfb\x90\x00") is True
    assert is_mp3_bytes(b"ID3\x03\x00") is True


def test_decode_mp3_to_wav_error_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import ai_audio_pipeline.audio_fx as afx

    assert isinstance(
        _remap_decode_ffmpeg_error(CrossfadeError("ffmpeg not found")), BackendUnavailableError
    )
    assert isinstance(
        _remap_decode_ffmpeg_error(CrossfadeError("ffmpeg timed out")), BackendTimeoutError
    )
    assert isinstance(
        _remap_decode_ffmpeg_error(CrossfadeError("bad input")), BackendResponseError
    )

    monkeypatch.setattr(afx, "MAX_WAV_BYTES", 10)
    with pytest.raises(BackendResponseError, match="MAX_WAV_BYTES"):
        decode_mp3_to_wav_bytes(b"x" * 20)
    monkeypatch.setattr(afx, "MAX_WAV_BYTES", 200 * 1024 * 1024 + 1024 * 1024)

    class _RaiseRunner:
        def run(self, argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
            _ = (argv, timeout_seconds)
            raise CrossfadeError("ffmpeg timed out")

    with pytest.raises(BackendTimeoutError):
        decode_mp3_to_wav_bytes(b"ID3\x03\x00\x00", runner=_RaiseRunner())

    class _FailRunner:
        def run(self, argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
            _ = (argv, timeout_seconds)
            return 1, "", "decode fail"

    with pytest.raises(BackendResponseError, match="decode fail"):
        decode_mp3_to_wav_bytes(b"ID3\x03\x00\x00", runner=_FailRunner())

    class _EmptyOutRunner:
        def run(self, argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
            _ = (argv, timeout_seconds)
            return 0, "", ""

    with pytest.raises(BackendResponseError, match="empty decoded WAV"):
        decode_mp3_to_wav_bytes(b"ID3\x03\x00\x00", runner=_EmptyOutRunner())

    monkeypatch.setattr(afx, "MAX_WAV_BYTES", 64)

    class _HugeOutRunner:
        def run(self, argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
            _ = timeout_seconds
            Path(argv[-1]).write_bytes(b"0" * 100)
            return 0, "", ""

    with pytest.raises(BackendResponseError, match="Decoded WAV exceeds"):
        decode_mp3_to_wav_bytes(b"ID3\x03\x00\x00", runner=_HugeOutRunner())


def test_decode_audio_to_pcm_bytes_fast_path_and_validation() -> None:
    wav_48k = _wav_bytes(480, sample_rate=48000, channels=2)
    pcm = decode_audio_to_pcm_bytes(wav_48k, mime_type="audio/wav", sample_rate=48000, channels=2)
    assert len(pcm) == 480 * 4

    with pytest.raises(BackendResponseError, match="empty audio"):
        decode_audio_to_pcm_bytes(b"")
    with pytest.raises(ValidationError):
        decode_audio_to_pcm_bytes(wav_48k, sample_rate=0)
    with pytest.raises(BackendResponseError, match="Unsupported audio payload"):
        decode_audio_to_pcm_bytes(b"UNKNOWN_MAGIC", mime_type="application/octet-stream")


@pytest.mark.usefixtures("require_ffmpeg")
def test_decode_audio_to_pcm_bytes_real_ffmpeg(tmp_path: Path) -> None:
    # Resample 44.1 kHz WAV -> 48 kHz stereo PCM via real ffmpeg
    wav_44k = _wav_bytes(4410, sample_rate=44100, channels=2)
    resampled = decode_audio_to_pcm_bytes(
        wav_44k,
        mime_type="audio/wav",
        sample_rate=48000,
        channels=2,
        runner=SubprocessFFmpegRunner(),
    )
    assert len(resampled) > 0 and len(resampled) % 4 == 0

    # Real MP3 -> 48 kHz stereo PCM via real ffmpeg
    src_wav = tmp_path / "src.wav"
    src_mp3 = tmp_path / "src.mp3"
    src_wav.write_bytes(wav_44k)
    rc, _, err = SubprocessFFmpegRunner().run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(src_wav),
            str(src_mp3),
        ],
        15.0,
    )
    assert rc == 0, err
    mp3_pcm = decode_audio_to_pcm_bytes(src_mp3.read_bytes(), mime_type="audio/mp3")
    assert len(mp3_pcm) > 0 and len(mp3_pcm) % 4 == 0


def test_decode_audio_to_pcm_bytes_runner_errors() -> None:
    wav_44k = _wav_bytes(4410, sample_rate=44100, channels=2)

    class _RaiseRunner:
        def run(self, argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
            _ = (argv, timeout_seconds)
            raise CrossfadeError("ffmpeg not found")

    with pytest.raises(BackendUnavailableError):
        decode_audio_to_pcm_bytes(wav_44k, runner=_RaiseRunner())

    class _FailRunner:
        def run(self, argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
            _ = (argv, timeout_seconds)
            return 2, "", "boom"

    with pytest.raises(BackendResponseError, match="boom"):
        decode_audio_to_pcm_bytes(wav_44k, runner=_FailRunner())

    class _EmptyRunner:
        def run(self, argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
            _ = (argv, timeout_seconds)
            return 0, "", ""

    with pytest.raises(BackendResponseError, match="empty decoded WAV"):
        decode_audio_to_pcm_bytes(wav_44k, runner=_EmptyRunner())

    class _MismatchRunner:
        def run(self, argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
            _ = timeout_seconds
            Path(argv[-1]).write_bytes(_wav_bytes(100, sample_rate=44100, channels=2))
            return 0, "", ""

    with pytest.raises(BackendResponseError, match="format mismatch"):
        decode_audio_to_pcm_bytes(wav_44k, sample_rate=48000, runner=_MismatchRunner())


def test_crossfade_extra_error_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import ai_audio_pipeline.audio_fx as afx

    in_wav = tmp_path / "in.wav"
    out_wav = tmp_path / "out.wav"
    in_wav.write_bytes(_wav_bytes(48000 * 2, sample_rate=48000, channels=2))

    # Unsupported 3-channel WAV
    bad_buf = io.BytesIO()
    with wave.open(bad_buf, "wb") as wf:
        wf.setnchannels(3)
        wf.setsampwidth(2)
        wf.setframerate(48000)
        wf.writeframes(b"\x00" * 30)
    bad_wav = tmp_path / "bad3ch.wav"
    bad_wav.write_bytes(bad_buf.getvalue())
    with pytest.raises(CrossfadeError, match="Unsupported"):
        crossfade_wav_loop(bad_wav, out_wav, 100)

    # Truncated WAV payload
    trunc_wav = tmp_path / "trunc.wav"
    trunc_wav.write_bytes(in_wav.read_bytes()[:-16])
    with pytest.raises(CrossfadeError, match="Truncated"):
        crossfade_wav_loop(trunc_wav, out_wav, 100)

    # Oversize WAV rejected before read
    monkeypatch.setattr(afx, "MAX_WAV_BYTES", 32)
    with pytest.raises(CrossfadeError, match="MAX_WAV_BYTES"):
        crossfade_wav_loop(in_wav, out_wav, 100)
    monkeypatch.setattr(afx, "MAX_WAV_BYTES", 200 * 1024 * 1024 + 1024 * 1024)

    # Output format mismatch
    class _WrongRateRunner:
        def run(self, argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
            _ = timeout_seconds
            Path(argv[-1]).write_bytes(_wav_bytes(44100, sample_rate=44100, channels=2))
            return 0, "", ""

    with pytest.raises(CrossfadeError, match="format mismatch"):
        crossfade_wav_loop(in_wav, out_wav, 100, runner=_WrongRateRunner())

    # Empty output from ffmpeg
    class _NoOutRunner:
        def run(self, argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
            _ = (argv, timeout_seconds)
            return 0, "", ""

    with pytest.raises(CrossfadeError, match="empty output"):
        crossfade_wav_loop(in_wav, out_wav, 100, runner=_NoOutRunner())

    # Target duration <= 0
    with pytest.raises(ValidationError):
        crossfade_wav_loop(in_wav, out_wav, 0, target_duration_seconds=0.0)


# --- wav_utils.py ---


def test_wav_utils_extra_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import ai_audio_pipeline.wav_utils as wu

    # Directory passed to inspect_wav
    with pytest.raises(BackendResponseError, match="not a regular file"):
        inspect_wav(tmp_path)

    wav_file = tmp_path / "ok.wav"
    wav_file.write_bytes(_wav_bytes(100))
    monkeypatch.setattr(wu, "MAX_WAV_BYTES", 10)
    with pytest.raises(BackendResponseError, match="MAX_WAV_BYTES"):
        inspect_wav(wav_file)
    monkeypatch.setattr(wu, "MAX_WAV_BYTES", 200 * 1024 * 1024 + 1024 * 1024)

    # normalize_wav_frames bounds
    with pytest.raises(BackendResponseError, match="positive"):
        normalize_wav_frames(wav_file.read_bytes(), target_frames=0)
    monkeypatch.setattr(wu, "MAX_PCM_BYTES", 16)
    with pytest.raises(BackendResponseError, match="MAX_PCM_BYTES"):
        normalize_wav_frames(_wav_bytes(2), target_frames=10)
    monkeypatch.setattr(wu, "MAX_PCM_BYTES", 200 * 1024 * 1024)

    # Truncated declared frames (patch data chunk size at bytes 40..44)
    import struct

    valid_wav = bytearray(wav_file.read_bytes())
    valid_wav[40:44] = struct.pack("<I", 999999)
    with pytest.raises(BackendResponseError, match="Truncated"):
        inspect_wav_bytes(bytes(valid_wav), Path("t.wav"))

    # Empty stem dict and missing stem file
    with pytest.raises(StemSyncError, match="No stems"):
        verify_stem_sync({})
    with pytest.raises(StemSyncError, match="Missing stem"):
        verify_stem_sync({"drums": tmp_path / "missing.wav"})

    # Sample rate > MAX_SAMPLE_RATE
    with pytest.raises(BackendResponseError):
        pcm_to_wav_bytes(b"\x00\x00\x00\x00", sample_rate=500000)


# --- paths.py & errors.py ---


def test_paths_and_errors_hardening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Recursive detail redaction + URL/header/Bearer + registered secret
    secret = "custom+secret/token=99"
    register_secret(secret)
    monkeypatch.setenv("GEMINI_API_KEY", "  env_secret_12345  ")
    err = AudioPipelineError(
        "Bearer abc123 x-goog-api-key: hdrkey https://x?key=qkey",
        details={"nested": [secret, "env_secret_12345", {"k": "custom%2Bsecret%2Ftoken%3D99"}]},
    )
    assert "abc123" not in err.message
    assert "hdrkey" not in err.message
    assert "qkey" not in err.message
    assert secret not in str(err.details)
    assert "env_secret_12345" not in str(err.details)
    assert "custom%2Bsecret" not in str(err.details)
    assert redact_secrets("ok") == "ok"

    # project_root NUL byte
    with pytest.raises(PathBoundaryError):
        resolve_project_path(Path("bad\x00root"), "a.wav")

    # to_res_path escape
    with pytest.raises(PathBoundaryError):
        to_res_path(tmp_path, Path("/etc/passwd"))

    # resolve_audio_output_path invalid format
    from ai_audio_pipeline.models import LoopKind

    with pytest.raises(ValidationError):
        resolve_audio_output_path(tmp_path, LoopKind.BGM, "ok", "flac")

    # validate_image_paths rejects directory and 0-byte file
    img_dir = tmp_path / "dir.png"
    img_dir.mkdir()
    with pytest.raises(ValidationError, match="not a regular file"):
        validate_image_paths(tmp_path, [img_dir])

    empty_img = tmp_path / "empty.png"
    empty_img.write_bytes(b"")
    with pytest.raises(ValidationError, match="empty"):
        validate_image_paths(tmp_path, [empty_img])

    # read_bounded_file_bytes rejects symlink and oversize
    real = tmp_path / "real.bin"
    real.write_bytes(b"0123456789")
    sym = tmp_path / "sym.bin"
    sym.symlink_to(real)
    with pytest.raises(ValidationError):
        read_bounded_file_bytes(sym, 100)
    with pytest.raises(ValidationError, match="max size"):
        read_bounded_file_bytes(real, 5)
    assert read_bounded_file_bytes(real, 10) == b"0123456789"

    # atomic_write_bytes rejects dir and TOCTOU overwrite=False
    with pytest.raises(ValidationError, match="directory"):
        atomic_write_bytes(img_dir, b"x")
    dest = tmp_path / "file.bin"
    atomic_write_bytes(dest, b"first", overwrite=False)
    with pytest.raises(ValidationError, match="already exists"):
        atomic_write_bytes(dest, b"second", overwrite=False)
    assert dest.read_bytes() == b"first"


# --- pipeline.py & Lyria 4 ---


async def test_pipeline_lyria4_and_hardening_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AI_AUDIO_BACKEND", "bogus_mode")
    with pytest.raises(ValidationError, match="AI_AUDIO_BACKEND"):
        default_context()
    monkeypatch.delenv("AI_AUDIO_BACKEND", raising=False)

    assert _sanitize_mood_descriptor("dark\n\tneon\x00" + " x" * 200).startswith("dark neon")
    assert len(_sanitize_mood_descriptor("a" * 500)) == 256

    img = tmp_path / "mood.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    backend = FakeLyriaBackend()
    ctx = PipelineContext(
        backend=backend,
        mood_extractor=FakeMoodExtractor(),
        live_player=NullLiveAudioPlayer(),
        ffmpeg_runner=SubprocessFFmpegRunner(),
    )

    # lyria-4 WAV with mood image uses mood extractor and passes empty image_paths
    res_wav = await dispatch(
        GenerateMusicRequest(
            project_root=tmp_path,
            prompt="orbital station",
            name="station",
            kind="bgm",
            model="lyria-4",
            audio_format="wav",
            duration_seconds=1.0,
            image_paths=[img],
        ),
        ctx=ctx,
    )
    assert res_wav.sample_rate == 48000
    assert backend.calls[-1]["image_paths"] == []

    # lyria-4 MP3 loop
    res_mp3 = await dispatch(
        GenerateMusicRequest(
            project_root=tmp_path,
            prompt="chill lobby",
            name="lobby",
            kind="loop",
            model="lyria-4",
            audio_format="mp3",
            duration_seconds=2.0,
        ),
        ctx=ctx,
    )
    assert res_mp3.output_path.is_file()

    # lyria-4 with images and no MoodExtractor raises BackendUnavailableError
    no_mood_ctx = PipelineContext(
        backend=backend,
        mood_extractor=None,
        live_player=NullLiveAudioPlayer(),
        ffmpeg_runner=SubprocessFFmpegRunner(),
    )
    with pytest.raises(BackendUnavailableError, match="MoodExtractor"):
        await dispatch(
            GenerateMusicRequest(
                project_root=tmp_path,
                prompt="x",
                name="nomood",
                model="lyria-4",
                image_paths=[img],
                duration_seconds=1.0,
            ),
            ctx=no_mood_ctx,
        )

    # Invalid MP3 bytes rejected
    class _BadMp3Backend(FakeLyriaBackend):
        async def generate_music_bytes(self, **kwargs: object) -> bytes:
            return b"NOT_AN_MP3"

    with pytest.raises(BackendResponseError, match="invalid MP3"):
        await dispatch(
            GenerateMusicRequest(
                project_root=tmp_path,
                prompt="loop",
                name="badmp3",
                kind="loop",
                model="lyria-3-clip-preview",
                audio_format="mp3",
                duration_seconds=2.0,
            ),
            ctx=PipelineContext(
                backend=_BadMp3Backend(),
                mood_extractor=FakeMoodExtractor(),
                live_player=NullLiveAudioPlayer(),
                ffmpeg_runner=SubprocessFFmpegRunner(),
            ),
        )

    # Blank prompt rejected by Pydantic validator
    with pytest.raises(Exception, match="empty or whitespace"):
        GenerateMusicRequest(project_root=tmp_path, prompt="   ", name="blank")

    # validate_music_routing catches invalid lyria-4 format if constructed directly
    bad_req = GenerateMusicRequest.model_construct(
        project_root=tmp_path,
        prompt="p",
        name="n",
        kind="bgm",
        model="lyria-4",
        audio_format="flac",
        duration_seconds=5.0,
        image_paths=[],
        crossfade_ms=0,
        configure_godot_import=False,
        overwrite=False,
    )
    with pytest.raises(ValidationError, match="audio_format"):
        validate_music_routing(bad_req)

    # Empty / duplicate layers on verify_stem_sync and export_stem_set
    with pytest.raises(ValidationError, match="layers"):
        await dispatch(
            VerifyStemSyncRequest(project_root=tmp_path, track_id="t", layers=()), ctx=ctx
        )
    with pytest.raises(ValidationError, match="unique"):
        await dispatch(
            ExportStemSetRequest(
                project_root=tmp_path,
                track_id="t",
                style_prompt="s",
                bpm=120,
                layers=(StemLayer.DRUMS, StemLayer.DRUMS),
            ),
            ctx=ctx,
        )

    # CrossfadeLoopRequest rejects directory input
    with pytest.raises(ValidationError, match="regular file"):
        await dispatch(
            CrossfadeLoopRequest(
                project_root=tmp_path,
                input_path=tmp_path,
                output_path=tmp_path / "out.wav",
                crossfade_ms=50,
            ),
            ctx=ctx,
        )


# --- godot/*.py ---


def test_godot_uncovered_branches(tmp_path: Path) -> None:
    # Backslash and control char rejected in bus_name
    for bad in ("Mus\\ic", "Mus\x07ic"):
        with pytest.raises(ValidationError):
            ensure_music_bus(EnsureMusicBusRequest(project_root=tmp_path, bus_name=bad))

    # Fresh Master bus file
    master = ensure_music_bus(EnsureMusicBusRequest(project_root=tmp_path, bus_name="Master"))
    assert master.bus_index == 0 and master.created_file is True

    # Missing [resource] section raises GodotIntegrationError
    bus_path = tmp_path / "default_bus_layout.tres"
    bus_path.write_text("[other]\nfoo=bar\n", encoding="utf-8")
    with pytest.raises(GodotIntegrationError, match="missing \\[resource\\]"):
        ensure_music_bus(EnsureMusicBusRequest(project_root=tmp_path))

    # [resource] followed by another section + non-bus line + trailing blank lines
    bus_path.write_text("[resource]\n; comment\n\n[other]\na=1\n", encoding="utf-8")
    added = ensure_music_bus(EnsureMusicBusRequest(project_root=tmp_path, bus_name="Music"))
    assert added.added_bus is True and added.bus_index == 1

    # Invalid UTF-8 in .import raises GodotIntegrationError
    imp = tmp_path / "bad.wav.import"
    imp.write_bytes(b"\xff\xfe\xfd")
    with pytest.raises(GodotIntegrationError):
        configure_godot_import(
            GodotImportRequest(
                project_root=tmp_path, audio_path=tmp_path / "bad.wav", loop_enabled=True
            )
        )
    assert _extract_uid([("uid", '""')]) is None

    # wiring: missing project.godot -> autoload_registered=False
    w1 = wire_godot_project(
        WireGodotProjectRequest(project_root=tmp_path, track_id="no_such", register_autoload=True)
    )
    assert w1.autoload_registered is False

    # wiring: custom AudioManager preserved when overwrite_manager=False
    proj = tmp_path / "project.godot"
    proj.write_text(
        '[autoload]\n\nAudioManager="*res://custom.gd"\n\n[display]\n', encoding="utf-8"
    )
    w2 = wire_godot_project(
        WireGodotProjectRequest(
            project_root=tmp_path, register_autoload=True, overwrite_manager=False
        )
    )
    assert w2.autoload_registered is False
    assert "custom.gd" in proj.read_text(encoding="utf-8")

    # wiring: overwritten when overwrite_manager=True
    w3 = wire_godot_project(
        WireGodotProjectRequest(
            project_root=tmp_path, register_autoload=True, overwrite_manager=True
        )
    )
    assert w3.autoload_registered is True
    assert "autoload/audio_manager.gd" in proj.read_text(encoding="utf-8")


# --- google_genai.py, mood.py, cli.py, mcp_server.py ---


async def test_google_genai_mood_cli_mcp_edge_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Non-int APIError code safe parsing
    err_str = translate_sdk_error(RuntimeError("generic"), "k")
    assert isinstance(err_str, BackendResponseError)

    # _extract_audio_bytes empty & _extract_interaction_audio_bytes raw bytes/empty
    with pytest.raises(BackendResponseError):
        _extract_audio_bytes(SimpleNamespace(candidates=[]))
    raw, mime = _extract_interaction_audio_bytes(
        SimpleNamespace(output_audio=SimpleNamespace(data=b"RIFFWAVE", mime_type="audio/wav"))
    )
    assert raw == b"RIFFWAVE" and mime == "audio/wav"
    with pytest.raises(BackendResponseError):
        _extract_interaction_audio_bytes(
            SimpleNamespace(output_audio=SimpleNamespace(data=b"", mime_type="audio/wav"))
        )

    # _maybe_close_client swallows close errors safely
    class _BadClose:
        async def aclose(self) -> None:
            raise RuntimeError("close err")

    await _maybe_close_client(SimpleNamespace(aio=_BadClose()))

    # Explicit missing AI_AUDIO_CREDENTIALS_FILE raises BackendUnavailableError
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("AI_AUDIO_CREDENTIALS_FILE", str(tmp_path / "does_not_exist.toml"))
    with pytest.raises(BackendUnavailableError, match="does_not_exist"):
        read_api_key()

    # Mood extractor empty image list returns default without needing API key
    mood = GoogleGenAIMoodExtractor()
    assert await mood.extract_mood([], 5.0)
    assert await FakeMoodExtractor().extract_mood([tmp_path / "---.png"], 5.0)

    # mcp _execute_tool Pydantic error & unexpected exception redaction
    from pydantic import ValidationError as PydanticValidationError

    def _raise_pydantic() -> GenerateMusicRequest:
        return GenerateMusicRequest(project_root=tmp_path, prompt="   ", name="bad")

    res_pyd = await _execute_tool(None, _raise_pydantic)
    assert res_pyd["error"]["code"] == "VALIDATION_ERROR"
    assert isinstance(PydanticValidationError, type)

    def _raise_runtime() -> GenerateMusicRequest:
        raise RuntimeError("boom Bearer supersecret99")

    res_err = await _execute_tool(None, _raise_runtime)
    assert res_err["error"]["code"] == "PIPELINE_ERROR"
    assert "supersecret99" not in res_err["error"]["message"]

    # mcp main() with mocked server.run
    fake_server = MagicMock()
    monkeypatch.setattr("ai_audio_pipeline.mcp_server.create_mcp_server", lambda _ctx: fake_server)
    assert mcp_main(["--fake"]) == 0
    fake_server.run.assert_called_once_with(transport="stdio")

    # cli main() generic exception fallback redacts secrets
    monkeypatch.setattr(
        "ai_audio_pipeline.cli.dispatch_sync",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("crash Bearer clisecret42")),
    )
    rc = cli_main(
        [
            "--json",
            "--fake",
            "godot",
            "ensure-bus",
            "--project-root",
            str(tmp_path),
        ]
    )
    assert rc == 1
    stderr = capsys.readouterr().err
    assert "clisecret42" not in stderr
    assert "PIPELINE_ERROR" in stderr
