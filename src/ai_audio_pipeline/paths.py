"""Path trust boundaries, identifier validation, and atomic file writes."""

from __future__ import annotations

import fcntl
import os
import re
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ai_audio_pipeline.errors import PathBoundaryError, ValidationError
from ai_audio_pipeline.models import AudioFormat, LoopKind, StemLayer

IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
MAX_IMAGE_COUNT = 10
MAX_IMAGE_BYTES = 20 * 1024 * 1024
ALLOWED_IMAGE_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp"})


def validate_identifier(value: str, field: str) -> str:
    """Enforce strict snake_case identifier bounds without path/control chars."""
    if not isinstance(value, str) or "\x00" in value or not IDENTIFIER_RE.fullmatch(value):
        raise ValidationError(
            f"Invalid {field}: must match {IDENTIFIER_RE.pattern}",
            field=field,
            details={"value": value},
        )
    return value


def resolve_project_path(
    project_root: Path,
    candidate: Path | str,
    *,
    must_exist: bool = False,
) -> Path:
    """Resolve a path strictly confined within project_root, blocking symlink escapes."""
    raw_str = str(candidate)
    if "\x00" in raw_str:
        raise PathBoundaryError("NUL byte in path", path=raw_str)

    try:
        root_resolved = project_root.resolve()
    except (OSError, ValueError) as exc:
        raise PathBoundaryError(
            f"Failed to resolve project_root: {exc}",
            path=str(project_root),
        ) from exc
    cand_path = Path(candidate)
    joined = cand_path if cand_path.is_absolute() else (root_resolved / cand_path)

    # Verify symlink target resolution remains strictly within project_root.
    try:
        resolved = joined.resolve()
    except (OSError, ValueError) as exc:
        raise PathBoundaryError(f"Failed to resolve path: {exc}", path=raw_str) from exc

    if resolved != root_resolved and not resolved.is_relative_to(root_resolved):
        raise PathBoundaryError(
            f"Path escapes project_root ({root_resolved})",
            path=raw_str,
        )

    if must_exist and not resolved.exists():
        raise ValidationError(
            f"Required path does not exist: {candidate}",
            field="path",
            details={"path": str(candidate)},
        )
    return resolved


def to_res_path(project_root: Path, file_path: Path) -> str:
    """Convert an in-project path to a Godot res:// URI."""
    root_resolved = project_root.resolve()
    resolved = file_path.resolve()
    if resolved != root_resolved and not resolved.is_relative_to(root_resolved):
        raise PathBoundaryError("Path escapes project_root", path=str(file_path))
    rel = resolved.relative_to(root_resolved).as_posix()
    return f"res://{rel}"


def resolve_audio_output_path(
    project_root: Path,
    kind: LoopKind,
    name: str,
    audio_format: AudioFormat | str,
    layer: StemLayer | None = None,
) -> tuple[Path, str]:
    """Return (absolute_path, res://_path) per Spec section 2 naming rules."""
    clean_name = validate_identifier(name, "track_id" if kind == LoopKind.STEM else "name")
    try:
        fmt = AudioFormat(audio_format).value
    except ValueError as exc:
        raise ValidationError(
            f"Unsupported audio_format: {audio_format}",
            field="audio_format",
        ) from exc
    if kind == LoopKind.BGM:
        rel = Path("assets/audio/music") / f"bgm_{clean_name}_full.{fmt}"
    elif kind == LoopKind.LOOP:
        rel = Path("assets/audio/music") / f"loop_{clean_name}.{fmt}"
    elif kind == LoopKind.STINGER:
        rel = Path("assets/audio/sfx") / f"stinger_{clean_name}.{fmt}"
    elif kind == LoopKind.STEM:
        if layer is None:
            raise ValidationError("Stem layer is required for stem output path", field="layer")
        rel = (
            Path("assets/audio/stems")
            / clean_name
            / f"{clean_name}_{layer.value}.{fmt}"
        )
    else:  # pragma: no cover
        raise ValidationError(f"Unsupported loop kind: {kind}", field="kind")

    abs_path = resolve_project_path(project_root, rel)
    return abs_path, to_res_path(project_root, abs_path)


def validate_image_paths(project_root: Path, image_paths: list[Path]) -> list[Path]:
    """Validate count, confinement, existence, extension, and size cap for mood images."""
    if len(image_paths) > MAX_IMAGE_COUNT:
        raise ValidationError(
            f"Too many image_paths ({len(image_paths)} > {MAX_IMAGE_COUNT})",
            field="image_paths",
        )
    validated: list[Path] = []
    for raw in image_paths:
        resolved = resolve_project_path(project_root, raw, must_exist=True)
        if not resolved.is_file():
            raise ValidationError(
                f"Image path is not a regular file: {raw}",
                field="image_paths",
            )
        if resolved.suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
            raise ValidationError(
                f"Unsupported image extension '{resolved.suffix}' for {raw}",
                field="image_paths",
            )
        size = resolved.stat().st_size
        if size <= 0:
            raise ValidationError(
                f"Image file is empty: {raw}",
                field="image_paths",
            )
        if size > MAX_IMAGE_BYTES:
            raise ValidationError(
                f"Image exceeds max size ({size} > {MAX_IMAGE_BYTES} bytes): {raw}",
                field="image_paths",
            )
        validated.append(resolved)
    return validated


def read_bounded_file_bytes(path: Path, max_bytes: int, *, field: str = "path") -> bytes:
    """Open a regular file without following symlinks and read at most max_bytes."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValidationError(f"Failed to open file '{path.name}': {exc}", field=field) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValidationError(f"Path is not a regular file: {path.name}", field=field)
        if st.st_size > max_bytes:
            raise ValidationError(
                f"File exceeds max size ({st.st_size} > {max_bytes} bytes): {path.name}",
                field=field,
            )
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(max_bytes + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(data) > max_bytes:
        raise ValidationError(
            f"File exceeds max size ({len(data)} > {max_bytes} bytes): {path.name}",
            field=field,
        )
    return data


@contextmanager
def file_lock(lock_path: Path) -> Iterator[None]:
    """Acquire an exclusive advisory lock on a sidecar .lock file."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _default_file_mode(dest: Path) -> int:
    """Return existing file mode when overwriting, or umask-masked 0o644 for new files."""
    if dest.exists() and not dest.is_symlink():
        try:
            return stat.S_IMODE(dest.stat().st_mode)
        except OSError:
            pass
    current_umask = os.umask(0o022)
    os.umask(current_umask)
    return 0o644 & ~current_umask


def atomic_write_bytes(dest: Path, data: bytes, *, overwrite: bool = True) -> None:
    """Atomically write bytes via sibling temp file, preserving TOCTOU-safe no-overwrite."""
    if dest.is_dir():
        raise ValidationError(
            f"Target path is a directory: {dest}",
            field="output_path",
            details={"output_path": str(dest)},
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    mode = _default_file_mode(dest)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=dest.suffix, dir=dest.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if overwrite:
            os.replace(tmp_path, dest)
        else:
            try:
                os.link(tmp_path, dest)
            except FileExistsError as exc:
                raise ValidationError(
                    f"Target file already exists and overwrite is False: {dest}",
                    field="overwrite",
                    details={"output_path": str(dest)},
                ) from exc
            finally:
                tmp_path.unlink(missing_ok=True)
        try:
            dir_fd = os.open(dest.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_text(dest: Path, text: str, *, overwrite: bool = True) -> None:
    """Atomically write UTF-8 text via sibling temp file + os.replace."""
    atomic_write_bytes(dest, text.encode("utf-8"), overwrite=overwrite)
