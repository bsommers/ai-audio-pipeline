"""TC-05: Table-driven surface parity tests across Python API, CLI, and MCP Server."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from ai_audio_pipeline import (
    CommandName,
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
    dispatch,
)
from ai_audio_pipeline.cli import CLI_COMMANDS
from ai_audio_pipeline.core.pipeline import default_context
from ai_audio_pipeline.errors import AudioPipelineError
from ai_audio_pipeline.mcp_server import MCP_TOOL_NAMES, create_mcp_server
from ai_audio_pipeline.models import CommandRequest
from ai_audio_pipeline.paths import atomic_write_bytes
from ai_audio_pipeline.wav_utils import pcm_to_wav_bytes

AI_AUDIO_BIN = Path(sys.executable).parent / "ai-audio"


@dataclass(frozen=True)
class ParityCase:
    command: CommandName
    setup: Callable[[Path], None]
    build_api_req: Callable[[Path], CommandRequest]
    build_cli_args: Callable[[Path], list[str]]
    build_mcp_args: Callable[[Path], dict[str, Any]]
    normalize_result: Callable[[dict[str, Any], Path], dict[str, Any]]


def _relativize(data: Any, root: Path) -> Any:
    """Replace root prefix in paths so identical scenarios across temp roots compare equal."""
    root_str = str(root.resolve())
    if isinstance(data, dict):
        return {k: _relativize(v, root) for k, v in data.items()}
    if isinstance(data, list):
        return [_relativize(v, root) for v in data]
    if isinstance(data, str):
        return data.replace(root_str, "<ROOT>")
    return data


def _extract_mcp_payload(call_result: Any) -> dict[str, Any]:
    if getattr(call_result, "structuredContent", None):
        sc = call_result.structuredContent
        assert isinstance(sc, dict)
        return sc
    assert call_result.content
    text = call_result.content[0].text
    loaded = json.loads(text)
    assert isinstance(loaded, dict)
    return loaded


def _run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    cmd = (
        [str(AI_AUDIO_BIN), *args]
        if AI_AUDIO_BIN.exists()
        else [sys.executable, "-m", "ai_audio_pipeline.cli", *args]
    )
    return subprocess.run(cmd, capture_output=True, text=True, timeout=20)


def _seed_stem_set(root: Path, track_id: str = "cyber_chase", duration_s: float = 1.0) -> None:
    frames = round(duration_s * 48000)
    pcm = b"\x01\x00\x02\x00" * frames
    wav_bytes = pcm_to_wav_bytes(pcm, sample_rate=48000, channels=2, sample_width=2)
    for layer in ("drums", "bass", "melody"):
        p = root / "assets/audio/stems" / track_id / f"{track_id}_{layer}.wav"
        atomic_write_bytes(p, wav_bytes)


def _seed_single_wav(root: Path, rel: str = "assets/audio/music/raw.wav") -> None:
    pcm = b"\x05\x00\xfe\xff" * 48000
    wav_bytes = pcm_to_wav_bytes(pcm, sample_rate=48000, channels=2, sample_width=2)
    atomic_write_bytes(root / rel, wav_bytes)


def _noop_setup(_root: Path) -> None:
    return None


PARITY_CASES: list[ParityCase] = [
    ParityCase(
        command=CommandName.GENERATE_MUSIC,
        setup=_noop_setup,
        build_api_req=lambda r: GenerateMusicRequest(
            project_root=r,
            prompt="dark synthwave",
            name="boss_theme",
            duration_seconds=1.0,
        ),
        build_cli_args=lambda r: [
            "--json",
            "--fake",
            "generate-music",
            "--project-root",
            str(r),
            "--prompt",
            "dark synthwave",
            "--name",
            "boss_theme",
            "--duration-seconds",
            "1.0",
        ],
        build_mcp_args=lambda r: {
            "project_root": str(r),
            "prompt": "dark synthwave",
            "name": "boss_theme",
            "duration_seconds": 1.0,
        },
        normalize_result=_relativize,
    ),
    ParityCase(
        command=CommandName.STREAM_REALTIME_MUSIC,
        setup=_noop_setup,
        build_api_req=lambda r: StreamRealtimeRequest(
            project_root=r,
            track_id="neon_run",
            layer=StemLayer.DRUMS,
            prompt="driving beat",
            bpm=125,
            duration_seconds=1.0,
        ),
        build_cli_args=lambda r: [
            "--json",
            "--fake",
            "stream-realtime",
            "--project-root",
            str(r),
            "--track-id",
            "neon_run",
            "--layer",
            "drums",
            "--prompt",
            "driving beat",
            "--bpm",
            "125",
            "--duration-seconds",
            "1.0",
        ],
        build_mcp_args=lambda r: {
            "project_root": str(r),
            "track_id": "neon_run",
            "layer": "drums",
            "prompt": "driving beat",
            "bpm": 125,
            "duration_seconds": 1.0,
        },
        normalize_result=_relativize,
    ),
    ParityCase(
        command=CommandName.EXPORT_STEM_SET,
        setup=_noop_setup,
        build_api_req=lambda r: ExportStemSetRequest(
            project_root=r,
            track_id="cyber_chase",
            style_prompt="dark synthwave",
            bpm=125,
            duration_seconds=1.0,
        ),
        build_cli_args=lambda r: [
            "--json",
            "--fake",
            "export-stems",
            "--project-root",
            str(r),
            "--track-id",
            "cyber_chase",
            "--style-prompt",
            "dark synthwave",
            "--bpm",
            "125",
            "--duration-seconds",
            "1.0",
        ],
        build_mcp_args=lambda r: {
            "project_root": str(r),
            "track_id": "cyber_chase",
            "style_prompt": "dark synthwave",
            "bpm": 125,
            "duration_seconds": 1.0,
        },
        normalize_result=_relativize,
    ),
    ParityCase(
        command=CommandName.VERIFY_STEM_SYNC,
        setup=lambda r: _seed_stem_set(r, "cyber_chase", 1.0),
        build_api_req=lambda r: VerifyStemSyncRequest(
            project_root=r,
            track_id="cyber_chase",
            expected_duration_seconds=1.0,
        ),
        build_cli_args=lambda r: [
            "--json",
            "--fake",
            "verify-sync",
            "--project-root",
            str(r),
            "--track-id",
            "cyber_chase",
            "--expected-duration-seconds",
            "1.0",
        ],
        build_mcp_args=lambda r: {
            "project_root": str(r),
            "track_id": "cyber_chase",
            "expected_duration_seconds": 1.0,
        },
        normalize_result=_relativize,
    ),
    ParityCase(
        command=CommandName.CROSSFADE_LOOP,
        setup=lambda r: _seed_single_wav(r, "assets/audio/music/raw.wav"),
        build_api_req=lambda r: CrossfadeLoopRequest(
            project_root=r,
            input_path=Path("assets/audio/music/raw.wav"),
            output_path=Path("assets/audio/music/looped.wav"),
            crossfade_ms=100,
            target_duration_seconds=0.8,
        ),
        build_cli_args=lambda r: [
            "--json",
            "--fake",
            "crossfade-loop",
            "--project-root",
            str(r),
            "--input-path",
            "assets/audio/music/raw.wav",
            "--output-path",
            "assets/audio/music/looped.wav",
            "--crossfade-ms",
            "100",
            "--target-duration-seconds",
            "0.8",
        ],
        build_mcp_args=lambda r: {
            "project_root": str(r),
            "input_path": "assets/audio/music/raw.wav",
            "output_path": "assets/audio/music/looped.wav",
            "crossfade_ms": 100,
            "target_duration_seconds": 0.8,
        },
        normalize_result=_relativize,
    ),
    ParityCase(
        command=CommandName.CONFIGURE_GODOT_IMPORT,
        setup=lambda r: _seed_single_wav(r, "assets/audio/music/raw.wav"),
        build_api_req=lambda r: GodotImportRequest(
            project_root=r,
            audio_path=Path("assets/audio/music/raw.wav"),
            loop_enabled=True,
        ),
        build_cli_args=lambda r: [
            "--json",
            "godot",
            "import-config",
            "--project-root",
            str(r),
            "--audio-path",
            "assets/audio/music/raw.wav",
            "--loop",
        ],
        build_mcp_args=lambda r: {
            "project_root": str(r),
            "audio_path": "assets/audio/music/raw.wav",
            "loop_enabled": True,
        },
        normalize_result=_relativize,
    ),
    ParityCase(
        command=CommandName.ENSURE_MUSIC_BUS,
        setup=_noop_setup,
        build_api_req=lambda r: EnsureMusicBusRequest(project_root=r, bus_name="Music"),
        build_cli_args=lambda r: [
            "--json",
            "godot",
            "ensure-bus",
            "--project-root",
            str(r),
            "--bus-name",
            "Music",
        ],
        build_mcp_args=lambda r: {"project_root": str(r), "bus_name": "Music"},
        normalize_result=_relativize,
    ),
    ParityCase(
        command=CommandName.WIRE_GODOT_PROJECT,
        setup=lambda r: _seed_stem_set(r, "cyber_chase", 1.0),
        build_api_req=lambda r: WireGodotProjectRequest(
            project_root=r,
            track_id="cyber_chase",
        ),
        build_cli_args=lambda r: [
            "--json",
            "godot",
            "wire",
            "--project-root",
            str(r),
            "--track-id",
            "cyber_chase",
        ],
        build_mcp_args=lambda r: {
            "project_root": str(r),
            "track_id": "cyber_chase",
        },
        normalize_result=_relativize,
    ),
    ParityCase(
        command=CommandName.EXPORT_AGENT_RULES,
        setup=_noop_setup,
        build_api_req=lambda r: ExportAgentRulesRequest(
            project_root=r,
            filename="AGENTS.md",
        ),
        build_cli_args=lambda r: [
            "--json",
            "godot",
            "export-rules",
            "--project-root",
            str(r),
            "--filename",
            "AGENTS.md",
        ],
        build_mcp_args=lambda r: {
            "project_root": str(r),
            "filename": "AGENTS.md",
        },
        normalize_result=_relativize,
    ),
]


async def test_surface_registry_completeness() -> None:
    """TC-05a: Every CommandName is registered on Python API, CLI, MCP, and parity matrix."""
    expected = set(CommandName)
    assert set(CLI_COMMANDS.keys()) == expected
    assert MCP_TOOL_NAMES == {c.value for c in expected}
    assert {c.command for c in PARITY_CASES} == expected

    server = create_mcp_server(default_context(fake=True))
    tools = await server.list_tools()
    tool_names = {t.name for t in tools}
    assert tool_names == MCP_TOOL_NAMES


@pytest.mark.parametrize("case", PARITY_CASES, ids=lambda c: c.command.value)
async def test_all_commands_surface_parity(
    case: ParityCase, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """TC-05b: Python API, CLI, and MCP produce identical structured outputs for every command."""
    if case.command == CommandName.CROSSFADE_LOOP:
        request.getfixturevalue("require_ffmpeg")
    root_api = tmp_path / "api"
    root_cli = tmp_path / "cli"
    root_mcp = tmp_path / "mcp"
    for root in (root_api, root_cli, root_mcp):
        root.mkdir()
        case.setup(root)

    # 1. Python API
    ctx = default_context(fake=True)
    api_res = await dispatch(case.build_api_req(root_api), ctx)
    api_norm = case.normalize_result(api_res.model_dump(mode="json"), root_api)

    # 2. CLI subprocess
    cli_proc = _run_cli(case.build_cli_args(root_cli))
    assert cli_proc.returncode == 0, f"CLI failed for {case.command}: {cli_proc.stderr}"
    cli_norm = case.normalize_result(json.loads(cli_proc.stdout), root_cli)

    # 3. MCP server tool call
    server = create_mcp_server(default_context(fake=True))
    mcp_res = await server.call_tool(case.command.value, case.build_mcp_args(root_mcp))
    mcp_norm = case.normalize_result(_extract_mcp_payload(mcp_res), root_mcp)

    assert cli_norm == api_norm
    assert mcp_norm == api_norm


async def test_negative_error_parity_across_surfaces(tmp_path: Path) -> None:
    """TC-05c: Invalid routing & path traversal return identical error codes on all surfaces."""
    ctx = default_context(fake=True)
    server = create_mcp_server(ctx)

    # Mismatched model/format -> VALIDATION_ERROR
    with pytest.raises(AudioPipelineError) as api_exc:
        await dispatch(
            GenerateMusicRequest(
                project_root=tmp_path,
                prompt="test",
                name="bad_fmt",
                model="lyria-3.5",
                audio_format="mp3",
            ),
            ctx,
        )
    assert api_exc.value.code == "VALIDATION_ERROR"

    cli_proc = _run_cli(
        [
            "--json",
            "--fake",
            "generate-music",
            "--project-root",
            str(tmp_path),
            "--prompt",
            "test",
            "--name",
            "bad_fmt",
            "--model",
            "lyria-3.5",
            "--audio-format",
            "mp3",
        ]
    )
    assert cli_proc.returncode == 2
    assert json.loads(cli_proc.stderr)["error"]["code"] == "VALIDATION_ERROR"

    mcp_res = await server.call_tool(
        "generate_music",
        {
            "project_root": str(tmp_path),
            "prompt": "test",
            "name": "bad_fmt",
            "model": "lyria-3.5",
            "audio_format": "mp3",
        },
    )
    assert _extract_mcp_payload(mcp_res)["error"]["code"] == "VALIDATION_ERROR"

    # Path traversal -> PATH_BOUNDARY_ERROR
    with pytest.raises(AudioPipelineError) as api_path_exc:
        await dispatch(
            GodotImportRequest(
                project_root=tmp_path,
                audio_path=Path("../../etc/passwd"),
                loop_enabled=True,
            ),
            ctx,
        )
    assert api_path_exc.value.code == "PATH_BOUNDARY_ERROR"

    cli_path_proc = _run_cli(
        [
            "--json",
            "godot",
            "import-config",
            "--project-root",
            str(tmp_path),
            "--audio-path",
            "../../etc/passwd",
        ]
    )
    assert cli_path_proc.returncode == 3
    assert json.loads(cli_path_proc.stderr)["error"]["code"] == "PATH_BOUNDARY_ERROR"

    mcp_path_res = await server.call_tool(
        "configure_godot_import",
        {
            "project_root": str(tmp_path),
            "audio_path": "../../etc/passwd",
            "loop_enabled": True,
        },
    )
    assert _extract_mcp_payload(mcp_path_res)["error"]["code"] == "PATH_BOUNDARY_ERROR"
