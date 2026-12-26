"""High-level Godot 4 project wiring orchestrator."""

from __future__ import annotations

import re
from pathlib import Path

from ai_audio_pipeline.errors import GodotIntegrationError, ValidationError
from ai_audio_pipeline.godot.bus_layout import ensure_music_bus
from ai_audio_pipeline.godot.importer import configure_godot_import
from ai_audio_pipeline.godot.templates import render_audio_manager_gd
from ai_audio_pipeline.models import (
    EnsureMusicBusRequest,
    GodotImportRequest,
    GodotImportResult,
    WireGodotProjectRequest,
    WireGodotProjectResult,
)
from ai_audio_pipeline.paths import (
    atomic_write_text,
    file_lock,
    read_bounded_file_bytes,
    resolve_project_path,
    validate_identifier,
)

_SECTION_RE = re.compile(r"^\[([^\]]+)\]\s*$")
_AUTOLOAD_ENTRY = 'AudioManager="*res://autoload/audio_manager.gd"'
_AUTOLOAD_KEY_RE = re.compile(r"^AudioManager\s*=")
_MAX_PROJECT_GODOT_BYTES = 1024 * 1024


def _ensure_project_autoload(project_godot_path: Path, *, overwrite_manager: bool = False) -> bool:
    """Non-destructively ensure AudioManager autoload in project.godot if file exists."""
    lock_path = project_godot_path.parent / f".{project_godot_path.name}.lock"
    with file_lock(lock_path):
        if not project_godot_path.exists():
            return False

        try:
            raw_bytes = read_bounded_file_bytes(
                project_godot_path, _MAX_PROJECT_GODOT_BYTES, field="project_godot"
            )
            existing_text = raw_bytes.decode("utf-8")
        except (ValidationError, UnicodeDecodeError, OSError) as exc:
            raise GodotIntegrationError(
                f"Failed to read project.godot: {exc}",
                details={"path": str(project_godot_path)},
            ) from exc
        lines = existing_text.splitlines()

        autoload_start: int | None = None
        autoload_end = len(lines)
        for idx, line in enumerate(lines):
            sec_match = _SECTION_RE.fullmatch(line.strip())
            if sec_match:
                if sec_match.group(1) == "autoload":
                    autoload_start = idx
                elif autoload_start is not None:
                    autoload_end = idx
                    break

        if autoload_start is None:
            trimmed = list(lines)
            while trimmed and not trimmed[-1].strip():
                trimmed.pop()
            if trimmed:
                trimmed.append("")
            trimmed.extend(["[autoload]", "", _AUTOLOAD_ENTRY])
            atomic_write_text(project_godot_path, "\n".join(trimmed) + "\n")
            return True

        for idx in range(autoload_start + 1, autoload_end):
            stripped = lines[idx].strip()
            if _AUTOLOAD_KEY_RE.match(stripped):
                if stripped == _AUTOLOAD_ENTRY:
                    return True
                if not overwrite_manager:
                    return False
                updated_lines = [*lines[:idx], _AUTOLOAD_ENTRY, *lines[idx + 1 :]]
                atomic_write_text(project_godot_path, "\n".join(updated_lines) + "\n")
                return True

        insert_at = autoload_end
        while insert_at > autoload_start + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        updated_lines = [*lines[:insert_at], _AUTOLOAD_ENTRY, *lines[insert_at:]]
        atomic_write_text(project_godot_path, "\n".join(updated_lines) + "\n")
        return True


def _collect_audio_paths(req: WireGodotProjectRequest) -> list[Path]:
    """Resolve explicit audio_paths plus existing stem WAVs for track_id, deduplicated."""
    collected: list[Path] = []
    seen: set[Path] = set()

    for raw_path in req.audio_paths:
        resolved = resolve_project_path(req.project_root, raw_path)
        if resolved not in seen:
            seen.add(resolved)
            collected.append(resolved)

    if req.track_id is not None:
        clean_track_id = validate_identifier(req.track_id, "track_id")
        stems_dir = resolve_project_path(
            req.project_root, Path("assets/audio/stems") / clean_track_id
        )
        if stems_dir.is_dir():
            for stem_file in sorted(stems_dir.glob(f"{clean_track_id}_*.wav")):
                resolved_stem = resolve_project_path(req.project_root, stem_file)
                if resolved_stem not in seen:
                    seen.add(resolved_stem)
                    collected.append(resolved_stem)

    return collected


def wire_godot_project(req: WireGodotProjectRequest) -> WireGodotProjectResult:
    """Ensure Music bus, AudioManager.gd, .import files, and optional autoload."""
    bus_result = ensure_music_bus(EnsureMusicBusRequest(project_root=req.project_root))

    audio_manager_path = resolve_project_path(req.project_root, "autoload/audio_manager.gd")
    if audio_manager_path.exists() and not req.overwrite_manager:
        audio_manager_written = False
    else:
        atomic_write_text(audio_manager_path, render_audio_manager_gd())
        audio_manager_written = True

    import_results: list[GodotImportResult] = []
    for audio_file in _collect_audio_paths(req):
        loop_enabled = not audio_file.name.startswith("stinger_")
        import_results.append(
            configure_godot_import(
                GodotImportRequest(
                    project_root=req.project_root,
                    audio_path=audio_file,
                    loop_enabled=loop_enabled,
                )
            )
        )

    autoload_registered = False
    if req.register_autoload:
        project_godot_path = resolve_project_path(req.project_root, "project.godot")
        autoload_registered = _ensure_project_autoload(
            project_godot_path, overwrite_manager=req.overwrite_manager
        )

    return WireGodotProjectResult(
        bus_result=bus_result,
        audio_manager_path=audio_manager_path,
        audio_manager_written=audio_manager_written,
        import_results=import_results,
        autoload_registered=autoload_registered,
    )
