"""`scripts/release/release-tidy.sh` (issue #1370): dry-run by default, and every deletion is one of
three registered shapes, each delegated to an existing scoped tool.

Runs the REAL script in a throwaway git repo with a FAKE `opentr.sh` (OT_TIDY_OPENTR) that
only logs its argv, so no Docker, stack or remote is ever touched.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
TIDY_SH = REPO_ROOT / "scripts" / "release" / "release-tidy.sh"
GIT = shutil.which("git") or "git"

_FAKE_OPENTR = """#!/bin/bash
echo "$@" >> "$FAKE_LOG"
if [ "$1" = fresh-list ]; then
  [ -n "${FAKE_LIST_FAIL:-}" ] && exit 3
  echo rel-0-7-0
  echo mine
fi
exit 0
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    (r / "scripts" / "release").mkdir(parents=True)
    shutil.copy(TIDY_SH, r / "scripts" / "release" / "release-tidy.sh")
    (r / "scripts" / "release-tests" / "lib").mkdir(parents=True)
    shutil.copy(
        TIDY_SH.parents[1] / "release-tests" / "lib" / "main-checkout.sh",
        r / "scripts" / "release-tests" / "lib" / "main-checkout.sh",
    )
    _git(r, "init", "-q", "-b", "master")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "t")
    (r / "f").write_text("1")
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "init")
    _git(r, "branch", "merged-one")
    _git(r, "branch", "release/0.6")
    _git(r, "checkout", "-q", "-b", "unmerged")
    (r / "f").write_text("2")
    _git(r, "commit", "-qam", "unmerged work")
    _git(r, "checkout", "-q", "master")
    return r


