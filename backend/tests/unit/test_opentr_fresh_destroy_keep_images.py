"""``opentr.sh fresh-destroy <name> --keep-images`` keeps the deployment's image tags.

A fresh DATABASE is legitimately needed again (the first-run wizard test needs a never-initialised
stack); the images are not. Without this option the release ``test`` stage and the GPU soak deleted
``*:otfresh-<name>`` on every teardown and rebuilt them on the next start, against the owner rule
"build once, check against those images". Runs the REAL dispatch arm and ``fresh_destroy`` with a
fake ``docker`` that lists one project-scoped tag and records every call.
"""

from __future__ import annotations

import os
import re
import subprocess
import textwrap
from pathlib import Path

from tests.unit.tooling._opentr_source import dispatch_arm
from tests.unit.tooling._opentr_source import opentr_text

REPO_ROOT = Path(__file__).resolve().parents[3]
OPENTR_SH = REPO_ROOT / "opentr.sh"

FAKE_DOCKER = """\
#!/bin/bash
echo "$*" >> "${FAKE_DOCKER_LOG:?}"
if [ "$1" = images ]; then echo "opentranscribe-backend:otfresh-ki"; fi
exit 0
"""


def _block(pattern: str) -> str:
    match = re.search(pattern, opentr_text(), re.MULTILINE | re.DOTALL)
    assert match, f"no match for {pattern!r} in opentr.sh"
    return match.group(0) if pattern.startswith("^fresh_destroy") else match.group(1)


def _destroy(tmp_path: Path, *args: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER, encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)
    log = tmp_path / "docker.log"
    log.write_text("", encoding="utf-8")
    script = textwrap.dedent(f"""
        set -uo pipefail
        fresh_sanitize_name() {{ echo "$1"; }}
        fresh_project_name() {{ echo "otfresh-$1"; }}
        fresh_compose_chain() {{ echo ""; }}
        ot_drain_gpu_workers() {{ :; }}
        FRESH_OVERLAY_DIR="{tmp_path / "overlays"}"
        source "{REPO_ROOT}/scripts/lib/fresh-images.sh"
        {_block(r"^fresh_destroy\(\) \{.*?^\}\n")}
        set -- fresh-destroy {" ".join(args)}
        {dispatch_arm("fresh-destroy")}
    """)
    proc = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_DOCKER_LOG": str(log),
        },
        timeout=60,
    )
    return proc, log.read_text(encoding="utf-8").splitlines()


def test_default_destroy_untags_the_project_images(tmp_path: Path) -> None:
    proc, calls = _destroy(tmp_path, "ki", "--yes")
    assert any(c.startswith("rmi opentranscribe-backend:otfresh-ki") for c in calls), calls
    assert "image tags to remove" in proc.stdout


def test_keep_images_destroys_the_stack_but_not_its_images(tmp_path: Path) -> None:
    proc, calls = _destroy(tmp_path, "ki", "--yes", "--keep-images")
    assert any(" down " in f" {c} " for c in calls), f"the stack itself must still go: {calls}"
    assert not any(c.startswith("rmi") for c in calls), calls
    assert "KEPT (--keep-images)" in proc.stdout


def test_keep_images_is_order_independent(tmp_path: Path) -> None:
    _, calls = _destroy(tmp_path, "--keep-images", "ki", "--yes")
    assert not any(c.startswith("rmi") for c in calls), calls
    assert any(" down " in f" {c} " for c in calls), calls
