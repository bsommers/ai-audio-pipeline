"""Godot 4 default_bus_layout.tres bus manager."""

from __future__ import annotations

import re

from ai_audio_pipeline.errors import GodotIntegrationError, ValidationError
from ai_audio_pipeline.models import EnsureMusicBusRequest, EnsureMusicBusResult
from ai_audio_pipeline.paths import (
    atomic_write_text,
    file_lock,
    read_bounded_file_bytes,
    resolve_project_path,
)

_BUS_NAME_RE = re.compile(r'^bus/(\d+)/name\s*=\s*&?"([^"]+)"\s*$')
_BUS_INDEX_RE = re.compile(r"^bus/(\d+)/")
_SECTION_HEADER_RE = re.compile(r"^\[([^\]]+)\]\s*$")
_FORBIDDEN_BUS_CHARS = frozenset({'"', "'", "\\", "\n", "\r", "\x00"})
_MAX_TRES_BYTES = 1024 * 1024


def _validate_bus_name(bus_name: str) -> str:
    """Validate that bus_name is non-empty and free of quotes, backslashes, or control chars."""
    if (
        not isinstance(bus_name, str)
        or not bus_name.strip()
        or any(ch in _FORBIDDEN_BUS_CHARS or ord(ch) < 0x20 for ch in bus_name)
    ):
        raise ValidationError(
            "Invalid bus_name: must be non-empty without quotes, backslashes, or control chars",
            field="bus_name",
            details={"bus_name": bus_name},
        )
    return bus_name


def _format_bus_block(index: int, name: str, *, send: str = "Master") -> list[str]:
    """Render Godot 4 AudioBusLayout property lines for a single bus."""
    return [
        f'bus/{index}/name = &"{name}"',
        f"bus/{index}/solo = false",
        f"bus/{index}/mute = false",
        f"bus/{index}/bypass_fx = false",
        f"bus/{index}/volume_db = 0.0",
        f'bus/{index}/send = &"{send}"',
    ]


def ensure_music_bus(req: EnsureMusicBusRequest) -> EnsureMusicBusResult:
    """Ensure a named audio bus exists in default_bus_layout.tres without clobbering."""
    bus_name = _validate_bus_name(req.bus_name)
    bus_layout_path = resolve_project_path(req.project_root, "default_bus_layout.tres")

    lock_path = bus_layout_path.parent / f".{bus_layout_path.name}.lock"
    with file_lock(lock_path):
        if not bus_layout_path.exists():
            lines = [
                '[gd_resource type="AudioBusLayout" format=3]',
                "",
                "[resource]",
                *_format_bus_block(0, "Master", send=""),
            ]
            if bus_name == "Master":
                bus_index = 0
            else:
                lines.extend(_format_bus_block(1, bus_name, send="Master"))
                bus_index = 1
            atomic_write_text(bus_layout_path, "\n".join(lines) + "\n")
            return EnsureMusicBusResult(
                bus_layout_path=bus_layout_path,
                bus_name=bus_name,
                bus_index=bus_index,
                created_file=True,
                added_bus=True,
            )

        try:
            raw_bytes = read_bounded_file_bytes(
                bus_layout_path, _MAX_TRES_BYTES, field="bus_layout_path"
            )
            existing_text = raw_bytes.decode("utf-8")
        except (ValidationError, UnicodeDecodeError, OSError) as exc:
            raise GodotIntegrationError(
                f"Failed to read default_bus_layout.tres: {exc}",
                details={"path": str(bus_layout_path)},
            ) from exc
        raw_lines = existing_text.splitlines()

        resource_start: int | None = None
        resource_end = len(raw_lines)
        for idx, line in enumerate(raw_lines):
            header_match = _SECTION_HEADER_RE.fullmatch(line.strip())
            if header_match:
                if header_match.group(1) == "resource":
                    resource_start = idx
                elif resource_start is not None:
                    resource_end = idx
                    break

        if resource_start is None:
            raise GodotIntegrationError(
                "Malformed default_bus_layout.tres: missing [resource] section",
                details={"path": str(bus_layout_path)},
            )

        all_indices: set[int] = set()
        for line in raw_lines[resource_start + 1 : resource_end]:
            stripped = line.strip()
            idx_match = _BUS_INDEX_RE.match(stripped)
            if idx_match:
                all_indices.add(int(idx_match.group(1)))
            name_match = _BUS_NAME_RE.fullmatch(stripped)
            if name_match and name_match.group(2) == bus_name:
                return EnsureMusicBusResult(
                    bus_layout_path=bus_layout_path,
                    bus_name=bus_name,
                    bus_index=int(name_match.group(1)),
                    created_file=False,
                    added_bus=False,
                )

        if bus_name == "Master" and 0 not in all_indices:
            next_index = 0
            new_block = _format_bus_block(0, "Master", send="")
        else:
            next_index = max(all_indices, default=0) + 1
            new_block = _format_bus_block(next_index, bus_name, send="Master")

        insert_at = resource_end
        while insert_at > resource_start + 1 and not raw_lines[insert_at - 1].strip():
            insert_at -= 1

        updated_lines = raw_lines[:insert_at] + new_block + raw_lines[insert_at:]
        atomic_write_text(bus_layout_path, "\n".join(updated_lines) + "\n")

        return EnsureMusicBusResult(
            bus_layout_path=bus_layout_path,
            bus_name=bus_name,
            bus_index=next_index,
            created_file=False,
            added_bus=True,
        )
