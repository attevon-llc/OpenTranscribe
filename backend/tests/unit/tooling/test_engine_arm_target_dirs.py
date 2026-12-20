"""The engine arms that run beside each other never share a cargo target dir (speed plan item 2).

Two things made leg 1.1e take 21 minutes, 14.5 of them in rustdoc:

* the ``doc`` arm documents the whole workspace once per feature leg, and the legs share one
  ``doc/`` output dir, so each leg's features invalidated the last one's output and every leg
  re-documented every crate, every run;
* the arms were one serial leg, so the slow ones could not overlap. Cargo takes a lock on a target
  dir for the whole build (doc.rust-lang.org/cargo/guide/build-cache.html), so arms run as
  separate pipeline legs only help if each owns its dir.

So the script keeps ``$CARGO_TARGET_DIR`` for the lint arms (clippy, check; ``patched`` has its own
``-patched`` sibling), gives ``test`` ``<dir>/arm-test`` and gives every doc leg ``<dir>/doc-<leg>``.
The commands and flags are untouched, which ``test_engine_test_gate_nextest.py`` and
``test_engine_gates_wired.py`` keep proving. The real script runs against a stub ``cargo`` that
records the target dir, ``RUSTDOCFLAGS`` and arguments of each call, so nothing compiles.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / "scripts/engine/engine-cargo-hook.sh"


class Call(NamedTuple):
    target_dir: str
    rustdocflags: str
    args: str


def _feature_leg_count() -> int:
    block = re.search(r"^FEATURE_LEGS=\((.*?)^\)", SCRIPT.read_text(encoding="utf-8"), re.M | re.S)
    assert block, "engine-cargo-hook.sh has no FEATURE_LEGS array"
    return len(re.findall(r'^\s*"', block.group(1), re.M))


def _run(tmp_path: Path, arm: str) -> list[Call]:
    """Run ``<arm>`` against stub cargo tools; return every cargo call it made."""
    root = tmp_path / "repo"
    for rel in (
        "scripts/engine/engine-cargo-hook.sh",
        "scripts/release-tests/lib/main-checkout.sh",
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, root / rel)
    (root / "engine").mkdir(exist_ok=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    log = tmp_path / "cargo.log"
    log.unlink(missing_ok=True)
    stub = (
        "#!/bin/sh\n"
        f'printf \'%s\\t%s\\t%s\\n\' "$CARGO_TARGET_DIR" "${{RUSTDOCFLAGS-}}" "$*" >> "{log}"\n'
    )
    (bin_dir / "cargo").write_text(stub)
    (bin_dir / "cargo").chmod(0o755)
    (bin_dir / "cargo-nextest").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "cargo-nextest").chmod(0o755)
    for tool in ("git", "dirname", "sed"):
        link = bin_dir / tool
        if not link.exists():
            link.symlink_to(shutil.which(tool) or pytest.fail(f"{tool} not on PATH"))
    env = {
        "PATH": str(bin_dir),
        "CARGO_TARGET_DIR": str(tmp_path / "target"),
        "OT_ENGINE_TEST_FFMPEG": "/nonexistent/ffmpeg",
        "HOME": str(tmp_path),
    }
    done = subprocess.run(
        [str(root / "scripts/engine/engine-cargo-hook.sh"), arm],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return [Call(*line.split("\t")) for line in log.read_text().splitlines()]


def _dirs(calls: list[Call]) -> set[str]:
    return {c.target_dir for c in calls}


def test_the_doc_arm_documents_each_feature_leg_into_its_own_dir(tmp_path: Path) -> None:
    calls = _run(tmp_path, "doc")
    base = str(tmp_path / "target")
    assert len(calls) == 1 + _feature_leg_count(), calls
    assert len(_dirs(calls)) == len(calls), f"two doc legs share a dir: {calls}"
    assert all(d.startswith(base + "/doc-") for d in _dirs(calls)), _dirs(calls)


def test_the_doc_arm_keeps_every_flag(tmp_path: Path) -> None:
    calls = _run(tmp_path, "doc")
    assert len(calls) == 1 + _feature_leg_count(), calls
    assert {c.rustdocflags for c in calls} == {"-D warnings"}
    assert all(c.args.startswith("doc ") for c in calls), calls
    assert all("--no-deps" in c.args.split() and "--locked" in c.args.split() for c in calls)


def test_a_doc_leg_gets_the_same_dir_every_run(tmp_path: Path) -> None:
    """Warm reuse is the point: a dir named after the run (pid, time) would never be warm."""
    first = _dirs(_run(tmp_path, "doc"))
    second = _dirs(_run(tmp_path, "doc"))
    assert first == second
    assert str(tmp_path / "target" / "doc-workspace") in first, first


def test_the_test_arm_builds_in_its_own_dir(tmp_path: Path) -> None:
    calls = _run(tmp_path, "test")
    assert len(calls) == 4, calls
    assert _dirs(calls) == {str(tmp_path / "target" / "arm-test")}
    assert [c.args.split()[0:2] for c in calls] == [
        ["nextest", "run"],
        ["test", "--doc"],
        ["nextest", "run"],
        ["test", "--doc"],
    ]


@pytest.mark.parametrize("arm", ["clippy", "check"])
def test_the_lint_arms_keep_the_main_target_dir(tmp_path: Path, arm: str) -> None:
    assert _dirs(_run(tmp_path, arm)) == {str(tmp_path / "target")}


def test_arms_that_run_in_separate_legs_never_share_a_target_dir(tmp_path: Path) -> None:
    """The deciding property: lint, test and doc each hold their own cargo lock."""
    lint = _dirs(_run(tmp_path, "clippy")) | _dirs(_run(tmp_path, "check"))
    test = _dirs(_run(tmp_path, "test"))
    doc = _dirs(_run(tmp_path, "doc"))
    assert not (lint & test) and not (lint & doc) and not (test & doc), (lint, test, doc)
