"""``release.sh`` reuses a test, scan or rehearse stage that passed on the same content key.

``run_stage()`` and the helpers it calls are extracted from ``scripts/release/release.sh`` and run
in a committed scratch repository holding the real ``scripts/pipeline/cache.py``, a stub stage
script that counts its runs, ``.release/<v>/legs.tsv`` and fake ``docker``/``nvidia-smi``/``node``
on PATH (so the environment fingerprint is fixed and changeable). A reused stage is recorded
``status=done`` with ``reused_from=<when it ran>``; anything that could make the earlier pass
stale (content, images, tools, a dirty tree, a failure, a waived rehearsal, ``--no-reuse``) runs
the stage.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
RELEASE_SH = REPO_ROOT / "scripts" / "release" / "release.sh"
FUNCTIONS = (
    "ledger_record",
    "stage_script",
    "stage_env_classes",
    "stage_reuse_key",
    "stage_reused_from",
    "run_stage",
)
_GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
_LEGS = "backend\tr/backend\tlinux/amd64\tr/backend:v1-cuda-amd64\tsha256:aa\n"
_FAKE_TOOL = '#!/bin/bash\ncat "$(dirname "$0")/version"\n'


def _function(name: str) -> str:
    out = subprocess.run(
        ["sed", "-n", f"/^{name}() {{/,/^}}/p", str(RELEASE_SH)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.strip(), f"{name}() not found in release.sh"
    return out


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        [*_GIT, *args], cwd=root, capture_output=True, text=True, check=True, timeout=60
    ).stdout.strip()


class Release:
    """A scratch repo whose ``stage`` script appends to ``runs`` and exits ``code``."""

    def __init__(self, tmp_path: Path, stage: str = "test", code: int = 0) -> None:
        self.stage = stage
        self.runs = tmp_path / "runs.log"
        self.root = tmp_path / "repo"
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for tool in ("docker", "nvidia-smi", "node", "trivy", "grype"):
            (self.bin / tool).write_text(_FAKE_TOOL)
            (self.bin / tool).chmod(0o755)
        (self.bin / "version").write_text("fake 1.0\n")
        release = self.root / "scripts" / "release"
        release.mkdir(parents=True)
        (self.root / "scripts" / "pipeline").mkdir()
        shutil.copy(
            REPO_ROOT / "scripts" / "pipeline" / "cache.py", self.root / "scripts" / "pipeline"
        )
        shutil.copy(RELEASE_SH, release)
        script = {"test": "60-test.sh", "scan": "50-scan.sh", "rehearse": "65-rehearse.sh"}[stage]
        stub = release / script
        stub.write_text(f"#!/bin/bash\necho run >> {self.runs}\nexit {code}\n")
        stub.chmod(0o755)
        (self.root / ".gitignore").write_text(".release/\n")
        _git(self.root, "init", "-q")
        _git(self.root, "add", "-A")
        _git(self.root, "commit", "-q", "-m", "scratch")
        self.legs = self.root / ".release" / "v1" / "legs.tsv"
        self.legs.parent.mkdir(parents=True)
        self.legs.write_text(_LEGS)
        self.ledger = self.root / ".release" / "v1" / "steps" / stage

    def run(self, **env: str) -> subprocess.CompletedProcess[str]:
        lines = [
            "set -euo pipefail",
            "EXIT_GATE=1; EXIT_MISUSE=2; EXIT_PRECONDITION=3; EXIT_ABORT=4",
            'EXTERNAL_STAGES="tag publish promote finish"',
            'REUSABLE_STAGES="test scan rehearse"',
            "declare -A FORCE_REASON=()",
            f'SCRIPT_DIR="{self.root}/scripts/release"; REPO_ROOT="{self.root}"',
            'ledger_dir() { echo "$REPO_ROOT/.release/${1:?version}"; }',
            'for f in tag_log tag_ok tag_err tag_warn; do eval "$f() { echo \\"$f: \\$*\\" >&2; }"; done',
            *map(_function, FUNCTIONS),
            f'cd "{self.root}"',
            f"rc=0; run_stage v1 {self.stage} || rc=$?; echo RC=$rc",
        ]
        return subprocess.run(
            ["bash", "-c", "\n".join(lines)],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=120,
            env={
                "PATH": f"{self.bin}:/usr/bin:/bin",
                "HOME": os.environ.get("HOME", "/nonexistent"),
                "USER": "t",
                "OT_RESULT_CACHE_DIR": str(self.root.parent / "store"),
                **env,
            },
        )

    def count(self) -> int:
        return len(self.runs.read_text().splitlines()) if self.runs.exists() else 0

    def entry(self) -> dict[str, str]:
        return dict(
            line.split("=", 1) for line in self.ledger.read_text().splitlines() if "=" in line
        )


def _ok(done: subprocess.CompletedProcess[str]) -> None:
    assert "RC=0" in done.stdout, done.stdout + done.stderr


@pytest.mark.parametrize("stage", ["test", "scan", "rehearse"])
def test_a_pass_on_the_same_content_is_reused_and_says_from_when(
    tmp_path: Path, stage: str
) -> None:
    r = Release(tmp_path, stage)
    _ok(r.run())
    first = r.entry()
    assert r.count() == 1 and first["status"] == "done"
    assert len(first["key"]) == 64 and "reused_from" not in first

    second = r.run()
    _ok(second)
    assert r.count() == 1, "a reused stage must not run again"
    entry = r.entry()
    assert entry["status"] == "done" and entry["key"] == first["key"]
    assert entry["reused_from"] == first["when"]
    assert "REUSED" in second.stderr

    _ok(r.run())
    assert r.count() == 1 and r.entry()["reused_from"] == first["when"], "points at the real run"


@pytest.mark.parametrize(
    "change", ["no-reuse", "image", "content", "tool", "dirty"], ids=lambda c: c
)
def test_anything_that_could_make_the_pass_stale_runs_the_stage(
    tmp_path: Path, change: str
) -> None:
    r = Release(tmp_path)
    _ok(r.run())
    env: dict[str, str] = {}
    if change == "no-reuse":
        env["RELEASE_NO_REUSE"] = "1"
    elif change == "image":
        r.legs.write_text(_LEGS.replace("sha256:aa", "sha256:bb"))
    elif change == "content":
        (r.root / "new.txt").write_text("x\n")
        _git(r.root, "add", "new.txt")
        _git(r.root, "commit", "-q", "-m", "content")
    elif change == "tool":
        (r.bin / "version").write_text("fake 2.0\n")
    else:
        (r.root / "stray.txt").write_text("uncommitted\n")
    _ok(r.run(**env))
    assert r.count() == 2
    entry = r.entry()
    assert "reused_from" not in entry
    if change in ("no-reuse", "dirty"):
        assert "key" not in entry, "a run with no key records none"


def test_a_failed_stage_records_no_key_and_runs_again(tmp_path: Path) -> None:
    r = Release(tmp_path, code=1)
    for _ in range(2):
        assert "RC=1" in r.run().stdout
        assert r.entry()["status"] == "failed" and "key" not in r.entry()
    assert r.count() == 2


def test_a_waived_rehearsal_is_never_reused_as_a_run_one(tmp_path: Path) -> None:
    r = Release(tmp_path, "rehearse")
    _ok(r.run(OT_PATCH_SKIP_REASON="patch"))
    assert r.entry()["detail"].startswith("patch-rehearsal-waived") and "key" not in r.entry()
    _ok(r.run(OT_PATCH_SKIP_REASON="patch"))
    assert r.count() == 2


def test_a_missing_legs_file_runs_the_stage(tmp_path: Path) -> None:
    r = Release(tmp_path)
    r.legs.unlink()
    for _ in range(2):
        _ok(r.run())
    assert r.count() == 2 and "key" not in r.entry()


def test_only_test_scan_and_rehearse_are_reusable() -> None:
    text = RELEASE_SH.read_text()
    assert 'REUSABLE_STAGES="test scan rehearse"' in text
    assert "--no-reuse)" in text and "export RELEASE_NO_REUSE=1" in text
