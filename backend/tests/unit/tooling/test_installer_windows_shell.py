"""Windows installs go through WSL 2: a Git Bash, MSYS2 or Cygwin shell is stopped at once.

The installer runs whole with ``uname`` stubbed to what each shell reports; ``curl`` and ``docker``
are stubs that record any call and fail. WSL reports ``Linux``, so its run must pass the check. A
branch is named so no release has to be resolved over the (stubbed) network first.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import INSTALLER
from tests.unit.support._shell_extract import REPO_ROOT

WSL_PAGE = REPO_ROOT / "docs-site" / "docs" / "installation" / "windows-wsl.md"


def _install(tmp_path: Path, kernel: str) -> tuple[subprocess.CompletedProcess[str], str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls"
    (bin_dir / "uname").write_text(f"#!/bin/bash\necho '{kernel}'\n")
    for name in ("curl", "docker", "git"):
        (bin_dir / name).write_text(f'#!/bin/bash\necho "{name} $*" >> "{log}"\nexit 1\n')
    for stub in bin_dir.iterdir():
        stub.chmod(0o755)
    done = subprocess.run(
        ["bash", str(INSTALLER)],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "OPENTRANSCRIBE_BRANCH": "master",
        },
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )
    return done, log.read_text() if log.exists() else ""


@pytest.mark.parametrize(
    "kernel",
    ["MINGW64_NT-10.0-19045", "MINGW32_NT-10.0", "MSYS_NT-10.0-22631", "CYGWIN_NT-10.0"],
)
def test_a_windows_shell_is_told_to_use_wsl_before_anything_happens(
    tmp_path: Path, kernel: str
) -> None:
    done, calls = _install(tmp_path, kernel)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "use WSL 2" in done.stderr, done.stdout + done.stderr
    assert "https://docs.opentranscribe.app/docs/installation/windows-wsl\n" in done.stderr
    assert WSL_PAGE.is_file(), "the message links to a docs page that does not exist"
    assert calls == "", "nothing is downloaded or asked of Docker"
    assert not (tmp_path / "opentranscribe").exists()


def test_wsl_and_linux_pass_the_check(tmp_path: Path) -> None:
    """WSL's ``uname -s`` is ``Linux``: the installer goes on to check its dependencies (the Docker
    stub then stops it)."""
    done, calls = _install(tmp_path, "Linux")
    assert "use WSL 2" not in done.stdout + done.stderr, done.stdout + done.stderr
    assert "Detected: Linux" in done.stdout, done.stdout + done.stderr
    assert "docker " in calls, (done.stdout, done.stderr, calls)


def test_help_still_answers_in_a_windows_shell(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uname").write_text("#!/bin/bash\necho MINGW64_NT-10.0\n")
    (bin_dir / "uname").chmod(0o755)
    done = subprocess.run(
        ["bash", str(INSTALLER), "--help"],
        capture_output=True,
        text=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path)},
        cwd=tmp_path,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0 and "Usage:" in done.stdout, done.stdout + done.stderr
