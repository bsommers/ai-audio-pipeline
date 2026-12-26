"""Core orchestration pipeline for Lyria music generation, stem export, and sync."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ai_audio_pipeline.audio_fx import (
    SubprocessFFmpegRunner,
    crossfade_wav_loop,
    decode_audio_to_pcm_bytes,
    decode_mp3_to_wav_bytes,
    is_mp3_bytes,
    validate_crossfade_ms,
)
from ai_audio_pipeline.backends import (
    FakeLyriaBackend,
    FakeMoodExtractor,
    FFmpegRunner,
    GoogleGenAILyriaBackend,
    GoogleGenAIMoodExtractor,
    LiveAudioPlayer,
    LyriaBackend,
    MoodExtractor,
    NullLiveAudioPlayer,
)
from ai_audio_pipeline.errors import (
    AudioPlaybackUnavailableError,
    BackendResponseError,
    BackendUnavailableError,
    ValidationError,
)
from ai_audio_pipeline.godot import configure_godot_import, wire_godot_project
from ai_audio_pipeline.models import (
    AudioFormat,
    CrossfadeLoopRequest,
    CrossfadeLoopResult,
    ExportStemSetRequest,
    ExportStemSetResult,
    GenerateMusicRequest,
    GenerateMusicResult,
    GodotImportRequest,
    LoopKind,
    MusicModel,
    StemLayer,
    StemSyncReport,
    StreamRealtimeRequest,
    StreamRealtimeResult,
    VerifyStemSyncRequest,
    WavMetadata,
    WireGodotProjectRequest,
    WireGodotProjectResult,
)
from ai_audio_pipeline.paths import (
    atomic_write_bytes,
    file_lock,
    resolve_audio_output_path,
    resolve_project_path,
    validate_identifier,
    validate_image_paths,
)
from ai_audio_pipeline.wav_utils import (
    inspect_wav_bytes,
    normalize_wav_frames,
    pcm_to_wav_bytes,
    verify_stem_sync,
)

_REALTIME_SAMPLE_RATE = 48000
_REALTIME_CHANNELS = 2
_REALTIME_SAMPLE_WIDTH = 2
_MAX_MOOD_CHARS = 256


def _sanitize_mood_descriptor(text: str) -> str:
    """Strip control chars/newlines and cap mood descriptor length."""
    cleaned = " ".join("".join(ch if ord(ch) >= 0x20 else " " for ch in text).split())
    return cleaned[:_MAX_MOOD_CHARS].strip()


@dataclass(frozen=True)
class StemLayerSpec:
    """Isolation prompt suffix and mute flags for a realtime stem pass."""

    prompt_suffix: str
    mute_drums: bool
    mute_bass: bool


STEM_LAYER_SPECS: dict[StemLayer, StemLayerSpec] = {
    StemLayer.DRUMS: StemLayerSpec(
        prompt_suffix="percussion and drum groove only, isolated drums",
        mute_drums=False,
        mute_bass=True,
    ),
    StemLayer.BASS: StemLayerSpec(
        prompt_suffix="isolated bassline only, no melody, no drums",
        mute_drums=True,
        mute_bass=False,
    ),
    StemLayer.MELODY: StemLayerSpec(
        prompt_suffix="lead melody and harmonic chords only, atmospheric",
        mute_drums=True,
        mute_bass=True,
    ),
    StemLayer.AMBIENT: StemLayerSpec(
        prompt_suffix="atmospheric ambient pad and texture only, no drums, no bass",
        mute_drums=True,
        mute_bass=True,
    ),
}


@dataclass
class PipelineContext:
    """Dependency bundle injected into pipeline operations."""

    backend: LyriaBackend
    mood_extractor: MoodExtractor | None
    live_player: LiveAudioPlayer
    ffmpeg_runner: FFmpegRunner
    timeout_seconds: float = 60.0


def default_context(fake: bool | None = None) -> PipelineContext:
    """Build default PipelineContext using fake or Google GenAI backends."""
    if fake is not None:
        use_fake = fake
    else:
        raw_mode = os.environ.get("AI_AUDIO_BACKEND", "").strip().lower()
        if raw_mode not in ("", "fake", "live"):
            raise ValidationError(
                f"Invalid AI_AUDIO_BACKEND='{raw_mode}': expected 'fake', 'live', or unset",
                field="AI_AUDIO_BACKEND",
            )
        use_fake = raw_mode == "fake"
    if use_fake:
        return PipelineContext(
            backend=FakeLyriaBackend(),
            mood_extractor=FakeMoodExtractor(),
            live_player=NullLiveAudioPlayer(),
            ffmpeg_runner=SubprocessFFmpegRunner(),
        )
    return PipelineContext(
        backend=GoogleGenAILyriaBackend(),
        mood_extractor=GoogleGenAIMoodExtractor(),
        live_player=NullLiveAudioPlayer(),
        ffmpeg_runner=SubprocessFFmpegRunner(),
    )


def validate_music_routing(req: GenerateMusicRequest) -> None:
    """Enforce Spec section 3 model/format/kind/duration/crossfade routing rules."""
    if req.model == MusicModel.LYRIA_3_5.value:
        if req.audio_format != AudioFormat.WAV.value:
            raise ValidationError(
                f"{req.model} requires audio_format='wav', got '{req.audio_format}'",
                field="audio_format",
            )
        if req.kind not in (LoopKind.BGM.value, LoopKind.STINGER.value):
            raise ValidationError(
                f"{req.model} requires kind in ('bgm', 'stinger'), got '{req.kind}'",
                field="kind",
            )
    elif req.model == MusicModel.LYRIA_3_CLIP.value:
        if req.audio_format != AudioFormat.MP3.value:
            raise ValidationError(
                f"{req.model} requires audio_format='mp3', got '{req.audio_format}'",
                field="audio_format",
            )
        if req.kind != LoopKind.LOOP.value:
            raise ValidationError(
                f"{req.model} requires kind='loop', got '{req.kind}'",
                field="kind",
            )
        if req.duration_seconds > 30.0:
            raise ValidationError(
                f"{req.model} requires duration_seconds <= 30.0, got {req.duration_seconds}",
                field="duration_seconds",
            )
    elif req.model == MusicModel.LYRIA_4.value:
        if req.audio_format not in (AudioFormat.WAV.value, AudioFormat.MP3.value):
            raise ValidationError(
                f"{req.model} requires audio_format in ('wav', 'mp3'), got '{req.audio_format}'",
                field="audio_format",
            )
        if req.kind not in (LoopKind.BGM.value, LoopKind.LOOP.value, LoopKind.STINGER.value):
            raise ValidationError(
                f"{req.model} requires kind in ('bgm', 'loop', 'stinger'), got '{req.kind}'",
                field="kind",
            )
        if req.duration_seconds > 300.0:
            raise ValidationError(
                f"{req.model} requires duration_seconds <= 300.0, got {req.duration_seconds}",
                field="duration_seconds",
            )
    else:  # pragma: no cover
        raise ValidationError(f"Unsupported model: {req.model}", field="model")

    if req.crossfade_ms > 0 and req.audio_format != AudioFormat.WAV.value:
        raise ValidationError(
            "crossfade_ms > 0 is only supported for audio_format='wav'",
            field="crossfade_ms",
        )
    validate_crossfade_ms(req.crossfade_ms, req.duration_seconds)


def _ensure_can_write(path: Path, overwrite: bool) -> None:
    """Refuse to overwrite an existing artifact or dangling symlink unless overwrite=True."""
    if (path.exists() or path.is_symlink()) and not overwrite:
        raise ValidationError(
            f"Target file already exists and overwrite is False: {path}",
            field="overwrite",
            details={"output_path": str(path)},
        )


def _request_duration(duration_seconds: float, crossfade_ms: int) -> float:
    """Add crossfade overlap margin to requested backend generation duration."""
    return duration_seconds + (crossfade_ms / 1000.0 if crossfade_ms > 0 else 0.0)


def _process_wav_bytes(
    wav_bytes: bytes,
    crossfade_ms: int,
    target_duration_seconds: float,
    output_path: Path,
    runner: FFmpegRunner,
    timeout_seconds: float,
) -> tuple[bytes, WavMetadata]:
    """Validate WAV bytes and apply optional FFmpeg loop crossfade in a temp directory."""
    meta = inspect_wav_bytes(wav_bytes, output_path)
    if crossfade_ms == 0:
        return wav_bytes, meta

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_dir_path = Path(tmp_dir)
        tmp_in = tmp_dir_path / "raw.wav"
        tmp_out = tmp_dir_path / "crossfaded.wav"
        tmp_in.write_bytes(wav_bytes)
        crossfade_wav_loop(
            tmp_in,
            tmp_out,
            crossfade_ms,
            target_duration_seconds=target_duration_seconds,
            runner=runner,
            timeout_seconds=timeout_seconds,
        )
        final_bytes = tmp_out.read_bytes()

    final_meta = inspect_wav_bytes(final_bytes, output_path)
    return final_bytes, final_meta


async def generate_music(req: GenerateMusicRequest, ctx: PipelineContext) -> GenerateMusicResult:
    """Generate a single BGM, loop, or stinger track and optionally emit Godot .import."""
    clean_name = validate_identifier(req.name, "name")
    validate_music_routing(req)
    validated_images = validate_image_paths(req.project_root, req.image_paths)
    output_path, res_path = resolve_audio_output_path(
        req.project_root,
        LoopKind(req.kind),
        clean_name,
        req.audio_format,
    )
    _ensure_can_write(output_path, req.overwrite)

    backend_prompt = req.prompt
    backend_images = validated_images
    if req.model == MusicModel.LYRIA_4.value and validated_images:
        if ctx.mood_extractor is None:
            raise BackendUnavailableError(
                "MoodExtractor is required when image_paths are provided with lyria-4"
            )
        raw_mood = await ctx.mood_extractor.extract_mood(validated_images, ctx.timeout_seconds)
        clean_mood = _sanitize_mood_descriptor(raw_mood)
        if clean_mood:
            backend_prompt = f"{req.prompt}, {clean_mood}"
        backend_images = []

    raw_bytes = await ctx.backend.generate_music_bytes(
        model=req.model,
        prompt=backend_prompt,
        audio_format=req.audio_format,
        duration_seconds=_request_duration(req.duration_seconds, req.crossfade_ms),
        image_paths=backend_images,
        timeout_seconds=ctx.timeout_seconds,
    )

    if req.audio_format == AudioFormat.WAV.value:
        if req.model == MusicModel.LYRIA_4.value:
            pcm = decode_audio_to_pcm_bytes(
                raw_bytes,
                sample_rate=_REALTIME_SAMPLE_RATE,
                channels=_REALTIME_CHANNELS,
                runner=ctx.ffmpeg_runner,
                timeout_seconds=ctx.timeout_seconds,
            )
            raw_bytes = pcm_to_wav_bytes(
                pcm,
                sample_rate=_REALTIME_SAMPLE_RATE,
                channels=_REALTIME_CHANNELS,
                sample_width=_REALTIME_SAMPLE_WIDTH,
            )
        elif is_mp3_bytes(raw_bytes):
            raw_bytes = decode_mp3_to_wav_bytes(
                raw_bytes,
                runner=ctx.ffmpeg_runner,
                timeout_seconds=ctx.timeout_seconds,
            )
        final_bytes, wav_meta = _process_wav_bytes(
            raw_bytes,
            req.crossfade_ms,
            req.duration_seconds,
            output_path,
            ctx.ffmpeg_runner,
            ctx.timeout_seconds,
        )
        sample_rate: int | None = wav_meta.sample_rate
        frame_count: int | None = wav_meta.frame_count
        duration_seconds = wav_meta.duration_seconds
    else:
        if not raw_bytes or not is_mp3_bytes(raw_bytes):
            raise BackendResponseError("Backend returned empty or invalid MP3 payload")
        final_bytes = raw_bytes
        sample_rate = None
        frame_count = None
        duration_seconds = req.duration_seconds

    atomic_write_bytes(output_path, final_bytes, overwrite=req.overwrite)

    import_file: Path | None = None
    if req.configure_godot_import:
        imp_res = configure_godot_import(
            GodotImportRequest(
                project_root=req.project_root,
                audio_path=output_path,
                loop_enabled=(req.kind != LoopKind.STINGER.value),
            )
        )
        import_file = imp_res.import_path

    return GenerateMusicResult(
        output_path=output_path,
        res_path=res_path,
        model=req.model,
        audio_format=req.audio_format,
        sample_rate=sample_rate,
        frame_count=frame_count,
        duration_seconds=duration_seconds,
        crossfade_ms=req.crossfade_ms,
        import_file=import_file,
        image_count=len(validated_images),
    )


async def stream_realtime_music(
    req: StreamRealtimeRequest,
    ctx: PipelineContext,
) -> StreamRealtimeResult:
    """Stream a single 48 kHz stereo realtime stem WAV and optionally emit Godot .import."""
    clean_track_id = validate_identifier(req.track_id, "track_id")
    validate_crossfade_ms(req.crossfade_ms, req.duration_seconds)
    output_path, res_path = resolve_audio_output_path(
        req.project_root,
        LoopKind.STEM,
        clean_track_id,
        AudioFormat.WAV,
        layer=req.layer,
    )
    _ensure_can_write(output_path, req.overwrite)
    if req.play_live and isinstance(ctx.live_player, NullLiveAudioPlayer):
        raise AudioPlaybackUnavailableError(
            "No live audio playback device configured; pass play_live=False to export offline"
        )

    pcm = await ctx.backend.stream_realtime_pcm(
        model=MusicModel.LYRIA_4.value,
        prompt=req.prompt,
        bpm=req.bpm,
        duration_seconds=_request_duration(req.duration_seconds, req.crossfade_ms),
        mute_drums=req.mute_drums,
        mute_bass=req.mute_bass,
        timeout_seconds=ctx.timeout_seconds,
    )
    wav_bytes = pcm_to_wav_bytes(
        pcm,
        sample_rate=_REALTIME_SAMPLE_RATE,
        channels=_REALTIME_CHANNELS,
        sample_width=_REALTIME_SAMPLE_WIDTH,
    )
    if req.play_live:
        ctx.live_player.play_pcm(
            pcm,
            _REALTIME_SAMPLE_RATE,
            _REALTIME_CHANNELS,
            _REALTIME_SAMPLE_WIDTH,
        )

    final_bytes, wav_meta = _process_wav_bytes(
        wav_bytes,
        req.crossfade_ms,
        req.duration_seconds,
        output_path,
        ctx.ffmpeg_runner,
        ctx.timeout_seconds,
    )
    atomic_write_bytes(output_path, final_bytes, overwrite=req.overwrite)

    import_file: Path | None = None
    if req.configure_godot_import:
        imp_res = configure_godot_import(
            GodotImportRequest(
                project_root=req.project_root,
                audio_path=output_path,
                loop_enabled=True,
            )
        )
        import_file = imp_res.import_path

    return StreamRealtimeResult(
        output_path=output_path,
        res_path=res_path,
        track_id=clean_track_id,
        layer=req.layer,
        bpm=req.bpm,
        wav=wav_meta,
        crossfade_ms=req.crossfade_ms,
        import_file=import_file,
    )


async def export_stem_set(req: ExportStemSetRequest, ctx: PipelineContext) -> ExportStemSetResult:
    """Export frame-locked interactive stems atomically via temp staging + sync verification."""
    clean_track_id = validate_identifier(req.track_id, "track_id")
    if not req.layers:
        raise ValidationError("layers must not be empty", field="layers")
    if len(set(req.layers)) != len(req.layers):
        raise ValidationError("layers must be unique", field="layers")

    validate_crossfade_ms(req.crossfade_ms, req.duration_seconds)
    validated_images = validate_image_paths(req.project_root, req.image_paths)

    target_paths: dict[StemLayer, tuple[Path, str]] = {}
    for layer in req.layers:
        out_path, res_path = resolve_audio_output_path(
            req.project_root,
            LoopKind.STEM,
            clean_track_id,
            AudioFormat.WAV,
            layer=layer,
        )
        _ensure_can_write(out_path, req.overwrite)
        target_paths[layer] = (out_path, res_path)

    if req.play_live and isinstance(ctx.live_player, NullLiveAudioPlayer):
        raise AudioPlaybackUnavailableError(
            "No live audio playback device configured; pass play_live=False to export offline"
        )

    mood_descriptor: str | None = None
    if validated_images:
        if ctx.mood_extractor is None:
            raise BackendUnavailableError(
                "MoodExtractor is required when image_paths are provided"
            )
        raw_mood = await ctx.mood_extractor.extract_mood(
            validated_images,
            ctx.timeout_seconds,
        )
        mood_descriptor = _sanitize_mood_descriptor(raw_mood) or None

    request_duration = _request_duration(req.duration_seconds, req.crossfade_ms)
    target_frames = round(req.duration_seconds * _REALTIME_SAMPLE_RATE)
    staged_bytes: dict[StemLayer, bytes] = {}
    staged_pcms: dict[StemLayer, bytes] = {}

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_dir_path = Path(tmp_dir)
        staged_paths: dict[str, Path] = {}

        for layer in req.layers:
            spec = STEM_LAYER_SPECS[layer]
            base_prompt = (
                f"{req.style_prompt}, {mood_descriptor}" if mood_descriptor else req.style_prompt
            )
            layer_prompt = f"{base_prompt}, {spec.prompt_suffix}"

            pcm = await ctx.backend.stream_realtime_pcm(
                model=MusicModel.LYRIA_4.value,
                prompt=layer_prompt,
                bpm=req.bpm,
                duration_seconds=request_duration,
                mute_drums=spec.mute_drums,
                mute_bass=spec.mute_bass,
                timeout_seconds=ctx.timeout_seconds,
            )
            wav_bytes = pcm_to_wav_bytes(
                pcm,
                sample_rate=_REALTIME_SAMPLE_RATE,
                channels=_REALTIME_CHANNELS,
                sample_width=_REALTIME_SAMPLE_WIDTH,
            )
            if req.play_live:
                staged_pcms[layer] = pcm

            out_path = target_paths[layer][0]
            processed_bytes, _ = _process_wav_bytes(
                wav_bytes,
                req.crossfade_ms,
                req.duration_seconds,
                out_path,
                ctx.ffmpeg_runner,
                ctx.timeout_seconds,
            )
            if req.normalize_frames:
                processed_bytes = normalize_wav_frames(
                    processed_bytes,
                    target_frames=target_frames,
                    expected_sample_rate=_REALTIME_SAMPLE_RATE,
                    expected_channels=_REALTIME_CHANNELS,
                    expected_sample_width=_REALTIME_SAMPLE_WIDTH,
                )

            staged_file = tmp_dir_path / f"{clean_track_id}_{layer.value}.wav"
            staged_file.write_bytes(processed_bytes)
            staged_bytes[layer] = processed_bytes
            staged_paths[layer.value] = staged_file

        verify_stem_sync(
            staged_paths,
            expected_sample_rate=_REALTIME_SAMPLE_RATE,
            expected_duration_seconds=req.duration_seconds,
            raise_on_mismatch=True,
        )

    if req.play_live:
        for layer in req.layers:
            ctx.live_player.play_pcm(
                staged_pcms[layer],
                _REALTIME_SAMPLE_RATE,
                _REALTIME_CHANNELS,
                _REALTIME_SAMPLE_WIDTH,
            )

    stems_dir = next(iter(target_paths.values()))[0].parent
    lock_path = stems_dir / f".{clean_track_id}.lock"
    final_stem_paths = {layer.value: target_paths[layer][0] for layer in req.layers}
    with file_lock(lock_path):
        backups: dict[Path, bytes | None] = {}
        for layer in req.layers:
            dest = target_paths[layer][0]
            _ensure_can_write(dest, req.overwrite)
            backups[dest] = dest.read_bytes() if dest.exists() else None
        try:
            for layer in req.layers:
                atomic_write_bytes(
                    target_paths[layer][0],
                    staged_bytes[layer],
                    overwrite=req.overwrite,
                )
            sync_report = verify_stem_sync(
                final_stem_paths,
                expected_sample_rate=_REALTIME_SAMPLE_RATE,
                expected_duration_seconds=req.duration_seconds,
                raise_on_mismatch=True,
            )
        except Exception:
            for dest, prev in backups.items():
                if prev is None:
                    dest.unlink(missing_ok=True)
                else:
                    atomic_write_bytes(dest, prev, overwrite=True)
            raise

    godot_wiring: WireGodotProjectResult | None = None
    import_paths: set[Path] = set()
    if req.wire_godot:
        godot_wiring = wire_godot_project(
            WireGodotProjectRequest(
                project_root=req.project_root,
                track_id=clean_track_id,
                audio_paths=[target_paths[layer][0] for layer in req.layers],
            )
        )
        import_paths = {imp.import_path for imp in godot_wiring.import_results}

    stems: dict[StemLayer, StreamRealtimeResult] = {}
    for layer in req.layers:
        out_path, res_path = target_paths[layer]
        candidate_import = Path(f"{out_path}.import")
        stems[layer] = StreamRealtimeResult(
            output_path=out_path,
            res_path=res_path,
            track_id=clean_track_id,
            layer=layer,
            bpm=req.bpm,
            wav=sync_report.stems[layer.value],
            crossfade_ms=req.crossfade_ms,
            import_file=candidate_import if candidate_import in import_paths else None,
        )

    return ExportStemSetResult(
        track_id=clean_track_id,
        bpm=req.bpm,
        duration_seconds=req.duration_seconds,
        stems=stems,
        sync_report=sync_report,
        mood_descriptor=mood_descriptor,
        godot_wiring=godot_wiring,
    )


def verify_stem_sync_cmd(req: VerifyStemSyncRequest) -> StemSyncReport:
    """Resolve stem layer paths inside project_root and verify sample-accurate alignment."""
    clean_track_id = validate_identifier(req.track_id, "track_id")
    if not req.layers:
        raise ValidationError("layers must not be empty", field="layers")
    if len(set(req.layers)) != len(req.layers):
        raise ValidationError("layers must be unique", field="layers")

    stem_paths: dict[str, Path] = {}
    for layer in req.layers:
        out_path, _ = resolve_audio_output_path(
            req.project_root,
            LoopKind.STEM,
            clean_track_id,
            AudioFormat.WAV,
            layer=layer,
        )
        stem_paths[layer.value] = out_path

    return verify_stem_sync(
        stem_paths,
        expected_sample_rate=req.expected_sample_rate,
        expected_duration_seconds=req.expected_duration_seconds,
        raise_on_mismatch=True,
    )


def crossfade_loop_cmd(req: CrossfadeLoopRequest, ctx: PipelineContext) -> CrossfadeLoopResult:
    """Confine input/output paths within project_root and crossfade loop boundaries."""
    resolved_input = resolve_project_path(req.project_root, req.input_path, must_exist=True)
    if not resolved_input.is_file():
        raise ValidationError(
            f"Input path is not a regular file: {req.input_path}",
            field="input_path",
        )
    resolved_output = resolve_project_path(req.project_root, req.output_path)
    _ensure_can_write(resolved_output, req.overwrite)

    wav_meta = crossfade_wav_loop(
        resolved_input,
        resolved_output,
        req.crossfade_ms,
        target_duration_seconds=req.target_duration_seconds,
        runner=ctx.ffmpeg_runner,
        timeout_seconds=ctx.timeout_seconds,
    )
    return CrossfadeLoopResult(
        output_path=resolved_output,
        wav=wav_meta,
        crossfade_ms=req.crossfade_ms,
    )
