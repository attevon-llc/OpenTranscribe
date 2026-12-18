"""``scripts/test/stack-images.py``: the record that lets a later stack start prove it runs the images
the test wave tested (owner rule: build once, every check runs against those images).

Driven with a fake ``docker`` on PATH that answers ``ps`` and ``inspect`` from fixed tables; the
stack is named with ``--project`` so no real compose project or daemon is read.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
TOOL = REPO_ROOT / "scripts" / "test" / "stack-images.py"

FAKE_DOCKER = """#!/bin/bash
case "$1" in
  ps) cat "${FAKE_PS:?}" ;;
  inspect) grep -P "^${@: -1}\\t" "${FAKE_IDS:?}" | cut -f2 ;;
esac
"""


def _world(tmp_path: Path, rows: list[tuple[str, str, str, str]]) -> dict[str, str]:
    """rows: (container id, service, image ref, image id)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "docker").write_text(FAKE_DOCKER, encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)
    ps = tmp_path / "ps.txt"
    ps.write_text("".join(f"{c}\t{s}\t{r}\n" for c, s, r, _ in rows), encoding="utf-8")
    ids = tmp_path / "ids.txt"
    ids.write_text("".join(f"{c}\t{i}\n" for c, _, _, i in rows), encoding="utf-8")
    return {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_PS": str(ps),
        "FAKE_IDS": str(ids),
    }


def _tool(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(TOOL), *args], capture_output=True, text=True, env=env, timeout=60
    )


WAVE = [
    ("c1", "backend", "opentranscribe-backend:otfresh-gs", "sha256:back"),
    ("c2", "celery-worker", "opentranscribe-backend:otfresh-gs", "sha256:back"),
    ("c3", "ot-engine", "opentranscribe-engine:otfresh-gs", "sha256:eng"),
    ("c4", "mock-llm", "mock-llm:1", "sha256:mock"),
]


def test_record_then_assert_on_the_same_images_passes(tmp_path: Path) -> None:
    env = _world(tmp_path, WAVE)
    out = tmp_path / "wave" / "images.tsv"
    rec = _tool(env, "record", "--project", "otfresh-gs", "--out", str(out))
    assert rec.returncode == 0, rec.stderr
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# project=otfresh-gs sha=")
    assert "backend\tsha256:back\topentranscribe-backend:otfresh-gs" in text
    # The soak starts without the mock overlay: not a failure, but listed.
    (tmp_path / "soak").mkdir()
    soak = _world(tmp_path / "soak", WAVE[:3])
    res = _tool(soak, "assert", "--project", "otfresh-gs", "--in", str(out))
    assert res.returncode == 0, res.stdout + res.stderr
    assert "ABSENT    mock-llm" in res.stdout


def test_a_rebuilt_backend_is_a_mismatch(tmp_path: Path) -> None:
    env = _world(tmp_path, WAVE)
    out = tmp_path / "images.tsv"
    assert _tool(env, "record", "--project", "p", "--out", str(out)).returncode == 0
    (tmp_path / "soak").mkdir()
    rebuilt = [(c, s, r, "sha256:new" if s == "backend" else i) for c, s, r, i in WAVE]
    res = _tool(_world(tmp_path / "soak", rebuilt), "assert", "--project", "p", "--in", str(out))
    assert res.returncode == 1
    assert "MISMATCH  backend" in res.stdout


def test_a_required_service_that_is_not_running_is_not_measured(tmp_path: Path) -> None:
    env = _world(tmp_path, WAVE)
    out = tmp_path / "images.tsv"
    assert _tool(env, "record", "--project", "p", "--out", str(out)).returncode == 0
    (tmp_path / "soak").mkdir()
    no_engine = [row for row in WAVE if row[1] != "ot-engine"]
    res = _tool(_world(tmp_path / "soak", no_engine), "assert", "--project", "p", "--in", str(out))
    assert res.returncode == 3
    assert "ot-engine" in res.stdout


def test_no_stack_is_not_measured_never_a_pass(tmp_path: Path) -> None:
    env = _world(tmp_path, [])
    res = _tool(env, "record", "--project", "p", "--out", str(tmp_path / "x.tsv"))
    assert res.returncode == 3
    assert not (tmp_path / "x.tsv").exists()


def test_one_service_on_two_images_refuses_to_record(tmp_path: Path) -> None:
    rows = [*WAVE, ("c5", "celery-worker", "opentranscribe-backend:other", "sha256:other")]
    res = _tool(
        _world(tmp_path, rows), "record", "--project", "p", "--out", str(tmp_path / "x.tsv")
    )
    assert res.returncode == 3
    assert "two images" in res.stderr
