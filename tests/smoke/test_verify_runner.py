"""Exercise the verification script with stock Bash in an isolated checkout."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.fixture
def runner(tmp_path: Path) -> Path:
    root = tmp_path / "Game Tools"
    script = root / "scripts/verify.sh"
    script.parent.mkdir(parents=True)
    shutil.copy(Path(__file__).resolve().parents[2] / "scripts/verify.sh", script)
    tests = root / "tests/unit"
    tests.mkdir(parents=True)
    (tests / "test_example.py").write_text("def test_example(): pass\n")
    return script


@pytest.mark.parametrize("flag", ["--tier", "--match", "--only"])
def test_missing_selection(runner: Path, flag: str) -> None:
    proc = subprocess.run(["/bin/bash", str(runner), flag], timeout=5, capture_output=True)
    assert proc.returncode == 2


def test_run_from_another_directory(runner: Path, tmp_path: Path) -> None:
    root = runner.parents[1]
    tools = root / ".venv/bin"
    tools.mkdir(parents=True)
    # Record the exact arguments received by pytest without starting a nested test run.
    pytest_bin = tools / "pytest"
    pytest_bin.write_text('#!/bin/bash\nprintf "%s\\n" "$@"\n')
    pytest_bin.chmod(0o755)
    pattern = 'example or $HOME or "quoted"'
    proc = subprocess.run(
        ["/bin/bash", str(runner), "--only", "unit:test_example", "--match", pattern],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert proc.stdout.startswith("PASS 1/1 ")
    reports = root / "target/verify"
    assert (reports / "unit_test_example/log").read_text().splitlines() == [
        "-q",
        "-rs",
        "tests/unit/test_example.py",
        "-k",
        pattern,
    ]
    assert '<testsuites tests="1"' in (reports / "junit.xml").read_text()


def test_python_module_fallback(runner: Path, tmp_path: Path) -> None:
    python = tmp_path / "Python Interpreter"
    python.write_text('#!/bin/bash\n[ "$1" = -m ] && [ "$2" = pytest ]\n')
    python.chmod(0o755)
    proc = subprocess.run(
        ["/bin/bash", str(runner), "--tier", "unit"],
        env={**os.environ, "PATH": "/usr/bin:/bin", "PYTHON": str(python)},
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize("bash", sorted({"/bin/bash", shutil.which("bash") or "/bin/bash"}))
def test_junit_escapes_stage_names(runner: Path, bash: str) -> None:
    root = runner.parents[1]
    tools = root / ".venv/bin"
    tools.mkdir(parents=True)
    pytest_bin = tools / "pytest"
    pytest_bin.write_text("#!/bin/bash\nexit 0\n")
    pytest_bin.chmod(0o755)
    (root / 'tests/unit/test_a&b<c>d"e.py').touch()
    subprocess.run([bash, str(runner), "--tier", "unit"], check=True, timeout=10)
    report = (root / "target/verify/junit.xml").read_text()
    assert 'name="unit:test_a&amp;b&lt;c&gt;d&quot;e"' in report