def _run(
    repo: Path, tmp_path: Path, *args: str, extra_env: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess, Path]:
    log = tmp_path / "fake.log"
    fake = tmp_path / "opentr.sh"
    fake.write_text(_FAKE_OPENTR)
    fake.chmod(0o755)
    cleanup = tmp_path / "cleanup-data"
    cleanup.write_text('#!/bin/bash\necho "CLEANUP $@" >> "$FAKE_LOG"\n')
    cleanup.chmod(0o755)
    docker = tmp_path / "docker"
    docker.write_text(
        '#!/bin/bash\n[ -n "${FAKE_DOCKER_FAIL:-}" ] && exit 1\n'
        '[ -f "${FAKE_DOCKER_ROWS:-/nonexistent}" ] && cat "$FAKE_DOCKER_ROWS"\nexit 0\n'
    )
    docker.chmod(0o755)
    cargo = tmp_path / "cargo"
    cargo.write_text('#!/bin/bash\necho "CARGO $@" >> "$FAKE_LOG"\n')
    cargo.chmod(0o755)
    env = {
        "OT_TIDY_DOCKER": str(docker),
        "OT_TIDY_CARGO": str(cargo),
        "OT_TEST_RUNS_DIR": str(repo.parent / "runs"),
        **(extra_env or {}),
        "OT_TIDY_CLEANUP_DATA": str(cleanup),
        "PATH": os.environ["PATH"],
        "OT_TIDY_OPENTR": str(fake),
        "FAKE_LOG": str(log),
        "TMPDIR": str(tmp_path / "scratch"),
    }
    (tmp_path / "scratch").mkdir(exist_ok=True)
    proc = subprocess.run(
        [str(repo / "scripts" / "release" / "release-tidy.sh"), *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return proc, log


def _branches(repo: Path) -> set[str]:
    return set(_git(repo, "branch", "--format=%(refname:short)").split())


@pytest.mark.unit
def test_without_yes_it_only_lists(repo: Path, tmp_path: Path) -> None:
    proc, log = _run(repo, tmp_path, "--project", "proj-x")

    assert proc.returncode == 0, proc.stderr
    assert "would delete branch: merged-one" in proc.stdout
    assert "would destroy fresh stack: rel-0-7-0" in proc.stdout
    assert {"merged-one", "unmerged", "release/0.6"} <= _branches(repo)
    calls = log.read_text().splitlines()
    assert not any(c.startswith("fresh-destroy") for c in calls), calls
    assert "test-cleanup --project proj-x --once --dry-run" in calls


@pytest.mark.unit
def test_yes_deletes_only_the_merged_branch(repo: Path, tmp_path: Path) -> None:
    proc, _ = _run(repo, tmp_path, "--yes")

    assert proc.returncode == 0, proc.stderr
    left = _branches(repo)
    assert "merged-one" not in left
    # unmerged work, the base, and release/* survive
    assert {"unmerged", "master", "release/0.6"} <= left


@pytest.mark.unit
def test_master_and_main_survive_a_non_default_base(repo: Path, tmp_path: Path) -> None:
    """With --base set to a staging branch, the trunk branches are merged into it too: keep them."""
    _git(repo, "branch", "main")
    _git(repo, "branch", "staging")
    proc, _ = _run(repo, tmp_path, "--yes", "--base", "staging")

    assert proc.returncode == 0, proc.stderr
    left = _branches(repo)
    assert {"master", "main", "staging", "release/0.6", "unmerged"} <= left
    assert "merged-one" not in left


@pytest.mark.unit
def test_yes_destroys_only_rel_fresh_stacks(repo: Path, tmp_path: Path) -> None:
    proc, log = _run(repo, tmp_path, "--yes")

    assert proc.returncode == 0, proc.stderr
    calls = log.read_text().splitlines()
    assert "fresh-destroy rel-0-7-0 --yes" in calls
    assert not any("mine" in c and c.startswith("fresh-destroy") for c in calls), calls


@pytest.mark.unit
def test_yes_runs_test_cleanup_for_each_project_without_dry_run(repo: Path, tmp_path: Path) -> None:
    proc, log = _run(repo, tmp_path, "--yes", "--project", "a", "--project", "b")

    assert proc.returncode == 0, proc.stderr
    calls = log.read_text().splitlines()
    assert "test-cleanup --project a --once" in calls
    assert "test-cleanup --project b --once" in calls
    assert not any("--dry-run" in c for c in calls), calls


@pytest.mark.unit
def test_never_issues_a_prune_or_volume_removal() -> None:
    text = TIDY_SH.read_text()
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "prune" not in code
    assert "--volumes" not in code
    assert "docker " not in code


@pytest.mark.unit
def test_a_failing_fresh_list_is_an_error_not_an_empty_list(repo: Path, tmp_path: Path) -> None:
    proc, log = _run(repo, tmp_path, "--yes", extra_env={"FAKE_LIST_FAIL": "1"})

    assert proc.returncode == 1
    assert "fresh-list --names" in proc.stderr
    assert not any(c.startswith("fresh-destroy") for c in log.read_text().splitlines())


@pytest.mark.unit
def test_scratch_trees_go_through_the_registered_tmp_plane(repo: Path, tmp_path: Path) -> None:
    _, dry_log = _run(repo, tmp_path)
    assert "CLEANUP --planes tmp" in dry_log.read_text().splitlines()

    (tmp_path / "fake.log").unlink()
    _, yes_log = _run(repo, tmp_path, "--yes")
    assert "CLEANUP --planes tmp --execute-unambiguous" in yes_log.read_text().splitlines()


# ---- build-output, rehearsal-runs, rehearsal-engine-copy -------------------------------------


def _tree(repo: Path) -> dict[str, Path]:
    """Cargo targets, run folders, a shared cache with a full-copy engine tree, and a models/."""
    wt_target = repo / ".claude/worktrees/lane/.claude/tmp/cargo-target/x"
    eng_target = repo / ".claude/worktrees/lane/engine/target"
    shared_hooks = repo / ".claude/tmp/cargo-target/hooks"
    shared_spikes = repo / ".claude/tmp/cargo-target/engine-spikes"
    for d in (wt_target, eng_target, repo / "engine/target", shared_hooks, shared_spikes):
        d.mkdir(parents=True)
        (d / "junk").write_bytes(b"0" * 2048)
    (repo / "venv/lib").mkdir(parents=True)
    (repo / "node_modules").mkdir()
    models = repo / "models/engine/vad"
    models.mkdir(parents=True)
    (models / "weights.bin").write_bytes(b"w" * (2 * 1024 * 1024))
    runs = repo.parent / "runs"
    for name in (
        "ot-reltest-upgrade-20261201-000000",
        "ot-reltest-upgrade-20261210-000000",
        "ot-reltest-fresh-20261205-000000",
    ):
        (runs / name).mkdir(parents=True)
        (runs / name / "f").write_text("x")
    eng = runs / ".shared-model-cache/engine/vad"
    eng.mkdir(parents=True)
    (eng / "weights.bin").write_bytes(b"w" * (2 * 1024 * 1024))  # a full copy: nlink 1
    (runs / ".shared-model-cache/.seeded-from-live").write_text("")
    return {"runs": runs, "models": repo / "models", "cache": runs / ".shared-model-cache"}


def _models_digest(models: Path) -> list[tuple[str, int]]:
    return sorted((str(p), p.stat().st_size) for p in models.rglob("*") if p.is_file())


def _rows(tmp_path: Path, text: str) -> dict[str, str]:
    f = tmp_path / "rows"
    f.write_text(text)
    return {"FAKE_DOCKER_ROWS": str(f)}


@pytest.mark.unit
def test_new_shapes_only_list_without_yes(repo: Path, tmp_path: Path) -> None:
    t = _tree(repo)
    proc, log = _run(repo, tmp_path)

    assert proc.returncode == 0, proc.stderr
    assert "would cargo clean:" in proc.stdout and "(" in proc.stdout
    assert "would remove run:" in proc.stdout
    assert "would remove the real-copied engine tree" in proc.stdout
    assert not any(c.startswith("CARGO") for c in log.read_text().splitlines())
    assert (t["runs"] / "ot-reltest-upgrade-20261201-000000").exists()
    assert (t["cache"] / "engine/vad/weights.bin").exists()


@pytest.mark.unit
def test_yes_cleans_old_runs_keeps_newest_per_kind_and_the_copy(repo: Path, tmp_path: Path) -> None:
    t = _tree(repo)
    before = _models_digest(t["models"])
    proc, log = _run(repo, tmp_path, "--yes")

    assert proc.returncode == 0, proc.stderr
    cargo = [c for c in log.read_text().splitlines() if c.startswith("CARGO clean")]
    assert len(cargo) == 5 and all("--target-dir" in c for c in cargo), cargo
    assert any(c.endswith("/.claude/tmp/cargo-target/hooks") for c in cargo), cargo
    assert any(c.endswith("/.claude/tmp/cargo-target/engine-spikes") for c in cargo), cargo
    left = sorted(p.name for p in t["runs"].glob("ot-reltest-*"))
    assert left == ["ot-reltest-fresh-20261205-000000", "ot-reltest-upgrade-20261210-000000"]
    assert not (t["cache"] / "engine").exists()
    assert not (t["cache"] / ".seeded-from-live").exists()
    assert _models_digest(t["models"]) == before
    assert (repo / "venv/lib").exists() and (repo / "node_modules").exists()


def _key(path: Path | str) -> str:
    """The checkout key of ot_cargo_target_dir: 12 hex of the sha256 of the physical path."""
    return hashlib.sha256(str(path).encode()).hexdigest()[:12]


def _keyed_dirs(repo: Path) -> dict[str, Path]:
    """Per-checkout target dirs of one live worktree and of one that no longer exists."""
    live = repo / ".claude/worktrees/live"
    _git(repo, "worktree", "add", "-q", "--detach", str(live))
    gone = "/nonexistent/removed-worktree"
    crate = "tools/engine-spikes/whisper-native"
    base = repo / ".claude/tmp/cargo-target"
    dirs = {
        "live_hooks": base / f"hooks-{_key(live.resolve())}",
        "live_spikes": base / f"engine-spikes-{_key(live.resolve())}",
        "live_whisper": base / f"whisper-native-{_key((live / crate).resolve())}",
        "main_whisper": base / f"whisper-native-{_key((repo / crate).resolve())}",
        "stale_hooks": base / f"hooks-{_key(gone)}",
        "stale_spikes": base / f"engine-spikes-{_key(gone)}",
        "stale_whisper": base / f"whisper-native-{_key(gone + '/' + crate)}",
        "other": base / "parakeet-b3",
        "not_a_key": base / "hooks-notahash",
    }
    for d in dirs.values():
        d.mkdir(parents=True)
        (d / "junk").write_bytes(b"0" * 2048)
    return dirs


@pytest.mark.unit
def test_a_dry_run_lists_stale_per_checkout_dirs_and_the_ones_it_keeps(
    repo: Path, tmp_path: Path
) -> None:
    d = _keyed_dirs(repo)
    proc, log = _run(repo, tmp_path)

    assert proc.returncode == 0, proc.stderr
    for name in ("stale_hooks", "stale_spikes", "stale_whisper"):
        assert f"would cargo clean: {d[name]} (" in proc.stdout, name
    for name in ("live_hooks", "live_spikes", "live_whisper", "main_whisper"):
        assert f"kept (its checkout exists): {d[name]}" in proc.stdout, name
    assert "parakeet-b3" not in proc.stdout and "hooks-notahash" not in proc.stdout
    assert not any(c.startswith("CARGO") for c in log.read_text().splitlines())


@pytest.mark.unit
def test_yes_removes_only_the_dirs_of_checkouts_that_are_gone(repo: Path, tmp_path: Path) -> None:
    d = _keyed_dirs(repo)
    proc, log = _run(repo, tmp_path, "--yes")

    assert proc.returncode == 0, proc.stderr
    cleaned = [
        c.rsplit("--target-dir ", 1)[1]
        for c in log.read_text().splitlines()
        if c.startswith("CARGO clean")
    ]
    assert sorted(cleaned) == sorted(
        str(d[n]) for n in ("stale_hooks", "stale_spikes", "stale_whisper")
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "row",
    ["opentranscribe|\n", "ot-reltest-upgrade|\n", "other|release-test-label\n"],
)
def test_a_rehearsal_container_refuses_run_and_engine_removal(
    repo: Path, tmp_path: Path, row: str
) -> None:
    t = _tree(repo)
    proc, _ = _run(repo, tmp_path, "--yes", extra_env=_rows(tmp_path, row))

    assert proc.returncode == 0, proc.stderr
    assert "refused" in proc.stdout
    assert len(list(t["runs"].glob("ot-reltest-*"))) == 3
    assert (t["cache"] / "engine/vad/weights.bin").exists()


@pytest.mark.unit
def test_the_homepage_container_does_not_block(repo: Path, tmp_path: Path) -> None:
    t = _tree(repo)
    rows = _rows(
        tmp_path, "opentranscribe_homepage|\n"
    )  # name starts opentranscribe-, project does not match
    proc, _ = _run(repo, tmp_path, "--yes", extra_env=rows)

    assert "refused" not in proc.stdout, proc.stdout
    assert len(list(t["runs"].glob("ot-reltest-*"))) == 2


@pytest.mark.unit
def test_unreadable_docker_fails_closed(repo: Path, tmp_path: Path) -> None:
    t = _tree(repo)
    proc, _ = _run(repo, tmp_path, "--yes", extra_env={"FAKE_DOCKER_FAIL": "1"})

    assert "refused" in proc.stdout
    assert len(list(t["runs"].glob("ot-reltest-*"))) == 3


@pytest.mark.unit
def test_a_held_stack_owner_lock_refuses(repo: Path, tmp_path: Path) -> None:
    import fcntl

    t = _tree(repo)
    owners = t["runs"] / ".stack-owners"
    owners.mkdir()
    with (owners / "opentranscribe.lock").open("a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        proc, _ = _run(repo, tmp_path, "--yes")
        assert "lock held" in proc.stdout and "refused" in proc.stdout
        assert len(list(t["runs"].glob("ot-reltest-*"))) == 3
    proc, _ = _run(repo, tmp_path, "--yes")  # released: no longer blocks
    assert len(list(t["runs"].glob("ot-reltest-*"))) == 2


@pytest.mark.unit
def test_hard_linked_engine_weights_are_left_alone(repo: Path, tmp_path: Path) -> None:
    t = _tree(repo)
    cache_w = t["cache"] / "engine/vad/weights.bin"
    cache_w.unlink()
    os.link(t["models"] / "engine/vad/weights.bin", cache_w)
    before = _models_digest(t["models"])

    proc, _ = _run(repo, tmp_path, "--yes")

    assert "nothing to reclaim" in proc.stdout
    assert cache_w.exists() and _models_digest(t["models"]) == before


@pytest.mark.unit
def test_a_shared_cache_outside_the_runs_folder_is_refused(repo: Path, tmp_path: Path) -> None:
    _tree(repo)
    outside = tmp_path / "elsewhere/engine/vad"
    outside.mkdir(parents=True)
    (outside / "weights.bin").write_bytes(b"w" * (2 * 1024 * 1024))
    proc, _ = _run(
        repo, tmp_path, "--yes", extra_env={"OT_SHARED_MODEL_CACHE": str(tmp_path / "elsewhere")}
    )

    assert proc.returncode != 0
    assert (outside / "weights.bin").exists()


@pytest.mark.unit
def test_scan_cache_dirs_are_listed_then_removed_and_a_held_one_is_kept(
    repo: Path, tmp_path: Path
) -> None:
    root = tmp_path / "trivy" / "scan-cache"
    for key in ("backend-0.60.0", "frontend-0.60.0"):
        (root / key / "fanal").mkdir(parents=True)
        (root / key / "fanal" / "fanal.db").write_text("x")
        (root / f"{key}.lock").write_text("")
    pinned = tmp_path / "trivy" / "db"
    pinned.mkdir()
    env = {"TRIVY_CACHE_DIR": str(tmp_path / "trivy")}

    dry, _ = _run(repo, tmp_path, extra_env=env)
    assert dry.returncode == 0, dry.stderr
    assert "would remove scan cache" in dry.stdout
    assert (root / "backend-0.60.0").is_dir()

    holder = subprocess.Popen(
        ["flock", str(root / "backend-0.60.0.lock"), "sleep", "20"],
    )
    try:
        for _ in range(100):
            if subprocess.run(
                ["flock", "-n", str(root / "backend-0.60.0.lock"), "true"]
            ).returncode:
                break
        proc, _ = _run(repo, tmp_path, "--yes", extra_env=env)
    finally:
        holder.terminate()
        holder.wait()
    assert proc.returncode == 0, proc.stderr
    assert "in use by a running scan" in proc.stdout
    assert (root / "backend-0.60.0").is_dir()
    assert not (root / "frontend-0.60.0").exists()
    assert pinned.is_dir()
