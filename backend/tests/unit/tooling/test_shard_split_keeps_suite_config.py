"""A sharded run keeps its suite's own pytest config, wherever the durations file lives (D-055).

pytest picks the rootdir and the ini file BEFORE it loads plugins, from every free argument that
names an existing path (``_pytest/config/findpaths.py``: ``determine_setup`` /
``get_dirs_from_args``). ``--durations-path`` is pytest-split's option, unknown at that point, so
in the two-token form ``--durations-path <file>`` the file counts as a path argument. Once the
release pipeline had stored ``.test-matrix/durations/e2e-phase1.json`` the common ancestor of
``backend/tests/e2e/`` and that file was the repo root, whose ``pyproject.toml`` became the config:
its ``--strict-markers`` without the e2e markers made 50 e2e modules collection errors on every
shard of the 66-minute run, while the unsplit collect (no durations path) passed. The first run
of a fresh tree had no file yet, so it collected fine.

Both shard runners are driven here as the pipeline drives them, with a durations file that EXISTS
and sits in the repo outside the suite, and the real pytest collects with their argument lists.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import textwrap
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.unit.tooling.test_release_test_shard_runners import REPO
from tests.unit.tooling.test_release_test_shard_runners import _run_e2e
from tests.unit.tooling.test_store_durations_switch import _gate_args

pytestmark = pytest.mark.unit

BACKEND = REPO / "backend"
E2E_DIR = BACKEND / "tests" / "e2e"


@contextlib.contextmanager
def _scratch_in_repo() -> Iterator[Path]:
    """A scratch directory under the repo root but outside ``backend/``, as the pipeline's are.

    ``.test-matrix/durations`` and ``.release/<v>/shards/<s>/artifacts`` both live there. A path
    outside the repo would not reproduce the defect: the common ancestor is then ``/``, where
    pytest finds no config and falls back to searching from each argument.
    """
    scratch_root = REPO / ".claude" / "tmp"
    scratch_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="shard-split-config-", dir=scratch_root) as scratch:
        yield Path(scratch)


def _durations_file(scratch: Path) -> Path:
    path = scratch / "durations.json"
    path.write_text("{}", encoding="utf-8")
    return path


def _argv_logger(tmp_path: Path) -> Path:
    """A stand-in interpreter that logs each pytest argv as one JSON list (token boundaries kept)."""
    stub = tmp_path / "python-argv"
    stub.write_text(
        textwrap.dedent(f"""\
        #!{sys.executable}
        import json, os, sys
        from pathlib import Path
        argv = sys.argv[1:]
        if argv[:1] == ["-"]:
            os.execv(sys.executable, [sys.executable, *argv])
        with open({str(tmp_path / "calls")!r}, "a", encoding="utf-8") as log:
            log.write(json.dumps(argv) + "\\n")
        for arg in argv:
            if arg.startswith("--junitxml="):
                Path(arg.split("=", 1)[1]).write_text(
                    '<testsuites><testsuite skipped="0" tests="1"/></testsuites>'
                )
        """)
    )
    stub.chmod(0o755)
    return stub


def _collect(argv: list[str], cwd: Path, manifest: Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("E2E_", "OT_"))}
    env.update(PYTHONPATH=str(BACKEND), OT_SHARD_MANIFEST=str(manifest))
    return subprocess.run(
        [sys.executable, *argv, "--collect-only", "-p", "no:cacheprovider"],
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
        timeout=300,
        check=False,
    )


@pytest.mark.host_venv_only
@pytest.mark.parametrize("group", ["1/2", "2/2"])
def test_an_e2e_shard_collects_every_module_under_the_e2e_config(
    tmp_path: Path, group: str
) -> None:
    pytest.importorskip("playwright", reason="the e2e conftest imports playwright")
    with _scratch_in_repo() as scratch:
        # A shard's artifact directory is reused by the next run, so each phase's Playwright
        # --output directory already exists when pytest starts: as much a path as the durations.
        for phase in ("playwright-phase1", "playwright-phase1-collect"):
            (scratch / "art" / phase).mkdir(parents=True)
        env = {
            "E2E_PHASES": "phase1",
            "E2E_SPLIT": group,
            "E2E_DURATIONS_PATH": str(_durations_file(scratch)),
        }
        rc, calls, err = _run_e2e(scratch, env, python=_argv_logger(scratch))
        assert rc == 0, err
        reference, shard = (json.loads(c) for c in calls)
        assert "--splits" in shard and "--splits" not in reference, (reference, shard)
        for name, argv in (("reference", reference), ("shard", shard)):
            manifest = tmp_path / f"{name}.manifest"
            done = _collect(argv, REPO, manifest)
            out = done.stdout + done.stderr
            assert done.returncode == 0, f"{name} collection failed:\n{out[-4000:]}"
            assert "ERROR collecting" not in out and "not found in `markers`" not in out, out
            nodeids = manifest.read_text(encoding="utf-8").split()
            assert nodeids, f"the {name} collected nothing"
            # Rootdir backend/tests/e2e (its pytest.ini): node ids are relative to it, and the
            # shard manifests are compared with the reference's by node id.
            stray = [n for n in nodeids if not (E2E_DIR / n.split("::")[0]).is_file()]
            assert not stray, f"{name} node ids are not rootdir-relative: {stray[:3]}"


@pytest.mark.host_venv_only
def test_the_chat_and_visual_phases_collect_under_the_e2e_config_when_their_output_exists(
    tmp_path: Path,
) -> None:
    pytest.importorskip("playwright", reason="the e2e conftest imports playwright")
    with _scratch_in_repo() as scratch:
        for phase in ("playwright-chat", "playwright-visual"):
            (scratch / "art" / phase).mkdir(parents=True)
        rc, calls, err = _run_e2e(
            scratch, {"E2E_PHASES": "chat visual"}, python=_argv_logger(scratch)
        )
        assert rc == 0, err
        assert len(calls) == 2, calls
        for index, argv in enumerate(json.loads(c) for c in calls):
            done = _collect(argv, REPO, tmp_path / f"{index}.manifest")
            out = done.stdout + done.stderr
            assert done.returncode == 0, out[-4000:]
            assert f"rootdir: {E2E_DIR}\n" in out, out[:2000]


def test_the_live_lane_split_keeps_backend_pyproject_as_its_config(tmp_path: Path) -> None:
    """The gate's live lane runs from backend/; its durations file is under the repo root too."""
    own_file = str(Path(__file__).resolve().relative_to(BACKEND))
    with _scratch_in_repo() as scratch:
        args = _gate_args(tmp_path, None, str(_durations_file(scratch)))
        manifest = tmp_path / "live.manifest"
        done = _collect(["-m", "pytest", "-o", "addopts=", *args, own_file], BACKEND, manifest)
    out = done.stdout + done.stderr
    assert done.returncode == 0, out[-4000:]
    assert f"rootdir: {BACKEND}\n" in out, out[:2000]
    nodeids = manifest.read_text(encoding="utf-8").split()
    assert nodeids and all(n.startswith(f"{own_file}::") for n in nodeids), nodeids[:3]
