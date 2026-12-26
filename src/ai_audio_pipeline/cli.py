"""Thin argparse CLI (`ai-audio`) delegating directly to the pipeline dispatcher."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from pydantic import ValidationError as PydanticValidationError

from ai_audio_pipeline.core.dispatcher import dispatch_sync
from ai_audio_pipeline.core.pipeline import default_context
from ai_audio_pipeline.errors import EXIT_CODES, AudioPipelineError, redact_secrets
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

CLI_COMMANDS: dict[CommandName, tuple[str, ...]] = {
    CommandName.GENERATE_MUSIC: ("generate-music",),
    CommandName.STREAM_REALTIME_MUSIC: ("stream-realtime",),
    CommandName.EXPORT_STEM_SET: ("export-stems",),
    CommandName.VERIFY_STEM_SYNC: ("verify-sync",),
    CommandName.CROSSFADE_LOOP: ("crossfade-loop",),
    CommandName.CONFIGURE_GODOT_IMPORT: ("godot", "import-config"),
    CommandName.ENSURE_MUSIC_BUS: ("godot", "ensure-bus"),
    CommandName.WIRE_GODOT_PROJECT: ("godot", "wire"),
    CommandName.EXPORT_AGENT_RULES: ("godot", "export-rules"),
}

RequestBuilder = Callable[[argparse.Namespace], CommandRequest]


def _split_layers(raw: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _build_generate_music_request(args: argparse.Namespace) -> GenerateMusicRequest:
    return GenerateMusicRequest.model_validate(
        {
            "project_root": args.project_root,
            "prompt": args.prompt,
            "name": args.name,
            "kind": args.kind,
            "model": args.model,
            "audio_format": args.audio_format,
            "duration_seconds": args.duration_seconds,
            "image_paths": args.image_paths,
            "crossfade_ms": args.crossfade_ms,
            "configure_godot_import": args.configure_godot_import,
            "overwrite": args.overwrite,
        }
    )


def _build_stream_realtime_request(args: argparse.Namespace) -> StreamRealtimeRequest:
    return StreamRealtimeRequest.model_validate(
        {
            "project_root": args.project_root,
            "track_id": args.track_id,
            "layer": args.layer,
            "prompt": args.prompt,
            "bpm": args.bpm,
            "duration_seconds": args.duration_seconds,
            "mute_drums": args.mute_drums,
            "mute_bass": args.mute_bass,
            "play_live": args.play_live,
            "crossfade_ms": args.crossfade_ms,
            "configure_godot_import": args.configure_godot_import,
            "overwrite": args.overwrite,
        }
    )


def _build_export_stems_request(args: argparse.Namespace) -> ExportStemSetRequest:
    return ExportStemSetRequest.model_validate(
        {
            "project_root": args.project_root,
            "track_id": args.track_id,
            "style_prompt": args.style_prompt,
            "bpm": args.bpm,
            "duration_seconds": args.duration_seconds,
            "layers": _split_layers(args.layers),
            "image_paths": args.image_paths,
            "play_live": args.play_live,
            "crossfade_ms": args.crossfade_ms,
            "normalize_frames": args.normalize_frames,
            "wire_godot": args.wire_godot,
            "overwrite": args.overwrite,
        }
    )


def _build_verify_sync_request(args: argparse.Namespace) -> VerifyStemSyncRequest:
    return VerifyStemSyncRequest.model_validate(
        {
            "project_root": args.project_root,
            "track_id": args.track_id,
            "expected_duration_seconds": args.expected_duration_seconds,
            "expected_sample_rate": args.expected_sample_rate,
            "layers": _split_layers(args.layers),
        }
    )


def _build_crossfade_loop_request(args: argparse.Namespace) -> CrossfadeLoopRequest:
    return CrossfadeLoopRequest.model_validate(
        {
            "project_root": args.project_root,
            "input_path": args.input_path,
            "output_path": args.output_path,
            "crossfade_ms": args.crossfade_ms,
            "target_duration_seconds": args.target_duration_seconds,
            "overwrite": args.overwrite,
        }
    )


def _build_godot_import_request(args: argparse.Namespace) -> GodotImportRequest:
    return GodotImportRequest.model_validate(
        {
            "project_root": args.project_root,
            "audio_path": args.audio_path,
            "loop_enabled": args.loop_enabled,
        }
    )


def _build_ensure_bus_request(args: argparse.Namespace) -> EnsureMusicBusRequest:
    return EnsureMusicBusRequest.model_validate(
        {
            "project_root": args.project_root,
            "bus_name": args.bus_name,
        }
    )


def _build_wire_godot_request(args: argparse.Namespace) -> WireGodotProjectRequest:
    return WireGodotProjectRequest.model_validate(
        {
            "project_root": args.project_root,
            "track_id": args.track_id,
            "audio_paths": args.audio_paths,
            "register_autoload": args.register_autoload,
            "overwrite_manager": args.overwrite_manager,
        }
    )


def _build_export_rules_request(args: argparse.Namespace) -> ExportAgentRulesRequest:
    return ExportAgentRulesRequest.model_validate(
        {
            "project_root": args.project_root,
            "filename": args.filename,
            "overwrite": args.overwrite,
        }
    )


def _add_project_root(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--project-root",
        type=Path,
        default=Path("."),
        help="Godot project root directory (default: .)",
    )


def build_parser() -> argparse.ArgumentParser:
    """Construct the root argparse parser with all subcommands."""
    # Inherited with SUPPRESS so --json/--fake work both before and after subcommands.
    global_opts = argparse.ArgumentParser(add_help=False)
    global_opts.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Output machine-readable JSON.",
    )
    global_opts.add_argument(
        "--fake",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Use deterministic fake backends.",
    )

    root = argparse.ArgumentParser(
        prog="ai-audio",
        description="AI game audio automation pipeline for Godot 4 and Google Lyria.",
        parents=[global_opts],
    )
    subparsers = root.add_subparsers(dest="command", required=True)

    # 1. generate-music
    p_gen = subparsers.add_parser(
        "generate-music",
        parents=[global_opts],
        help="Generate a BGM, loop, or stinger track.",
    )
    _add_project_root(p_gen)
    p_gen.add_argument("--prompt", required=True)
    p_gen.add_argument("--name", required=True)
    p_gen.add_argument("--kind", choices=("bgm", "loop", "stinger"), default="bgm")
    p_gen.add_argument(
        "--model",
        choices=("lyria-3.5", "lyria-3-clip-preview", "lyria-4"),
        default="lyria-3.5",
    )
    p_gen.add_argument("--audio-format", choices=("wav", "mp3"), default="wav")
    p_gen.add_argument("--duration-seconds", type=float, default=30.0)
    p_gen.add_argument("--image-path", dest="image_paths", action="append", type=Path, default=[])
    p_gen.add_argument("--crossfade-ms", type=int, default=0)
    p_gen.add_argument(
        "--no-godot-import",
        dest="configure_godot_import",
        action="store_false",
        default=True,
    )
    p_gen.add_argument("--overwrite", action="store_true", default=False)
    p_gen.set_defaults(request_builder=_build_generate_music_request)

    # 2. stream-realtime
    p_stream = subparsers.add_parser(
        "stream-realtime",
        parents=[global_opts],
        help="Generate a single 48 kHz stereo stem WAV via Lyria 4 (v1beta) or --fake.",
    )
    _add_project_root(p_stream)
    p_stream.add_argument("--track-id", required=True)
    p_stream.add_argument("--layer", choices=tuple(s.value for s in StemLayer), required=True)
    p_stream.add_argument("--prompt", required=True)
    p_stream.add_argument("--bpm", type=int, required=True)
    p_stream.add_argument("--duration-seconds", type=float, default=30.0)
    p_stream.add_argument("--mute-drums", action="store_true", default=False)
    p_stream.add_argument("--mute-bass", action="store_true", default=False)
    p_stream.add_argument("--play-live", action="store_true", default=False)
    p_stream.add_argument("--crossfade-ms", type=int, default=0)
    p_stream.add_argument(
        "--no-godot-import",
        dest="configure_godot_import",
        action="store_false",
        default=True,
    )
    p_stream.add_argument("--overwrite", action="store_true", default=False)
    p_stream.set_defaults(request_builder=_build_stream_realtime_request)

    # 3. export-stems
    p_stems = subparsers.add_parser(
        "export-stems",
        parents=[global_opts],
        help=(
            "Export frame-locked interactive stems via Lyria 4 (v1beta) "
            "and optionally wire Godot."
        ),
    )
    _add_project_root(p_stems)
    p_stems.add_argument("--track-id", required=True)
    p_stems.add_argument("--style-prompt", required=True)
    p_stems.add_argument("--bpm", type=int, required=True)
    p_stems.add_argument("--duration-seconds", type=float, default=30.0)
    p_stems.add_argument("--layers", default="drums,bass,melody")
    p_stems.add_argument("--image-path", dest="image_paths", action="append", type=Path, default=[])
    p_stems.add_argument("--play-live", action="store_true", default=False)
    p_stems.add_argument("--crossfade-ms", type=int, default=0)
    p_stems.add_argument(
        "--no-normalize-frames",
        dest="normalize_frames",
        action="store_false",
        default=True,
    )
    p_stems.add_argument(
        "--no-wire-godot",
        dest="wire_godot",
        action="store_false",
        default=True,
    )
    p_stems.add_argument("--overwrite", action="store_true", default=False)
    p_stems.set_defaults(request_builder=_build_export_stems_request)

    # 4. verify-sync
    p_sync = subparsers.add_parser(
        "verify-sync",
        parents=[global_opts],
        help="Verify sample-rate and frame-count alignment across stems.",
    )
    _add_project_root(p_sync)
    p_sync.add_argument("--track-id", required=True)
    p_sync.add_argument("--expected-duration-seconds", type=float, default=None)
    p_sync.add_argument("--expected-sample-rate", type=int, default=48000)
    p_sync.add_argument("--layers", default="drums,bass,melody")
    p_sync.set_defaults(request_builder=_build_verify_sync_request)

    # 5. crossfade-loop
    p_xfade = subparsers.add_parser(
        "crossfade-loop",
        parents=[global_opts],
        help="Crossfade loop boundaries on an existing WAV file.",
    )
    _add_project_root(p_xfade)
    p_xfade.add_argument("--input-path", type=Path, required=True)
    p_xfade.add_argument("--output-path", type=Path, required=True)
    p_xfade.add_argument("--crossfade-ms", type=int, required=True)
    p_xfade.add_argument("--target-duration-seconds", type=float, default=None)
    p_xfade.add_argument("--overwrite", action="store_true", default=False)
    p_xfade.set_defaults(request_builder=_build_crossfade_loop_request)

    # 6-9. godot subcommand group
    p_godot = subparsers.add_parser(
        "godot",
        parents=[global_opts],
        help="Godot 4 import, bus layout, manager script, and rules integration.",
    )
    godot_sub = p_godot.add_subparsers(dest="godot_command", required=True)

    p_import = godot_sub.add_parser(
        "import-config",
        parents=[global_opts],
        help="Write or update a Godot .import sidecar.",
    )
    _add_project_root(p_import)
    p_import.add_argument("--audio-path", type=Path, required=True)
    p_import.add_argument(
        "--loop",
        dest="loop_enabled",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    p_import.set_defaults(request_builder=_build_godot_import_request)

    p_bus = godot_sub.add_parser(
        "ensure-bus",
        parents=[global_opts],
        help="Ensure a named audio bus exists in default_bus_layout.tres.",
    )
    _add_project_root(p_bus)
    p_bus.add_argument("--bus-name", default="Music")
    p_bus.set_defaults(request_builder=_build_ensure_bus_request)

    p_wire = godot_sub.add_parser(
        "wire",
        parents=[global_opts],
        help="Wire Music bus, .import sidecars, and AudioManager.gd.",
    )
    _add_project_root(p_wire)
    p_wire.add_argument("--track-id", default=None)
    p_wire.add_argument("--audio-path", dest="audio_paths", action="append", type=Path, default=[])
    p_wire.add_argument("--register-autoload", action="store_true", default=False)
    p_wire.add_argument("--overwrite-manager", action="store_true", default=False)
    p_wire.set_defaults(request_builder=_build_wire_godot_request)

    p_rules = godot_sub.add_parser(
        "export-rules",
        parents=[global_opts],
        help="Export Godot 4 audio workflow agent rules.",
    )
    _add_project_root(p_rules)
    p_rules.add_argument(
        "--filename",
        choices=("AGENTS.md", "CLAUDE.md", ".cursorrules"),
        default="AGENTS.md",
    )
    p_rules.add_argument("--overwrite", action="store_true", default=False)
    p_rules.set_defaults(request_builder=_build_export_rules_request)

    return root


def _emit_error(
    *,
    as_json: bool,
    code: str,
    message: str,
    details: dict[str, object],
) -> None:
    safe_message = redact_secrets(message)
    if as_json:
        payload = json.dumps(
            {"error": {"code": code, "message": safe_message, "details": details}},
            default=str,
        )
        print(redact_secrets(payload), file=sys.stderr)
    else:
        print(f"{code}: {safe_message}", file=sys.stderr)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint parsing args, building Request, dispatching, and formatting output."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    as_json = bool(getattr(args, "json", False))
    use_fake = bool(getattr(args, "fake", False))

    try:
        builder: RequestBuilder = args.request_builder
        request = builder(args)
        ctx = default_context(fake=True) if use_fake else default_context()
        result = dispatch_sync(request, ctx=ctx)
    except PydanticValidationError as exc:
        raw_errors = exc.errors(include_url=False, include_input=False)
        _emit_error(
            as_json=as_json,
            code="VALIDATION_ERROR",
            message=redact_secrets(str(exc)),
            details={"errors": raw_errors},
        )
        return EXIT_CODES.get("VALIDATION_ERROR", 2)
    except AudioPipelineError as exc:
        _emit_error(
            as_json=as_json,
            code=exc.code,
            message=exc.message,
            details=exc.details,
        )
        return EXIT_CODES.get(exc.code, 1)
    except Exception as exc:
        _emit_error(
            as_json=as_json,
            code=AudioPipelineError.code,
            message=redact_secrets(str(exc)),
            details={},
        )
        return EXIT_CODES.get(AudioPipelineError.code, 1)

    print(result.model_dump_json() if as_json else result.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
