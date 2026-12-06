"""The gate's mutation ratchet reads the MAIN checkout's evidence, also from a linked worktree.

``run-mutation-tests.sh`` defaults to the current checkout's ``.mutation/``. A gate run from a
worktree found that checkout's ``.mutation/`` empty, and the ratchet checked 0 of 10 modules.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

_LIB = Path(__file__).resolve().parents[3] / "scripts" / "lib" / "gate-tail-phases.sh"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def _evidence_dir(checkout: Path) -> str:
    out = subprocess.run(
        ["bash", "-c", 'source "$0"; mutation_evidence_dir "$1"', str(_LIB), str(checkout)],
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout.strip()


def test_a_worktree_reads_the_main_checkouts_evidence(tmp_path):
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q")
    _git(
        main,
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "x",
    )
    worktree = main / ".claude" / "worktrees" / "lane"
    _git(main, "worktree", "add", "-q", "--detach", str(worktree))

    assert _evidence_dir(worktree) == str(main.resolve() / ".mutation")
    assert _evidence_dir(main) == str(main.resolve() / ".mutation")


def test_outside_git_it_falls_back_to_the_given_checkout(tmp_path):
    assert _evidence_dir(tmp_path) == f"{tmp_path}/.mutation"
