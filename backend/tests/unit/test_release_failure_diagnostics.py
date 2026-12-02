"""A failed rehearsal upload dumps the logs of EVERY worker, the API and the mock providers.

The 2026-12-02 rehearsal's lite scenario failed in its cloud ASR step, and the failure dump
tailed a fixed list of four containers that did not include the cloud ASR worker or the mock
ASR service, so the one record of the failure said nothing about where it happened.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
API_CLIENT = REPO_ROOT / "scripts" / "release-tests" / "lib" / "api-client.sh"

RUNNING = [
    "opentranscribe-backend",
    "opentranscribe-celery-cpu-worker",
    "opentranscribe-celery-cloud-asr-worker",
    "opentranscribe-mock-asr",
    "opentranscribe-postgres",
    "plex",
]


def _dump(tmp_path: Path) -> str:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    names = "\\n".join(RUNNING)
    (bindir / "docker").write_text(
        f'#!/bin/bash\nif [ "$1" = ps ]; then printf "{names}\\n"; exit 0; fi\n'
        'if [ "$1" = logs ]; then echo "LOG-OF ${@: -1}"; exit 0; fi\nexit 0\n'
    )
    (bindir / "curl").write_text("#!/bin/bash\nexit 7\n")
    for f in bindir.iterdir():
        f.chmod(0o755)
    script = f'source "{API_CLIENT}"; API_BASE=http://x/api; ac_dump_failure_diagnostics f-1'
    proc = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": f"{bindir}:/usr/bin:/bin"},
        timeout=30,
    )
    return proc.stdout + proc.stderr


def test_every_worker_the_api_and_the_mocks_are_dumped(tmp_path: Path) -> None:
    out = _dump(tmp_path)
    for name in (
        "opentranscribe-backend",
        "opentranscribe-celery-cpu-worker",
        "opentranscribe-celery-cloud-asr-worker",
        "opentranscribe-mock-asr",
    ):
        assert f"LOG-OF {name}" in out, out


def test_data_stores_and_unrelated_containers_are_not_dumped(tmp_path: Path) -> None:
    out = _dump(tmp_path)
    assert "LOG-OF opentranscribe-celery-cpu-worker" in out, out
    assert "LOG-OF opentranscribe-postgres" not in out
    assert "LOG-OF plex" not in out
