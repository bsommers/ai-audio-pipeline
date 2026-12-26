"""Pydantic contracts and domain enums for ai-audio-pipeline."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _require_non_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be empty or whitespace-only")
    return value


class MusicModel(StrEnum):
    LYRIA_3_5 = "lyria-3.5"
    LYRIA_3_CLIP = "lyria-3-clip-preview"
    LYRIA_4 = "lyria-4"
    LYRIA_REALTIME = "models/lyria-realtime-exp"  # deprecated legacy alias for lyria-4


class AudioFormat(StrEnum):
    WAV = "wav"
    MP3 = "mp3"


class StemLayer(StrEnum):
    DRUMS = "drums"
    BASS = "bass"
    MELODY = "melody"
    AMBIENT = "ambient"


class LoopKind(StrEnum):
    BGM = "bgm"
    LOOP = "loop"
    STEM = "stem"
    STINGER = "stinger"


class CommandName(StrEnum):
    GENERATE_MUSIC = "generate_music"
    STREAM_REALTIME_MUSIC = "stream_realtime_music"
    EXPORT_STEM_SET = "export_stem_set"
    VERIFY_STEM_SYNC = "verify_stem_sync"
    CROSSFADE_LOOP = "crossfade_loop"
    CONFIGURE_GODOT_IMPORT = "configure_godot_import"
    ENSURE_MUSIC_BUS = "ensure_music_bus"
    WIRE_GODOT_PROJECT = "wire_godot_project"
    EXPORT_AGENT_RULES = "export_agent_rules"


class WavMetadata(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: Path
    sample_rate: int
    channels: int
    sample_width: int
    frame_count: int
    duration_seconds: float


class GenerateMusicRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    project_root: Path
    prompt: str = Field(min_length=1, max_length=4000)
    name: str
    kind: Literal["bgm", "loop", "stinger"] = "bgm"
    model: Literal["lyria-3.5", "lyria-3-clip-preview", "lyria-4"] = "lyria-3.5"
    audio_format: Literal["wav", "mp3"] = "wav"
    duration_seconds: float = Field(default=30.0, ge=1.0, le=300.0)
    image_paths: list[Path] = Field(default_factory=list, max_length=10)
    crossfade_ms: int = Field(default=0, ge=0, le=5000)
    configure_godot_import: bool = True
    overwrite: bool = False

    @field_validator("prompt")
    @classmethod
    def _prompt_not_blank(cls, value: str) -> str:
        return _require_non_blank(value)


class GenerateMusicResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    output_path: Path
    res_path: str
    model: str
    audio_format: str
    sample_rate: int | None
    frame_count: int | None
    duration_seconds: float
    crossfade_ms: int
    import_file: Path | None
    image_count: int


class StreamRealtimeRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    project_root: Path
    track_id: str
    layer: StemLayer
    prompt: str = Field(min_length=1, max_length=4000)
    bpm: int = Field(ge=40, le=240)
    duration_seconds: float = Field(default=30.0, ge=1.0, le=300.0)
    mute_drums: bool = False
    mute_bass: bool = False
    play_live: bool = False
    crossfade_ms: int = Field(default=0, ge=0, le=5000)
    configure_godot_import: bool = True
    overwrite: bool = False

    @field_validator("prompt")
    @classmethod
    def _stem_prompt_not_blank(cls, value: str) -> str:
        return _require_non_blank(value)


class StreamRealtimeResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    output_path: Path
    res_path: str
    track_id: str
    layer: StemLayer
    bpm: int
    wav: WavMetadata
    crossfade_ms: int
    import_file: Path | None


class ExportStemSetRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    project_root: Path
    track_id: str
    style_prompt: str = Field(min_length=1, max_length=3500)
    bpm: int = Field(ge=40, le=240)
    duration_seconds: float = Field(default=30.0, ge=1.0, le=300.0)
    layers: tuple[StemLayer, ...] = (StemLayer.DRUMS, StemLayer.BASS, StemLayer.MELODY)
    image_paths: list[Path] = Field(default_factory=list, max_length=10)
    play_live: bool = False
    crossfade_ms: int = Field(default=0, ge=0, le=5000)
    normalize_frames: bool = True
    wire_godot: bool = True
    overwrite: bool = False

    @field_validator("style_prompt")
    @classmethod
    def _style_prompt_not_blank(cls, value: str) -> str:
        return _require_non_blank(value)


class StemSyncReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    in_sync: bool
    expected_sample_rate: int
    expected_frame_count: int
    stems: dict[str, WavMetadata]
    mismatches: list[str]


class VerifyStemSyncRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    project_root: Path
    track_id: str
    expected_duration_seconds: float | None = Field(default=None, ge=1.0, le=300.0)
    expected_sample_rate: int = Field(default=48000, gt=0, le=384000)
    layers: tuple[StemLayer, ...] = (StemLayer.DRUMS, StemLayer.BASS, StemLayer.MELODY)


class CrossfadeLoopRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    project_root: Path
    input_path: Path
    output_path: Path
    crossfade_ms: int = Field(ge=10, le=5000)
    target_duration_seconds: float | None = Field(default=None, ge=0.5, le=300.0)
    overwrite: bool = False


class CrossfadeLoopResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    output_path: Path
    wav: WavMetadata
    crossfade_ms: int


class GodotImportRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    project_root: Path
    audio_path: Path
    loop_enabled: bool


class GodotImportResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    import_path: Path
    loop_enabled: bool
    created: bool
    preserved_uid: str | None


class EnsureMusicBusRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    project_root: Path
    bus_name: str = "Music"


class EnsureMusicBusResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    bus_layout_path: Path
    bus_name: str
    bus_index: int
    created_file: bool
    added_bus: bool


class WireGodotProjectRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    project_root: Path
    track_id: str | None = None
    audio_paths: list[Path] = Field(default_factory=list, max_length=256)
    register_autoload: bool = False
    overwrite_manager: bool = False


class WireGodotProjectResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    bus_result: EnsureMusicBusResult
    audio_manager_path: Path
    audio_manager_written: bool
    import_results: list[GodotImportResult]
    autoload_registered: bool


class ExportAgentRulesRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    project_root: Path
    filename: Literal["AGENTS.md", "CLAUDE.md", ".cursorrules"] = "AGENTS.md"
    overwrite: bool = False


class ExportAgentRulesResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    output_path: Path
    written: bool


class ExportStemSetResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    track_id: str
    bpm: int
    duration_seconds: float
    stems: dict[StemLayer, StreamRealtimeResult]
    sync_report: StemSyncReport
    mood_descriptor: str | None
    godot_wiring: WireGodotProjectResult | None


ExportStemSetResult.model_rebuild()

CommandRequest = (
    GenerateMusicRequest
    | StreamRealtimeRequest
    | ExportStemSetRequest
    | VerifyStemSyncRequest
    | CrossfadeLoopRequest
    | GodotImportRequest
    | EnsureMusicBusRequest
    | WireGodotProjectRequest
    | ExportAgentRulesRequest
)

CommandResult = (
    GenerateMusicResult
    | StreamRealtimeResult
    | ExportStemSetResult
    | StemSyncReport
    | CrossfadeLoopResult
    | GodotImportResult
    | EnsureMusicBusResult
    | WireGodotProjectResult
    | ExportAgentRulesResult
)
