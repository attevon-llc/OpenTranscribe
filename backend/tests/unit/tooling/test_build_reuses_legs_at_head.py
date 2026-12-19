"""``release.sh build`` reuses the legs it already built at HEAD instead of rebuilding them.

A re-run rebuilt every leg and, with a wall-clock BUILD_TIME, gave each one a new image ID:
legs.tsv was rewritten and the scan, rehearse and test evidence recorded against the first
build silently stopped describing what would ship. The ``build-reuse``
block of ``scripts/release/40-build.sh`` is extracted verbatim and driven in a throwaway git
repository against a fake ``docker`` that answers ``image inspect <tag> --format {{.Id}}``
from a file.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
BUILD = REPO_ROOT / "scripts" / "release" / "40-build.sh"

FAKE_DOCKER = """#!/bin/bash
# image inspect <tag> --format '{{.Id}}'
[ "$1" = image ] && [ "$2" = inspect ] || exit 0
grep -P "^$3\\t" "${FAKE_IDS:?}" | cut -f2
"""


def _block() -> str:
    text = BUILD.read_text(encoding="utf-8")
    match = re.search(
        r"^# --- BEGIN build-reuse ---\n(.*?)^# --- END build-reuse ---", text, re.M | re.S
    )
    assert match, "build-reuse markers missing from 40-build.sh"
    return match.group(1)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.repo = tmp_path / "repo"
        self.repo.mkdir(parents=True)
        _git(self.repo, "init", "-q")
        (self.repo / "f.txt").write_text("a\n", encoding="utf-8")
        _git(self.repo, "add", "f.txt")
        _git(self.repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "c1")
        self.head = _git(self.repo, "rev-parse", "HEAD")
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        (self.bin / "docker").write_text(FAKE_DOCKER, encoding="utf-8")
        (self.bin / "docker").chmod(0o755)
        self.ids = tmp_path / "ids.tsv"
        self.legs = tmp_path / "legs.tsv"
        self.meta = tmp_path / "legs.meta"
        rows = [
            (
                "backend",
                "u/opentranscribe-backend",
                "linux/amd64",
                "u/opentranscribe-backend:v1-cuda-amd64",
                "sha256:aa",
            ),
            (
                "engine",
                "u/opentranscribe-engine",
                "linux/amd64",
                "u/opentranscribe-engine:v1-cuda-amd64",
                "sha256:bb",
            ),
        ]
        self.legs.write_text("".join("\t".join(r) + "\n" for r in rows), encoding="utf-8")
        self.ids.write_text("".join(f"{r[3]}\t{r[4]}\n" for r in rows), encoding="utf-8")
        self.write_meta(sha=self.head)

    def write_meta(
        self, *, sha: str, clean: str = "yes", host_only: str = "false", tree: str | None = None
    ) -> None:
        tree_line = "" if tree is None else f"tree={tree}\n"
        self.meta.write_text(
            f"sha={sha}\n{tree_line}clean={clean}\nhost_only={host_only}\n", encoding="utf-8"
        )

    def commit(self, *args: str) -> None:
        _git(self.repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", *args)

    def run(self, **env: str) -> tuple[int, str]:
        script = (
            "set -uo pipefail\n"
            + _block()
            + f'\nbuild_reuse_ok "{self.legs}" "{self.meta}"; rc=$?\necho "WHY=$build_reuse_why"; exit $rc\n'
        )
        proc = subprocess.run(
            ["bash", "-c", script],
            cwd=self.repo,
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "PATH": f"{self.bin}:{os.environ['PATH']}",
                "FAKE_IDS": str(self.ids),
                **env,
            },
            timeout=60,
        )
        return proc.returncode, proc.stdout + proc.stderr


def test_reuses_a_clean_build_at_head_whose_images_are_unchanged(tmp_path: Path) -> None:
    rc, out = World(tmp_path).run()
    assert rc == 0, out


def test_rebuilds_after_a_new_commit(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.write_meta(sha="0" * 40)
    rc, out = w.run()
    assert rc == 1 and "HEAD is" in out


def test_reuses_after_an_empty_commit_on_top_of_the_build(tmp_path: Path) -> None:
    """Same content, a descendant commit: the images are this tree's, and their revision label
    names an ancestor, which the rehearsal's provenance guard accepts."""
    w = World(tmp_path)
    w.write_meta(sha=w.head, tree=_git(w.repo, "rev-parse", "HEAD^{tree}"))
    w.commit("--allow-empty", "-m", "c2 (no content change)")
    rc, out = w.run()
    assert rc == 0, out


