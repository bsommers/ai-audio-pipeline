"""Godot 4 .import configuration emitter with UID and key preservation."""

from __future__ import annotations

import re
from pathlib import Path

from ai_audio_pipeline.errors import GodotIntegrationError, ValidationError
from ai_audio_pipeline.models import GodotImportRequest, GodotImportResult
from ai_audio_pipeline.paths import (
    atomic_write_text,
    read_bounded_file_bytes,
    resolve_project_path,
    to_res_path,
)

_SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".wav", ".mp3", ".ogg"})
_SECTION_RE = re.compile(r"^\[([^\]]+)\]\s*$")
_MAX_IMPORT_BYTES = 1024 * 1024

_IMPORTER_CONFIG: dict[str, tuple[str, str]] = {
    ".wav": ('"wav"', '"AudioStreamWAV"'),
    ".mp3": ('"mp3"', '"AudioStreamMP3"'),
    ".ogg": ('"oggvorbisstr"', '"AudioStreamOggVorbis"'),
}


def _parse_import_sections(text: str) -> dict[str, list[tuple[str | None, str]]]:
    """Parse a Godot .import file into ordered sections preserving comments and unknown keys."""
    sections: dict[str, list[tuple[str | None, str]]] = {}
    current_section: str | None = None
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        sec_match = _SECTION_RE.fullmatch(stripped)
        if sec_match:
            current_section = sec_match.group(1)
            sections.setdefault(current_section, [])
            continue
        if current_section is None:
            current_section = "remap"
            sections.setdefault(current_section, [])
        if stripped.startswith((";", "#")) or "=" not in raw_line:
            sections[current_section].append((None, raw_line))
            continue
        key, value = raw_line.split("=", 1)
        sections[current_section].append((key.strip(), value.strip()))
    return sections


def _upsert_section_keys(
    entries: list[tuple[str | None, str]],
    updates: dict[str, str],
) -> list[tuple[str | None, str]]:
    """Update existing keys in place and append missing keys."""
    seen: set[str] = set()
    updated: list[tuple[str | None, str]] = []
    for key, val in entries:
        if key is not None and key in updates:
            updated.append((key, updates[key]))
            seen.add(key)
        else:
            updated.append((key, val))
    for key, val in updates.items():
        if key not in seen:
            updated.append((key, val))
    return updated


def _extract_uid(entries: list[tuple[str | None, str]]) -> str | None:
    """Return unquoted uid:// string from [remap] entries if present."""
    for key, val in entries:
        if key == "uid":
            unquoted = val.strip().strip('"')
            return unquoted or None
    return None


def _render_sections(sections: dict[str, list[tuple[str | None, str]]]) -> str:
    """Serialize ordered sections back to canonical Godot .import INI format."""
    ordered_names: list[str] = []
    for preferred in ("remap", "deps", "params"):
        if preferred in sections:
            ordered_names.append(preferred)
    for name in sections:
        if name not in ordered_names:
            ordered_names.append(name)

    blocks: list[str] = []
    for name in ordered_names:
        lines = [f"[{name}]", ""]
        for key, val in sections[name]:
            lines.append(val if key is None else f"{key}={val}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def configure_godot_import(req: GodotImportRequest) -> GodotImportResult:
    """Create or non-destructively update a Godot 4 .import file for an audio asset."""
    resolved_audio = resolve_project_path(req.project_root, req.audio_path)
    ext = resolved_audio.suffix.lower()
    if ext not in _SUPPORTED_EXTENSIONS:
        raise ValidationError(
            f"Unsupported audio extension '{resolved_audio.suffix}'; expected .wav, .mp3, or .ogg",
            field="audio_path",
            details={"audio_path": str(req.audio_path)},
        )

    import_path = resolve_project_path(req.project_root, Path(f"{resolved_audio}.import"))
    res_path = to_res_path(req.project_root, resolved_audio)
    created = not import_path.exists()

    existing_text: str | None = None
    sections: dict[str, list[tuple[str | None, str]]] = {}
    if not created:
        try:
            raw_bytes = read_bounded_file_bytes(import_path, _MAX_IMPORT_BYTES, field="import_path")
            existing_text = raw_bytes.decode("utf-8")
        except (ValidationError, UnicodeDecodeError, OSError) as exc:
            raise GodotIntegrationError(
                f"Failed to read Godot .import file: {exc}",
                details={"path": str(import_path)},
            ) from exc
        sections = _parse_import_sections(existing_text)

    preserved_uid = _extract_uid(sections.get("remap", []))

    importer_val, type_val = _IMPORTER_CONFIG[ext]
    remap_updates = {"importer": importer_val, "type": type_val}
    deps_updates = {"source_file": f'"{res_path}"'}

    if ext == ".wav":
        params_updates = {
            "force/8_bit": "false",
            "force/mono": "false",
            "compress/mode": "0",
            "edit/loop_mode": "1" if req.loop_enabled else "0",
            "edit/loop_begin": "0",
            "edit/loop_end": "-1",
        }
    else:
        params_updates = {
            "loop": "true" if req.loop_enabled else "false",
            "loop_offset": "0",
        }

    sections["remap"] = _upsert_section_keys(sections.get("remap", []), remap_updates)
    sections["deps"] = _upsert_section_keys(sections.get("deps", []), deps_updates)
    sections["params"] = _upsert_section_keys(sections.get("params", []), params_updates)

    rendered = _render_sections(sections)
    if created or existing_text != rendered:
        atomic_write_text(import_path, rendered)

    return GodotImportResult(
        import_path=import_path,
        loop_enabled=req.loop_enabled,
        created=created,
        preserved_uid=preserved_uid,
    )
