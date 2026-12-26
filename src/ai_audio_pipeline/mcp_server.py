"""MCP stdio server exposing Google Lyria and Godot 4 audio pipeline tools."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError as PydanticValidationError

from ai_audio_pipeline.core.dispatcher import dispatch
from ai_audio_pipeline.core.pipeline import PipelineContext, default_context
from ai_audio_pipeline.errors import AudioPipelineError, redact_secrets
from ai_audio_pipeline.errors import ValidationError as PipelineValidationError
from ai_audio_pipeline.models import (
    CommandName,
    CommandRequest,
    CrossfadeLoopRequest,
    EnsureMusicBusRequest,
    ExportAgentRulesRequest,
    ExportStemSetRequest,
    GenerateMusicRequest,
    GodotImportRequest,
    StemLayer,
    StreamRealtimeRequest,
    VerifyStemSyncRequest,
    WireGodotProjectRequest,
)

MCP_TOOL_NAMES: set[str] = {c.value for c in CommandName}

_DEFAULT_STEM_LAYERS: tuple[StemLayer, ...] = (
    StemLayer.DRUMS,
    StemLayer.BASS,
    StemLayer.MELODY,
)


async def _execute_tool(
    ctx: PipelineContext | None,
    build_request: Callable[[], CommandRequest],
) -> dict[str, Any]:
    """Build a request, dispatch it, and return JSON-serializable output or structured error."""
    try:
        request = build_request()
        result = await dispatch(request, ctx)
        return result.model_dump(mode="json")
    except AudioPipelineError as exc:
        return {
            "error": {
                "code": exc.code,
                "message": redact_secrets(exc.message),
                "details": exc.details,
            }
        }
    except PydanticValidationError as exc:
        return {
            "error": {
                "code": PipelineValidationError.code,
                "message": redact_secrets(str(exc)),
                "details": {
                    "errors": exc.errors(include_url=False, include_input=False),
                },
            }
        }
    except Exception as exc:
        return {
            "error": {
                "code": AudioPipelineError.code,
                "message": redact_secrets(str(exc)),
                "details": {},
            }
        }


def create_mcp_server(ctx: PipelineContext | None = None) -> MCPServer:
    """Create and configure the MCPServer with all 9 audio pipeline tools."""
    server = MCPServer("google-lyria")

    @server.tool(name=CommandName.GENERATE_MUSIC.value, structured_output=True)
    async def generate_music(
        project_root: str,
        prompt: str,
        name: str,
        kind: Literal["bgm", "loop", "stinger"] = "bgm",
        model: Literal["lyria-3.5", "lyria-3-clip-preview", "lyria-4"] = "lyria-3.5",
        audio_format: Literal["wav", "mp3"] = "wav",
        duration_seconds: float = 30.0,
        image_paths: list[str] | None = None,
        crossfade_ms: int = 0,
        configure_godot_import: bool = True,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Generate a BGM, loop, or stinger track via Lyria 3.5, 3-clip-preview, or Lyria 4."""
        return await _execute_tool(
            ctx,
            lambda: GenerateMusicRequest(
                project_root=Path(project_root),
                prompt=prompt,
                name=name,
                kind=kind,
                model=model,
                audio_format=audio_format,
                duration_seconds=duration_seconds,
                image_paths=[Path(p) for p in image_paths] if image_paths else [],
                crossfade_ms=crossfade_ms,
                configure_godot_import=configure_godot_import,
                overwrite=overwrite,
            ),
        )

    @server.tool(name=CommandName.STREAM_REALTIME_MUSIC.value, structured_output=True)
    async def stream_realtime_music(
        project_root: str,
        track_id: str,
        layer: StemLayer,
        prompt: str,
        bpm: int,
        duration_seconds: float = 30.0,
        mute_drums: bool = False,
        mute_bass: bool = False,
        play_live: bool = False,
        crossfade_ms: int = 0,
        configure_godot_import: bool = True,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Generate a single 48 kHz stereo stem WAV via Lyria 4 (v1beta) or --fake."""
        return await _execute_tool(
            ctx,
            lambda: StreamRealtimeRequest(
                project_root=Path(project_root),
                track_id=track_id,
                layer=layer,
                prompt=prompt,
                bpm=bpm,
                duration_seconds=duration_seconds,
                mute_drums=mute_drums,
                mute_bass=mute_bass,
                play_live=play_live,
                crossfade_ms=crossfade_ms,
                configure_godot_import=configure_godot_import,
                overwrite=overwrite,
            ),
        )

    @server.tool(name=CommandName.EXPORT_STEM_SET.value, structured_output=True)
    async def export_stem_set(
        project_root: str,
        track_id: str,
        style_prompt: str,
        bpm: int,
        duration_seconds: float = 30.0,
        layers: list[StemLayer] | None = None,
        image_paths: list[str] | None = None,
        play_live: bool = False,
        crossfade_ms: int = 0,
        normalize_frames: bool = True,
        wire_godot: bool = True,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Export frame-locked stems via Lyria 4 (v1beta) and wire Godot 4."""
        return await _execute_tool(
            ctx,
            lambda: ExportStemSetRequest(
                project_root=Path(project_root),
                track_id=track_id,
                style_prompt=style_prompt,
                bpm=bpm,
                duration_seconds=duration_seconds,
                layers=tuple(layers) if layers is not None else _DEFAULT_STEM_LAYERS,
                image_paths=[Path(p) for p in image_paths] if image_paths else [],
                play_live=play_live,
                crossfade_ms=crossfade_ms,
                normalize_frames=normalize_frames,
                wire_godot=wire_godot,
                overwrite=overwrite,
            ),
        )

    @server.tool(name=CommandName.VERIFY_STEM_SYNC.value, structured_output=True)
    async def verify_stem_sync(
        project_root: str,
        track_id: str,
        expected_duration_seconds: float | None = None,
        expected_sample_rate: int = 48000,
        layers: list[StemLayer] | None = None,
    ) -> dict[str, Any]:
        """Verify sample-rate, format, and exact frame-count alignment across stem WAV files."""
        return await _execute_tool(
            ctx,
            lambda: VerifyStemSyncRequest(
                project_root=Path(project_root),
                track_id=track_id,
                expected_duration_seconds=expected_duration_seconds,
                expected_sample_rate=expected_sample_rate,
                layers=tuple(layers) if layers is not None else _DEFAULT_STEM_LAYERS,
            ),
        )

    @server.tool(name=CommandName.CROSSFADE_LOOP.value, structured_output=True)
    async def crossfade_loop(
        project_root: str,
        input_path: str,
        output_path: str,
        crossfade_ms: int,
        target_duration_seconds: float | None = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Apply an equal-power loop-boundary crossfade to a WAV file via FFmpeg."""
        return await _execute_tool(
            ctx,
            lambda: CrossfadeLoopRequest(
                project_root=Path(project_root),
                input_path=Path(input_path),
                output_path=Path(output_path),
                crossfade_ms=crossfade_ms,
                target_duration_seconds=target_duration_seconds,
                overwrite=overwrite,
            ),
        )

    @server.tool(name=CommandName.CONFIGURE_GODOT_IMPORT.value, structured_output=True)
    async def configure_godot_import(
        project_root: str,
        audio_path: str,
        loop_enabled: bool,
    ) -> dict[str, Any]:
        """Create or update a Godot 4 .import sidecar file while preserving existing uids."""
        return await _execute_tool(
            ctx,
            lambda: GodotImportRequest(
                project_root=Path(project_root),
                audio_path=Path(audio_path),
                loop_enabled=loop_enabled,
            ),
        )

    @server.tool(name=CommandName.ENSURE_MUSIC_BUS.value, structured_output=True)
    async def ensure_music_bus(
        project_root: str,
        bus_name: str = "Music",
    ) -> dict[str, Any]:
        """Ensure the Godot default_bus_layout.tres defines the requested audio bus."""
        return await _execute_tool(
            ctx,
            lambda: EnsureMusicBusRequest(
                project_root=Path(project_root),
                bus_name=bus_name,
            ),
        )

    @server.tool(name=CommandName.WIRE_GODOT_PROJECT.value, structured_output=True)
    async def wire_godot_project(
        project_root: str,
        track_id: str | None = None,
        audio_paths: list[str] | None = None,
        register_autoload: bool = False,
        overwrite_manager: bool = False,
    ) -> dict[str, Any]:
        """Configure Godot bus layout, AudioManager.gd, .import files, and optional autoload."""
        return await _execute_tool(
            ctx,
            lambda: WireGodotProjectRequest(
                project_root=Path(project_root),
                track_id=track_id,
                audio_paths=[Path(p) for p in audio_paths] if audio_paths else [],
                register_autoload=register_autoload,
                overwrite_manager=overwrite_manager,
            ),
        )

    @server.tool(name=CommandName.EXPORT_AGENT_RULES.value, structured_output=True)
    async def export_agent_rules(
        project_root: str,
        filename: Literal["AGENTS.md", "CLAUDE.md", ".cursorrules"] = "AGENTS.md",
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Write coding-agent audio workflow instructions into the Godot project root."""
        return await _execute_tool(
            ctx,
            lambda: ExportAgentRulesRequest(
                project_root=Path(project_root),
                filename=filename,
                overwrite=overwrite,
            ),
        )

    return server


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for running the MCP stdio server."""
    parser = argparse.ArgumentParser(
        prog="lyria-mcp",
        description="MCP stdio server for Google Lyria music generation and Godot 4 wiring.",
    )
    parser.add_argument(
        "--fake",
        action="store_true",
        help="Use deterministic fake backends instead of live Google GenAI APIs.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    ctx = default_context(fake=True) if args.fake else default_context()
    create_mcp_server(ctx).run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
