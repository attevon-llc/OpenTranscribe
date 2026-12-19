"""``install-offline-package.sh`` loads the image tars with bounded concurrency (pipeline plan I-5).

``docker load`` ran once per tar, one after the other. It now runs ``OT_OFFLINE_LOAD_JOBS`` at a
time (default 3). ``docker`` is a stub that logs the start and end of each load, so no image is
loaded: the tests pin the bound, that every tar is loaded exactly once, and that a failed load
exits 1 naming its tar instead of being lost in the background.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from tests.unit.support._shell_extract import REPO_ROOT
from tests.unit.support._shell_extract import extract_function

OFFLINE_INSTALLER = REPO_ROOT / "scripts" / "ops" / "install-offline-package.sh"
TARS = [f"img{n}.tar" for n in range(8)]


def _run(
    tmp_path: Path, env: dict[str, str] | None = None, fail: str = ""
) -> tuple[int, str, list[str]]:
    images = tmp_path / "pkg" / "docker-images"
    images.mkdir(parents=True)
    for name in TARS:
        (images / name).write_text("")
    stub = tmp_path / "bin" / "docker"
    stub.parent.mkdir()
    stub.write_text(
        "#!/bin/bash\n"
        f'log="{tmp_path}/events"\n'
        'case "$1" in\n'
        "  load)\n"
        '    f="$(basename "$3")"; echo "start $f" >> "$log"; sleep 0.3\n'
        f'    if [ "$f" = "{fail}" ]; then echo "no space left" >&2; exit 1; fi\n'
        '    echo "end $f" >> "$log" ;;\n'
        "esac\n"
    )
    stub.chmod(0o755)
    funcs = "\n".join(
        extract_function(OFFLINE_INSTALLER, n)
        for n in ("reap_oldest_image_load", "load_docker_images")
    )
    script = f"""
set -euo pipefail
RED=''; GREEN=''; BLUE=''; NC=''
print_header() {{ :; }}; print_info() {{ echo "INFO $*"; }}; print_success() {{ echo "OK $*"; }}
print_warning() {{ echo "WARN $*"; }}; print_error() {{ echo "ERR $*"; }}
SCRIPT_DIR="{tmp_path}/pkg"
LOAD_PIDS=(); LOAD_FILES=(); LOAD_ERRS=(); LOAD_FAILED=(); LOAD_DONE=0; LOAD_TOTAL=0; LOAD_NEXT=0
{funcs}
load_docker_images
"""
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{stub.parent}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
            **(env or {}),
        },
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )
    events = (tmp_path / "events").read_text().splitlines()
    return done.returncode, done.stdout + done.stderr, events


def _peak(events: list[str]) -> int:
    running = peak = 0
    for line in events:
        running += 1 if line.startswith("start ") else -1
        peak = max(peak, running)
    return peak


def test_three_images_load_at_a_time_and_each_exactly_once(tmp_path: Path) -> None:
    rc, out, events = _run(tmp_path)
    assert rc == 0, out
    assert _peak(events) == 3
    assert sorted(e.split()[1] for e in events if e.startswith("start ")) == TARS
    assert "All Docker images loaded successfully" in out


def test_the_job_count_is_bounded_by_the_variable(tmp_path: Path) -> None:
    rc, out, events = _run(tmp_path, {"OT_OFFLINE_LOAD_JOBS": "1"})
    assert rc == 0, out
    assert _peak(events) == 1


def test_a_bad_job_count_is_reported_and_replaced_by_the_default(tmp_path: Path) -> None:
    rc, out, events = _run(tmp_path, {"OT_OFFLINE_LOAD_JOBS": "many"})
    assert rc == 0, out
    assert "OT_OFFLINE_LOAD_JOBS='many'" in out
    assert _peak(events) == 3


def test_a_failed_load_exits_1_naming_its_tar_and_starts_no_new_load(tmp_path: Path) -> None:
    """Must fire: a failure in a background load nobody waits on would install a package with a
    missing image."""
    rc, out, events = _run(tmp_path, fail="img1.tar")
    assert rc == 1, out
    assert "Docker image load failed:" in out and "img1.tar" in out, out
    assert "no space left" in out, "the daemon's own message is shown"
    assert "All Docker images loaded successfully" not in out
    started = [e.split()[1] for e in events if e.startswith("start ")]
    assert len(started) < len(TARS), started
