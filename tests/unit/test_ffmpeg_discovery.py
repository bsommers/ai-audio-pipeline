"""FFmpeg selection in shell and desktop environments."""

import shutil
import sys
from pathlib import Path

import pytest

from ai_audio_pipeline import audio_fx
from ai_audio_pipeline.errors import CrossfadeError


def test_path_precedes_homebrew(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    tools = tmp_path / "Audio Tools"
    tools.mkdir()
    binary = tools / "ffmpeg"
    binary.symlink_to(sys.executable)
    monkeypatch.setenv("PATH", str(tools))
    runner = audio_fx.SubprocessFFmpegRunner()
    assert runner.binary == str(binary)
    rc, stdout, _ = runner.run(["ffmpeg", "-c", "print('ok')"], 5)
    assert rc == 0
    assert stdout.strip() == "ok"


@pytest.mark.parametrize("prefix", ["/opt/homebrew/bin", "/usr/local/bin"])
def test_desktop_homebrew_fallback(prefix: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")

    def which(name: str, path: str | None = None) -> str | None:
        if path and prefix in path.split(":"):
            return f"{prefix}/{name}"
        return None

    monkeypatch.setattr(shutil, "which", which)
    assert audio_fx.SubprocessFFmpegRunner().binary == f"{prefix}/ffmpeg"
    assert audio_fx.SubprocessFFmpegRunner("custom").binary == "custom"
    monkeypatch.setattr(sys, "platform", "linux")
    assert audio_fx.find_ffmpeg() is None


def test_missing_macos_binary_has_setup_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    runner = audio_fx.SubprocessFFmpegRunner("/missing/ffmpeg")
    with pytest.raises(CrossfadeError, match="brew install ffmpeg"):
        runner.run(["ffmpeg", "-version"], 2)


def test_non_executable_binary(tmp_path: Path) -> None:
    binary = tmp_path / "ffmpeg"
    binary.touch()
    runner = audio_fx.SubprocessFFmpegRunner(str(binary))
    with pytest.raises(CrossfadeError, match="Cannot execute"):
        runner.run(["ffmpeg", "-version"], 2)
