"""Unit tests for core pipeline routing, execution, and unified dispatcher (TC-01..03, TC-09)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Literal

import pytest

from ai_audio_pipeline import (
    AudioFormat,
    CommandName,
    CrossfadeLoopRequest,
    EnsureMusicBusRequest,
    ExportAgentRulesRequest,
    GenerateMusicRequest,
    GodotImportRequest,
    PipelineContext,
    StemLayer,
    StreamRealtimeRequest,
    ValidationError,
    VerifyStemSyncRequest,
    WireGodotProjectRequest,
    default_context,
    dispatch,
    dispatch_sync,
)
from ai_audio_pipeline.audio_fx import SubprocessFFmpegRunner
from ai_audio_pipeline.backends.fake import FakeLyriaBackend
from ai_audio_pipeline.backends.mood import FakeMoodExtractor
from ai_audio_pipeline.backends.playback import NullLiveAudioPlayer, RecordingLiveAudioPlayer
from ai_audio_pipeline.core.dispatcher import COMMAND_REGISTRY
from ai_audio_pipeline.errors import BackendResponseError
from ai_audio_pipeline.wav_utils import inspect_wav


def _make_fake_ctx() -> tuple[PipelineContext, FakeLyriaBackend, RecordingLiveAudioPlayer]:
    backend = FakeLyriaBackend()
    player = RecordingLiveAudioPlayer()
    ctx = PipelineContext(
        backend=backend,
        mood_extractor=FakeMoodExtractor(),
        live_player=player,
        ffmpeg_runner=SubprocessFFmpegRunner(),
        timeout_seconds=30.0,
    )
    return ctx, backend, player


def _write_dummy_png(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Minimal valid PNG header signature + bytes for file-existence/extension/size checks
    path.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    return path


def test_command_registry_covers_all_commands() -> None:
    assert set(COMMAND_REGISTRY.keys()) == set(CommandName)


def test_default_context_fake_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = default_context(fake=True)
    assert isinstance(ctx.backend, FakeLyriaBackend)
    assert isinstance(ctx.mood_extractor, FakeMoodExtractor)
    assert isinstance(ctx.live_player, NullLiveAudioPlayer)
    assert isinstance(ctx.ffmpeg_runner, SubprocessFFmpegRunner)

    monkeypatch.setenv("AI_AUDIO_BACKEND", "fake")
    ctx_env = default_context()
    assert isinstance(ctx_env.backend, FakeLyriaBackend)


async def test_tc01_generate_bgm_wav_with_images_and_import(tmp_path: Path) -> None:
    ctx, backend, _ = _make_fake_ctx()
    img1 = _write_dummy_png(tmp_path / "assets/art/castle_gate.png")
    img2 = _write_dummy_png(tmp_path / "assets/art/throne_room.png")

    req = GenerateMusicRequest(
        project_root=tmp_path,
        prompt="epic dark fantasy castle orchestra",
        name="castle_theme",
        kind="bgm",
        model="lyria-3.5",
        audio_format="wav",
        duration_seconds=2.0,
        image_paths=[Path("assets/art/castle_gate.png"), img2],
    )
    res = await dispatch(req, ctx=ctx)

    expected_out = tmp_path.resolve() / "assets/audio/music/bgm_castle_theme_full.wav"
    expected_import = Path(f"{expected_out}.import")
    assert res.output_path == expected_out
    assert res.res_path == "res://assets/audio/music/bgm_castle_theme_full.wav"
    assert res.model == "lyria-3.5"
    assert res.audio_format == "wav"
    assert res.sample_rate == 44100
    assert res.frame_count == 88200
    assert res.duration_seconds == pytest.approx(2.0)
    assert res.image_count == 2
    assert res.import_file == expected_import
    assert expected_out.is_file()
    assert expected_import.is_file()

    import_text = expected_import.read_text(encoding="utf-8")
    assert "edit/loop_mode=1" in import_text
    assert 'source_file="res://assets/audio/music/bgm_castle_theme_full.wav"' in import_text

    assert backend.call_count == 1
    assert backend.calls[0]["image_paths"] == [img1.name, img2.name]


async def test_tc02_generate_30s_mp3_loop(tmp_path: Path) -> None:
    ctx, backend, _ = _make_fake_ctx()
    req = GenerateMusicRequest(
        project_root=tmp_path,
        prompt="mysterious ancient forest ambience",
        name="forest_zone",
        kind="loop",
        model="lyria-3-clip-preview",
        audio_format="mp3",
        duration_seconds=30.0,
    )
    res = await dispatch(req, ctx=ctx)

    expected_out = tmp_path.resolve() / "assets/audio/music/loop_forest_zone.mp3"
    expected_import = Path(f"{expected_out}.import")
    assert res.output_path == expected_out
    assert res.res_path == "res://assets/audio/music/loop_forest_zone.mp3"
    assert res.sample_rate is None
    assert res.frame_count is None
    assert res.duration_seconds == pytest.approx(30.0)
    assert res.import_file == expected_import
    assert expected_out.read_bytes().startswith(b"ID3")

    import_text = expected_import.read_text(encoding="utf-8")
    assert 'importer="mp3"' in import_text
    assert "loop=true" in import_text
    assert backend.call_count == 1


async def test_tc03_generate_stinger_wav_disables_loop(tmp_path: Path) -> None:
    ctx, backend, _ = _make_fake_ctx()
    req = GenerateMusicRequest(
        project_root=tmp_path,
        prompt="triumphant brass victory fanfare",
        name="quest_clear",
        kind="stinger",
        model="lyria-3.5",
        audio_format="wav",
        duration_seconds=2.0,
    )
    res = await dispatch(req, ctx=ctx)

    expected_out = tmp_path.resolve() / "assets/audio/sfx/stinger_quest_clear.wav"
    expected_import = Path(f"{expected_out}.import")
    assert res.output_path == expected_out
    assert res.res_path == "res://assets/audio/sfx/stinger_quest_clear.wav"
    assert res.import_file == expected_import
    assert "edit/loop_mode=0" in expected_import.read_text(encoding="utf-8")
    assert backend.call_count == 1


@pytest.mark.parametrize(
    ("kwargs", "expected_field"),
    [
        (
            {"model": "lyria-3.5", "audio_format": "mp3", "kind": "bgm"},
            "audio_format",
        ),
        (
            {"model": "lyria-3.5", "audio_format": "wav", "kind": "loop"},
            "kind",
        ),
        (
            {"model": "lyria-3-clip-preview", "audio_format": "wav", "kind": "loop"},
            "audio_format",
        ),
        (
            {"model": "lyria-3-clip-preview", "audio_format": "mp3", "kind": "bgm"},
            "kind",
        ),
        (
            {"model": "lyria-3-clip-preview", "audio_format": "mp3", "kind": "stinger"},
            "kind",
        ),
        (
            {
                "model": "lyria-3-clip-preview",
                "audio_format": "mp3",
                "kind": "loop",
                "duration_seconds": 35.0,
            },
            "duration_seconds",
        ),
        (
            {
                "model": "lyria-3-clip-preview",
                "audio_format": "mp3",
                "kind": "loop",
                "crossfade_ms": 100,
            },
            "crossfade_ms",
        ),
        (
            {
                "model": "lyria-3.5",
                "audio_format": "wav",
                "kind": "bgm",
                "duration_seconds": 2.0,
                "crossfade_ms": 5,
            },
            "crossfade_ms",
        ),
    ],
)
async def test_tc09_routing_errors_make_zero_backend_calls(
    tmp_path: Path,
    kwargs: dict[str, object],
    expected_field: str,
) -> None:
    ctx, backend, _ = _make_fake_ctx()
    base: dict[str, object] = {
        "project_root": tmp_path,
        "prompt": "test prompt",
        "name": "bad_route",
        "duration_seconds": 10.0,
    }
    base.update(kwargs)
    req = GenerateMusicRequest.model_validate(base)

    with pytest.raises(ValidationError) as exc_info:
        await dispatch(req, ctx=ctx)

    assert exc_info.value.field == expected_field
    assert backend.call_count == 0


async def test_generate_music_overwrite_refusal_and_override(tmp_path: Path) -> None:
    ctx, backend, _ = _make_fake_ctx()
    req = GenerateMusicRequest(
        project_root=tmp_path,
        prompt="castle motif",
        name="castle",
        kind="bgm",
        model="lyria-3.5",
        audio_format="wav",
        duration_seconds=2.0,
        overwrite=False,
    )
    first = await dispatch(req, ctx=ctx)
    assert first.output_path.exists()
    assert backend.call_count == 1

    with pytest.raises(ValidationError) as exc_info:
        await dispatch(req, ctx=ctx)
    assert exc_info.value.field == "overwrite"
    assert backend.call_count == 1

    req_overwrite = req.model_copy(update={"overwrite": True, "prompt": "castle motif v2"})
    second = await dispatch(req_overwrite, ctx=ctx)
    assert second.output_path == first.output_path
    assert backend.call_count == 2


@pytest.mark.usefixtures("require_ffmpeg")
async def test_generate_music_with_wav_crossfade(tmp_path: Path) -> None:
    ctx, backend, _ = _make_fake_ctx()
    req = GenerateMusicRequest(
        project_root=tmp_path,
        prompt="seamless dungeon loop",
        name="dungeon",
        kind="bgm",
        model="lyria-3.5",
        audio_format="wav",
        duration_seconds=2.0,
        crossfade_ms=100,
    )
    res = await dispatch(req, ctx=ctx)

    assert backend.calls[0]["duration_seconds"] == pytest.approx(2.1)
    assert res.frame_count == 88200
    assert res.duration_seconds == pytest.approx(2.0)
    assert res.crossfade_ms == 100
    assert inspect_wav(res.output_path).frame_count == 88200


async def test_generate_music_corrupt_wav_raises_backend_response_error(tmp_path: Path) -> None:
    ctx = PipelineContext(
        backend=FakeLyriaBackend(faults={0: "corrupt_wav"}),
        mood_extractor=FakeMoodExtractor(),
        live_player=NullLiveAudioPlayer(),
        ffmpeg_runner=SubprocessFFmpegRunner(),
    )
    req = GenerateMusicRequest(
        project_root=tmp_path,
        prompt="broken",
        name="broken_track",
        kind="bgm",
        model="lyria-3.5",
        audio_format="wav",
        duration_seconds=2.0,
        crossfade_ms=100,
    )
    with pytest.raises(BackendResponseError):
        await dispatch(req, ctx=ctx)
    assert not (tmp_path / "assets/audio/music/bgm_broken_track_full.wav").exists()


@pytest.mark.usefixtures("require_ffmpeg")
async def test_stream_realtime_music_with_play_live_and_crossfade(tmp_path: Path) -> None:
    ctx, backend, player = _make_fake_ctx()
    req = StreamRealtimeRequest(
        project_root=tmp_path,
        track_id="boss_fight",
        layer=StemLayer.DRUMS,
        prompt="driving industrial drums",
        bpm=130,
        duration_seconds=2.0,
        mute_drums=False,
        mute_bass=True,
        play_live=True,
        crossfade_ms=100,
    )
    res = await dispatch(req, ctx=ctx)

    expected_stem = tmp_path.resolve() / "assets/audio/stems/boss_fight/boss_fight_drums.wav"
    assert res.output_path == expected_stem
    assert res.res_path == "res://assets/audio/stems/boss_fight/boss_fight_drums.wav"
    assert res.wav.sample_rate == 48000
    assert res.wav.frame_count == 96000
    assert len(player.calls) == 1
    assert player.calls[0][1:] == (48000, 2, 2)
    assert backend.calls[0]["duration_seconds"] == pytest.approx(2.1)
    assert res.import_file is not None
    assert "edit/loop_mode=1" in res.import_file.read_text(encoding="utf-8")


@pytest.mark.usefixtures("require_ffmpeg")
async def test_dispatcher_routes_crossfade(tmp_path: Path) -> None:
    ctx, _, _ = _make_fake_ctx()
    stem_res = await dispatch(
        StreamRealtimeRequest(
            project_root=tmp_path,
            track_id="cave",
            layer=StemLayer.MELODY,
            prompt="cave chimes",
            bpm=90,
            duration_seconds=2.0,
        ),
        ctx=ctx,
    )
    xf_res = await dispatch(
        CrossfadeLoopRequest(
            project_root=tmp_path,
            input_path=stem_res.output_path,
            output_path=Path("assets/audio/music/bgm_cave_xf.wav"),
            crossfade_ms=100,
            target_duration_seconds=1.5,
        ),
        ctx=ctx,
    )
    assert xf_res.wav.frame_count == 72000


async def test_dispatcher_routes_utility_and_godot_commands(tmp_path: Path) -> None:
    ctx, _, _ = _make_fake_ctx()
    stem_res = await dispatch(
        StreamRealtimeRequest(
            project_root=tmp_path,
            track_id="cave",
            layer=StemLayer.MELODY,
            prompt="cave chimes",
            bpm=90,
            duration_seconds=2.0,
            configure_godot_import=False,
        ),
        ctx=ctx,
    )
    sync_res = await dispatch(
        VerifyStemSyncRequest(
            project_root=tmp_path,
            track_id="cave",
            expected_duration_seconds=2.0,
            layers=(StemLayer.MELODY,),
        ),
        ctx=ctx,
    )
    assert sync_res.in_sync is True

    imp_res = await dispatch(
        GodotImportRequest(
            project_root=tmp_path,
            audio_path=stem_res.output_path,
            loop_enabled=True,
        ),
        ctx=ctx,
    )
    assert imp_res.created is True

    bus_res = await dispatch(EnsureMusicBusRequest(project_root=tmp_path), ctx=ctx)
    assert bus_res.bus_name == "Music"

    wire_res = await dispatch(
        WireGodotProjectRequest(project_root=tmp_path, track_id="cave"),
        ctx=ctx,
    )
    assert wire_res.audio_manager_written is True

    rules_res = await dispatch(
        ExportAgentRulesRequest(project_root=tmp_path, filename="AGENTS.md"),
        ctx=ctx,
    )
    assert rules_res.written is True


def test_dispatch_sync_outside_and_inside_event_loop(tmp_path: Path) -> None:
    ctx, _, _ = _make_fake_ctx()
    req = EnsureMusicBusRequest(project_root=tmp_path)
    res = dispatch_sync(req, ctx=ctx)
    assert res.bus_name == "Music"

    async def _inside_loop() -> None:
        with pytest.raises(RuntimeError, match="running asyncio event loop"):
            dispatch_sync(req, ctx=ctx)

    asyncio.run(_inside_loop())


def test_audio_format_enum_usage_check() -> None:
    assert AudioFormat.WAV.value == "wav"


def test_mp3_detection_and_empty_payload() -> None:
    from ai_audio_pipeline.audio_fx import decode_mp3_to_wav_bytes, is_mp3_bytes

    assert is_mp3_bytes(b"ID3\x03\x00") is True
    assert is_mp3_bytes(b"\xff\xfb\x90\x00") is True
    assert is_mp3_bytes(b"RIFF\x00\x00\x00\x00WAVE") is False
    assert is_mp3_bytes(b"CORRUPT") is False

    with pytest.raises(BackendResponseError, match="empty MP3"):
        decode_mp3_to_wav_bytes(b"")


@pytest.mark.usefixtures("require_ffmpeg")
@pytest.mark.parametrize(
    ("model", "payload_format", "expected_rate"),
    [("lyria-3.5", "mp3", 44100), ("lyria-4", "mp3", 48000), ("lyria-4", "wav", 48000)],
)
async def test_generate_music_decodes_backend_audio_to_wav(
    tmp_path: Path,
    model: Literal["lyria-3.5", "lyria-4"],
    payload_format: str,
    expected_rate: int,
) -> None:
    from ai_audio_pipeline.audio_fx import is_mp3_bytes
    from ai_audio_pipeline.wav_utils import pcm_to_wav_bytes

    payload = pcm_to_wav_bytes(b"\x00\x00" * 44100, sample_rate=44100, channels=1, sample_width=2)
    if payload_format == "mp3":
        src_wav = tmp_path / "src.wav"
        src_mp3 = tmp_path / "src.mp3"
        src_wav.write_bytes(payload)
        rc, _out, err = SubprocessFFmpegRunner().run(
            ["ffmpeg", "-loglevel", "error", "-y", "-i", str(src_wav), str(src_mp3)],
            timeout_seconds=15.0,
        )
        assert rc == 0, err
        payload = src_mp3.read_bytes()
        assert is_mp3_bytes(payload)

    class AudioReturningBackend(FakeLyriaBackend):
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
            _ = (model, prompt, audio_format, duration_seconds, image_paths, timeout_seconds)
            return payload

    ctx = PipelineContext(
        backend=AudioReturningBackend(),
        mood_extractor=FakeMoodExtractor(),
        live_player=NullLiveAudioPlayer(),
        ffmpeg_runner=SubprocessFFmpegRunner(),
        timeout_seconds=30.0,
    )
    project_root = tmp_path / "godot_proj"
    project_root.mkdir()
    res = await dispatch(
        GenerateMusicRequest(
            project_root=project_root,
            prompt="ambient",
            name="decoded",
            kind="bgm",
            model=model,
            audio_format="wav",
            duration_seconds=1.0,
        ),
        ctx=ctx,
    )
    assert res.output_path.is_file()
    assert res.sample_rate == expected_rate
    assert res.frame_count == expected_rate
    meta = inspect_wav(res.output_path)
    assert meta.sample_rate == expected_rate
    assert meta.channels == 2
    assert meta.sample_width == 2
