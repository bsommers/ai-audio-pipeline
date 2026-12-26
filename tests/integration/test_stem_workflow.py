"""Integration tests for multi-pass stem export, sync verification, and Godot wiring (TC-04)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ai_audio_pipeline import (
    BackendResponseError,
    BackendUnavailableError,
    ExportStemSetRequest,
    PipelineContext,
    StemLayer,
    StemSyncError,
    ValidationError,
    VerifyStemSyncRequest,
    dispatch,
)
from ai_audio_pipeline.audio_fx import SubprocessFFmpegRunner
from ai_audio_pipeline.backends.fake import FakeLyriaBackend
from ai_audio_pipeline.backends.mood import FakeMoodExtractor
from ai_audio_pipeline.backends.playback import NullLiveAudioPlayer
from ai_audio_pipeline.core.pipeline import STEM_LAYER_SPECS
from ai_audio_pipeline.wav_utils import inspect_wav


def _write_png(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    return path


def _make_ctx(
    *,
    backend: FakeLyriaBackend | None = None,
    mood_extractor: FakeMoodExtractor | None = None,
) -> tuple[PipelineContext, FakeLyriaBackend]:
    active_backend = backend if backend is not None else FakeLyriaBackend()
    ctx = PipelineContext(
        backend=active_backend,
        mood_extractor=mood_extractor,
        live_player=NullLiveAudioPlayer(),
        ffmpeg_runner=SubprocessFFmpegRunner(),
        timeout_seconds=60.0,
    )
    return ctx, active_backend


@pytest.mark.parametrize("fade_ms", [0, 100])
async def test_tc04_export_stem_set_cyber_chase_30s_with_godot_wiring(
    tmp_path: Path, fade_ms: int, request: pytest.FixtureRequest,
) -> None:
    if fade_ms:
        request.getfixturevalue("require_ffmpeg")
    _write_png(tmp_path / "assets/art/cyber_alley.png")
    mood_extractor = FakeMoodExtractor()
    ctx, backend = _make_ctx(mood_extractor=mood_extractor)

    req = ExportStemSetRequest(
        project_root=tmp_path,
        track_id="cyber_chase",
        style_prompt="high energy cyberpunk synthwave",
        bpm=125,
        duration_seconds=30.0,
        layers=(StemLayer.DRUMS, StemLayer.BASS, StemLayer.MELODY),
        image_paths=[Path("assets/art/cyber_alley.png")],
        play_live=False,
        crossfade_ms=fade_ms,
        normalize_frames=True,
        wire_godot=True,
    )
    res = await dispatch(req, ctx=ctx)

    assert res.track_id == "cyber_chase"
    assert res.bpm == 125
    assert res.duration_seconds == pytest.approx(30.0)
    assert res.mood_descriptor is not None
    assert "cyber" in res.mood_descriptor
    assert mood_extractor.call_count == 1

    assert backend.call_count == 3
    for idx, layer in enumerate((StemLayer.DRUMS, StemLayer.BASS, StemLayer.MELODY)):
        spec = STEM_LAYER_SPECS[layer]
        call = backend.calls[idx]
        assert call["bpm"] == 125
        assert call["duration_seconds"] == pytest.approx(30 + fade_ms / 1000)
        assert call["mute_drums"] is spec.mute_drums
        assert call["mute_bass"] is spec.mute_bass
        expected_prompt = (
            f"high energy cyberpunk synthwave, {res.mood_descriptor}, {spec.prompt_suffix}"
        )
        assert call["prompt"] == expected_prompt

        stem_res = res.stems[layer]
        expected_path = (
            tmp_path.resolve() / f"assets/audio/stems/cyber_chase/cyber_chase_{layer.value}.wav"
        )
        assert stem_res.output_path == expected_path
        expected_res = f"res://assets/audio/stems/cyber_chase/cyber_chase_{layer.value}.wav"
        assert stem_res.res_path == expected_res
        assert stem_res.wav.sample_rate == 48000
        assert stem_res.wav.frame_count == 1_440_000
        assert stem_res.import_file == Path(f"{expected_path}.import")
        assert expected_path.is_file()
        assert inspect_wav(expected_path).frame_count == 1_440_000
        assert "edit/loop_mode=1" in Path(f"{expected_path}.import").read_text(encoding="utf-8")

    assert res.sync_report.in_sync is True
    assert res.sync_report.expected_sample_rate == 48000
    assert res.sync_report.expected_frame_count == 1_440_000

    assert res.godot_wiring is not None
    assert res.godot_wiring.bus_result.bus_name == "Music"
    assert (tmp_path / "default_bus_layout.tres").is_file()
    assert (tmp_path / "autoload/audio_manager.gd").is_file()
    assert len(res.godot_wiring.import_results) == 3

    verified = await dispatch(
        VerifyStemSyncRequest(
            project_root=tmp_path,
            track_id="cyber_chase",
            expected_duration_seconds=30.0,
        ),
        ctx=ctx,
    )
    assert verified.in_sync is True


async def test_export_stem_set_mid_batch_failure_leaves_zero_partial_files(
    tmp_path: Path,
) -> None:
    # Fault on second stem (index 1)
    ctx, _ = _make_ctx(
        backend=FakeLyriaBackend(faults={1: BackendResponseError("stream dropped")}),
        mood_extractor=FakeMoodExtractor(),
    )
    req = ExportStemSetRequest(
        project_root=tmp_path,
        track_id="aborted_chase",
        style_prompt="dark synth",
        bpm=120,
        duration_seconds=2.0,
        wire_godot=True,
    )
    with pytest.raises(BackendResponseError):
        await dispatch(req, ctx=ctx)

    stems_dir = tmp_path / "assets/audio/stems/aborted_chase"
    assert not stems_dir.exists()
    assert not (tmp_path / "default_bus_layout.tres").exists()
    assert not (tmp_path / "autoload/audio_manager.gd").exists()


async def test_export_stem_set_frame_drift_without_normalization_rolls_back(
    tmp_path: Path,
) -> None:
    ctx, _ = _make_ctx(
        backend=FakeLyriaBackend(faults={1: "frame_drift"}),
        mood_extractor=FakeMoodExtractor(),
    )
    req = ExportStemSetRequest(
        project_root=tmp_path,
        track_id="drift_chase",
        style_prompt="dark synth",
        bpm=120,
        duration_seconds=2.0,
        normalize_frames=False,
        wire_godot=True,
    )
    with pytest.raises(StemSyncError):
        await dispatch(req, ctx=ctx)

    assert not (tmp_path / "assets/audio/stems/drift_chase").exists()
    assert not (tmp_path / "default_bus_layout.tres").exists()


async def test_export_stem_set_requires_mood_extractor_when_images_present(
    tmp_path: Path,
) -> None:
    _write_png(tmp_path / "assets/art/concept.png")
    ctx, backend = _make_ctx(mood_extractor=None)
    req = ExportStemSetRequest(
        project_root=tmp_path,
        track_id="no_mood",
        style_prompt="ambient",
        bpm=100,
        duration_seconds=2.0,
        image_paths=[Path("assets/art/concept.png")],
    )
    with pytest.raises(BackendUnavailableError):
        await dispatch(req, ctx=ctx)
    assert backend.call_count == 0


async def test_export_stem_set_overwrite_and_no_godot_wiring(tmp_path: Path) -> None:
    ctx, backend = _make_ctx(mood_extractor=FakeMoodExtractor())
    req = ExportStemSetRequest(
        project_root=tmp_path,
        track_id="quiet_zone",
        style_prompt="minimal piano",
        bpm=85,
        duration_seconds=2.0,
        layers=(StemLayer.MELODY, StemLayer.AMBIENT),
        wire_godot=False,
        overwrite=False,
    )
    res = await dispatch(req, ctx=ctx)
    assert res.godot_wiring is None
    assert res.stems[StemLayer.MELODY].import_file is None
    assert res.stems[StemLayer.AMBIENT].import_file is None
    assert backend.call_count == 2

    with pytest.raises(ValidationError) as exc_info:
        await dispatch(req, ctx=ctx)
    assert exc_info.value.field == "overwrite"
    assert backend.call_count == 2
