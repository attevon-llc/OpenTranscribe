"""A throwaway container of a locally built stack image must not claim the stack's compose project.

``docker compose build`` stamps ``com.docker.compose.project`` / ``service`` / ``version`` on the
image and a container inherits them, so ``verify_isolation``, ``compose-project.sh`` and the
test-artifact sweep counted a test's one-shot ``docker run opentranscribe-backend:latest`` as the
stack's own ``backend``. ``scripts/lib/compose_labels.py`` (Python) and
``scripts/lib/compose-labels.sh`` (shell) turn the inherited labels into empty ones. These tests
pin both helpers with a ``docker`` stand-in, and pin that every site that runs such an image uses
one of them (a new site that forgets fails here, not on a live stack).
"""

from __future__ import annotations

import os
import re
import shlex
import stat
import subprocess
from pathlib import Path

import pytest

from tests import docker_ops

_REPO = Path(__file__).resolve().parents[3]
_SH = _REPO / "scripts" / "lib" / "compose-labels.sh"

_LISTING = (
    "com.docker.compose.project\ttranscribe-app\n"
    "com.docker.compose.service\tbackend\n"
    "com.docker.compose.version\t5.8.1\n"
    "com.docker.compose.config-hash\t\n"
    "org.opencontainers.image.title\tOpenTranscribe\n"
)
_BLANKED = [
    "--label",
    "com.docker.compose.project=",
    "--label",
    "com.docker.compose.service=",
    "--label",
    "com.docker.compose.version=",
]


def _docker_on_path(tmp_path: Path, body: str) -> dict[str, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = bindir / "docker"
    stub.write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    return {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}


def _listing_stub(tmp_path: Path, listing: str = _LISTING) -> dict[str, str]:
    path = tmp_path / "labels.txt"
    path.write_text(listing, encoding="utf-8")
    return _docker_on_path(tmp_path, f"cat {path}")


def test_python_helper_blanks_exactly_the_non_empty_compose_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key, value in _listing_stub(tmp_path).items():
        monkeypatch.setenv(key, value)
    # an empty-valued compose label is already "not a member"; other labels are never touched
    assert docker_ops.no_compose_identity("img:tag") == _BLANKED


def test_python_helper_has_nothing_to_blank_on_an_unlabelled_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _listing_stub(tmp_path, "org.opencontainers.image.title\tx\n")
    monkeypatch.setenv("PATH", env["PATH"])
    assert docker_ops.no_compose_identity("img:tag") == []


def test_python_helper_refuses_an_image_it_cannot_inspect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _docker_on_path(tmp_path, "exit 1")
    monkeypatch.setenv("PATH", env["PATH"])
    with pytest.raises(subprocess.CalledProcessError):
        docker_ops.no_compose_identity("img:tag")


def _shell(script: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", f"set -euo pipefail; source {shlex.quote(str(_SH))}; {script}"],
        env=env, capture_output=True, text=True, check=False, timeout=30,
    )  # fmt: skip


def test_shell_helper_builds_the_same_flags(tmp_path: Path) -> None:
    proc = _shell(
        'cl_blank_label_args a img:tag; printf "%s\\n" "${a[@]}"', _listing_stub(tmp_path)
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == _BLANKED


def test_shell_helper_fails_closed_when_the_image_cannot_be_inspected(tmp_path: Path) -> None:
    proc = _shell(
        "cl_blank_label_args a img:tag; echo unreachable", _docker_on_path(tmp_path, "exit 1")
    )
    assert proc.returncode == 1
    assert "unreachable" not in proc.stdout


_SITES = {
    "backend/tests/integration/test_scheduled_backup_restore_roundtrip.py": "no_compose_identity(",
    "backend/tests/integration/test_chown_scripts_real_tree.py": "no_compose_identity(",
    "scripts/lib/gate-container.sh": "cl_blank_label_args",
    "scripts/release-tests/test-cold-model-download.sh": "cl_blank_label_args",
    "scripts/release/image_parity.py": "blank_label_args(",
}


@pytest.mark.parametrize(("path", "marker"), sorted(_SITES.items()))
def test_every_run_of_a_locally_built_stack_image_blanks_its_compose_labels(
    path: str, marker: str
) -> None:
    text = (_REPO / path).read_text(encoding="utf-8")
    assert marker in text, f"{path} runs a stack image with a plain `docker run`"


def test_the_run_sites_are_all_named_deterministically() -> None:
    """A one-shot container with a docker-chosen name (`tender_kowalevski`) cannot be matched by
    the artifact sweep or an anchored lookup; every site passes `--name` with a registered shape."""
    from importlib import util

    spec = util.spec_from_file_location(
        "sweep", _REPO / "scripts" / "lib" / "test_artifact_sweep.py"
    )
    assert spec and spec.loader
    sweep = util.module_from_spec(spec)
    spec.loader.exec_module(sweep)
    for name in ("ot-restore600-gpgprobe-0123456789ab", "ot-restore600-pgdump-0123456789ab",
                 "ot-chown-idprobe-0123456789ab"):  # fmt: skip
        assert sweep.match_spec(name, sweep.TEST_CONTAINER_SPECS) is not None, name
    for path in (
        "backend/tests/integration/test_scheduled_backup_restore_roundtrip.py",
        "backend/tests/integration/test_chown_scripts_real_tree.py",
    ):
        text = (_REPO / path).read_text(encoding="utf-8")
        assert re.search(r'"--name",\n\s+f"ot-', text), path
