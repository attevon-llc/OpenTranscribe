"""``setup-opentranscribe.sh`` pulls the model-download images first, then the rest while models download.

The download runs one-shot containers of the engine and backend images, so those come down in the
foreground. Every other image is pulled in the background during the model download and collected
afterwards (pipeline plan I-1). ``docker`` is a stub that logs each call with its phase, so no image
is pulled and no network is touched. Pinned here: the downloader images exist before the download
starts, the background pull overlaps the download, no image is pulled twice, and a failed
background pull is reported by image name and does not pass for success.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from tests.unit.support._shell_extract import INSTALLER
from tests.unit.support._shell_extract import extract_function

DOWNLOADER_IMAGES = ["hub/opentranscribe-backend:v1", "hub/opentranscribe-engine:v1"]
REST = ["hub/opentranscribe-frontend:v1", "redis:7", "postgres:17", "quay.io/minio/minio:r1"]
FUNCTIONS = [
    "pull_downloader_images",
    "pull_images_bounded",
    "start_background_image_pull",
    "finish_background_image_pull",
]


def _stub_docker(tmp_path: Path, fail: str = "", listing: bool = True) -> Path:
    stub = tmp_path / "bin" / "docker"
    stub.parent.mkdir(exist_ok=True)
    everything = "\\n".join([*DOWNLOADER_IMAGES, *REST])
    first = "\\n".join(DOWNLOADER_IMAGES)
    stub.write_text(
        "#!/bin/bash\n"
        f'log="{tmp_path}/events"\n'
        'case "$*" in\n'
        f'  *"config --images backend ot-engine"*) printf "{first}\\n" ;;\n'
        f'  *"config --images"*) {"printf " + chr(34) + everything + "\\n" + chr(34) if listing else "exit 1"} ;;\n'
        '  *" pull backend ot-engine"*) echo "compose-pull backend ot-engine" >> "$log" ;;\n'
        '  *" pull"*) echo "compose-pull ALL" >> "$log" ;;\n'
        "  pull\\ *)\n"
        '    echo "pull-start $2" >> "$log"; sleep 0.4\n'
        f'    if [ "$2" = "{fail}" ]; then echo "denied: $2" >&2; exit 1; fi\n'
        '    echo "pull-end $2" >> "$log" ;;\n'
        "esac\n"
    )
    stub.chmod(0o755)
    return stub


def _install(
    tmp_path: Path, fail: str = "", listing: bool = True
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    stub = _stub_docker(tmp_path, fail, listing)
    funcs = "\n".join(extract_function(INSTALLER, name) for name in FUNCTIONS)
    script = f"""
set -euo pipefail
print_header() {{ :; }}; print_info() {{ echo "INFO $*"; }}; print_success() {{ echo "OK $*"; }}
print_warning() {{ echo "WARN $*"; }}
INSTALL_COMPOSE=(docker compose -f docker-compose.yml -f deploy/compose/docker-compose.prod.yml)
DOWNLOADER_SERVICES=(backend ot-engine)
BACKGROUND_PULL_PID=""; BACKGROUND_PULL_LOG=""; BACKGROUND_PULL_FAILED=""
{funcs}
download_ai_models() {{ echo download-start >> "{tmp_path}/events"; sleep 0.1; echo download-end >> "{tmp_path}/events"; }}
pull_downloader_images || true
start_background_image_pull || true
download_ai_models
finish_background_image_pull && echo FINISH_RC:0 || echo FINISH_RC:1
echo finish-done >> "{tmp_path}/events"
"""
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{stub.parent}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
        },
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )
    events = (tmp_path / "events").read_text().splitlines()
    return done, events


def test_the_downloader_images_exist_before_the_download_starts(tmp_path: Path) -> None:
    done, events = _install(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert events.index("compose-pull backend ot-engine") < events.index("download-start"), events


def test_the_rest_pulls_during_the_download_and_is_collected_before_the_summary(
    tmp_path: Path,
) -> None:
    done, events = _install(tmp_path)
    ends = [i for i, e in enumerate(events) if e.startswith("pull-end ")]
    assert len(ends) == len(REST), events
    assert events.index("download-start") < min(
        i for i, e in enumerate(events) if e.startswith("pull-start ")
    ), events
    assert max(ends) < events.index("finish-done"), events
    assert "FINISH_RC:0" in done.stdout, done.stdout


def test_no_image_is_pulled_twice(tmp_path: Path) -> None:
    _, events = _install(tmp_path)
    pulled = [e.split()[1] for e in events if e.startswith("pull-start ")]
    assert sorted(pulled) == sorted(REST), pulled
    assert not set(pulled) & set(DOWNLOADER_IMAGES), pulled


def test_a_failed_background_pull_is_named_and_is_a_failure(tmp_path: Path) -> None:
    """Must fire: a swallowed background failure printed "pulled successfully" for an image that was refused."""
    done, events = _install(tmp_path, fail="quay.io/minio/minio:r1")
    assert "FINISH_RC:1" in done.stdout, done.stdout
    assert "quay.io/minio/minio:r1" in done.stdout, done.stdout
    assert "Docker images pulled successfully" not in done.stdout, done.stdout
    assert "download-end" in events, "the model download must still run"


def test_an_unreadable_image_list_falls_back_to_the_whole_pull_in_the_background(
    tmp_path: Path,
) -> None:
    done, events = _install(tmp_path, listing=False)
    assert events.count("compose-pull ALL") == 1, events
    assert events.index("download-start") < events.index("finish-done")
    assert "FINISH_RC:0" in done.stdout, done.stdout
