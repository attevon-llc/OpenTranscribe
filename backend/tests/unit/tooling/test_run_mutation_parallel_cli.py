"""`run-mutation-tests.sh --parallel` argument handling and dry run (EFFA, design 2a)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "test" / "run-mutation-tests.sh"


def _run(out_dir: Path, *args: str, env_extra: dict[str, str] | None = None):
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(out_dir),
        "OT_MUTATION_OUT_DIR": str(out_dir / "out"),
    }
    env.update(env_extra or {})
    return subprocess.run(
        [str(_SCRIPT), *args], capture_output=True, text=True, timeout=120, env=env
    )


def test_dry_run_prints_the_per_module_isolation_and_touches_no_docker(tmp_path):
    r = _run(
        tmp_path,
        "--parallel",
        "--modules",
        "spans,session",
        "--dry-run",
        "--jobs",
        "2",
        env_extra={
            "OT_MUTATION_WORKTREE_ROOT": str(tmp_path / "wt"),
            "OT_MUTATION_CPU_BUDGET": "20",
        },
    )
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "module session:" in out and "module spans:" in out
    assert "max-children=10" in out
    assert "POSTGRES_DB=ot_mut_spans" in out and "POSTGRES_DB=ot_mut_session" in out
    assert "-p no:testmon" in out
    assert "REDIS_URL=redis://***@" in out
    assert not (tmp_path / "wt").exists(), "dry run must not create worktrees"


def test_worktrees_default_to_inside_the_checkout(tmp_path):
    r = _run(tmp_path, "--parallel", "--modules", "spans", "--dry-run", "--jobs", "1")
    assert r.returncode == 0, r.stderr
    repo = _SCRIPT.parents[2]
    assert f"worktree={repo}/.claude/worktrees/ot-mut-" in r.stdout


def test_an_unknown_module_is_misuse(tmp_path):
    r = _run(tmp_path, "--parallel", "--modules", "nope", "--dry-run")
    assert r.returncode == 2


def test_a_bad_jobs_value_is_misuse(tmp_path):
    assert _run(tmp_path, "--parallel", "--jobs", "0", "--dry-run").returncode == 2


def test_the_dirty_file_check_names_a_modified_module_file():
    # The real checkout, one tracked MODULE_PATH file made dirty by a scratch worktree-less edit
    # would race other writers, so this asserts the helper on a throwaway repo instead.
    helper = (
        "set -u; RED=;GREEN=;YELLOW=;BLUE=;NC=; declare -A MODULE_PATH=([k]=app/m.py) MODULE_TESTS=([k]='tests/t.py');"
        f"source {_SCRIPT.parents[1]}/lib/mutation-stack.sh;"
        "d=$(mktemp -d); git -C $d init -q; mkdir -p $d/backend/app $d/backend/tests;"
        "echo a >$d/backend/app/m.py; echo a >$d/backend/tests/t.py; git -C $d add -A;"
        "git -C $d -c user.email=a@b -c user.name=n commit -qm x; echo b >>$d/backend/app/m.py;"
        "REPO_ROOT=$d; mutation_parallel_dirty_files k"
    )
    r = subprocess.run(["bash", "-c", helper], capture_output=True, text=True, timeout=60)
    assert "backend/app/m.py" in r.stdout, r.stderr


def test_a_parallel_worktree_holds_every_file_the_module_tests_read(tmp_path):
    """A parallel copy is sparse; the env reference page under docs-site is read by a module test."""
    repo = tmp_path / "repo"
    page = "docs-site/docs/configuration/environment-variables.md"
    for rel in (page, "backend/x.py", "scripts/x.sh", "frontend/big.bin"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("x\n")
    git = ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "seed", "--no-gpg-sign"]):
        subprocess.run([*git, *args], check=True, capture_output=True, timeout=60)
    wt = tmp_path / "wt"
    library = _SCRIPT.parents[1] / "lib" / "mutation-stack.sh"
    script = (
        f'set -euo pipefail; REPO_ROOT="{repo}"; source "{library}"; '
        f'_mut_worktree_path() {{ echo "{wt}"; }}; '
        'mutation_parallel_worktree password_policy "$(git -C "$REPO_ROOT" rev-parse HEAD)"'
    )
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert (wt / page).is_file()
    assert (wt / "backend/x.py").is_file()
    assert not (wt / "frontend/big.bin").exists(), "the copy stays sparse"