def test_rebuilds_after_a_commit_that_changes_content(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.write_meta(sha=w.head, tree=_git(w.repo, "rev-parse", "HEAD^{tree}"))
    (w.repo / "f.txt").write_text("b\n", encoding="utf-8")
    _git(w.repo, "add", "f.txt")
    w.commit("-m", "c2")
    rc, out = w.run()
    assert rc == 1 and "HEAD is" in out and "tree" in out


def test_rebuilds_a_rewritten_commit_with_the_same_content(tmp_path: Path) -> None:
    """Same tree, not a descendant: the images' revision label would name a commit outside
    HEAD's history, which gr_assert_image_is_the_code_under_test refuses."""
    w = World(tmp_path)
    w.write_meta(sha=w.head, tree=_git(w.repo, "rev-parse", "HEAD^{tree}"))
    w.commit("--amend", "-m", "c1 reworded")
    rc, out = w.run()
    assert rc == 1 and "not an ancestor" in out


def test_a_recorded_tree_that_differs_from_head_rebuilds_even_at_the_same_sha(
    tmp_path: Path,
) -> None:
    """The tree line, when present, is what is compared: a build recorded from other content."""
    w = World(tmp_path)
    w.write_meta(sha=w.head, tree="0" * 40)
    rc, out = w.run()
    assert rc == 1 and "tree" in out


def test_rebuilds_when_an_untracked_file_would_enter_the_build_context(tmp_path: Path) -> None:
    w = World(tmp_path)
    (w.repo / "stray.py").write_text("x = 1\n", encoding="utf-8")
    rc, out = w.run()
    assert rc == 1 and "untracked" in out


def test_rebuilds_when_a_leg_tag_names_another_image(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.ids.write_text(
        w.ids.read_text(encoding="utf-8").replace("sha256:bb", "sha256:cc"), encoding="utf-8"
    )
    rc, out = w.run()
    assert rc == 1 and "no longer the recorded image" in out


def test_rebuilds_when_a_leg_image_is_gone(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.ids.write_text("u/opentranscribe-backend:v1-cuda-amd64\tsha256:aa\n", encoding="utf-8")
    rc, _ = w.run()
    assert rc == 1


def test_rebuilds_from_a_dirty_tree_or_after_a_dirty_build(tmp_path: Path) -> None:
    w = World(tmp_path)
    (w.repo / "f.txt").write_text("changed\n", encoding="utf-8")
    rc, out = w.run()
    assert rc == 1 and "uncommitted" in out
    w2 = World(tmp_path / "second")
    w2.write_meta(sha=w2.head, clean="no")
    rc, out = w2.run()
    assert rc == 1 and "uncommitted" in out


def test_rebuilds_when_the_host_arch_only_choice_differs(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.write_meta(sha=w.head, host_only="true")
    rc, out = w.run(HOST_ONLY="false")
    assert rc == 1 and "host_only" in out


def test_force_always_rebuilds(tmp_path: Path) -> None:
    rc, out = World(tmp_path).run(RELEASE_BUILD_FORCE="1")
    assert rc == 1 and "RELEASE_BUILD_FORCE" in out


def test_build_time_comes_from_the_commit_not_the_clock() -> None:
    """Two builds of one commit must produce one image ID: BUILD_TIME is the commit time."""
    lib = REPO_ROOT / "scripts" / "lib" / "build-identity.sh"
    out = subprocess.run(
        [
            "bash",
            "-c",
            f'source "{lib}"; unset SOURCE_DATE_EPOCH; build_time_from_commit; echo "$SOURCE_DATE_EPOCH"',
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    epoch = _git(REPO_ROOT, "log", "-1", "--format=%ct")
    assert out[1] == epoch
    stamp = subprocess.run(
        ["date", "-u", "-d", f"@{epoch}", "+%Y-%m-%dT%H:%M:%SZ"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert out[0] == stamp
    for path in ("scripts/build/docker-build-push.sh", "scripts/lib/prod-images.sh"):
        text = (REPO_ROOT / path).read_text(encoding="utf-8")
        assert "build_time_from_commit" in text, path
        assert "date -u +%Y-%m-%dT%H:%M:%SZ" not in text, f"{path} still stamps the wall clock"
