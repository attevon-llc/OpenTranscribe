"""Each v0.7.0 system gets its own worktree and ``.env``; nothing is written through a symlink."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from paper_bench import plan
from paper_bench import run
from paper_bench import worktrees
from paper_bench.steps import StepError
from paper_bench.systems import SYSTEMS

pytestmark = pytest.mark.unit


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "main"
    root.mkdir()
    _git(root, "init", "-q")
    (root / ".gitignore").write_text(".env\n.claude/worktrees/\n")
    (root / "a.txt").write_text("a")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "one")
    return root


def test_upsert_replaces_every_line_of_a_key_and_removes_on_none():
    text = "A=1\n# WHISPER_COMPUTE_TYPE=float16\nB=2\nWHISPER_COMPUTE_TYPE=int8\nA=3\n"
    got = worktrees.upsert_env(text, {"A": "9", "WHISPER_COMPUTE_TYPE": None, "C": "x"})
    assert got == "A=9\nB=2\nC=x\n"


def test_every_expected_container_variable_is_written_to_the_env_file():
    for spec in SYSTEMS.values():
        assert set(spec.expect_env) <= set(spec.env_file), spec.id
    # an unset variable is what an absent line reads as, so a copied line cannot leak into A or B
    assert SYSTEMS["B"].expect_env["WHISPER_COMPUTE_TYPE"] == ""
    assert SYSTEMS["B"].env_file["WHISPER_COMPUTE_TYPE"] is None


def test_the_three_v070_systems_have_distinct_worktrees_and_c_has_its_own():
    v070 = [s.worktree for s in SYSTEMS.values() if s.is_v070]
    assert len(set(v070)) == len(v070) == 3
    assert SYSTEMS["C"].worktree == SYSTEMS["C-pk"].worktree not in v070
    assert {s.id for s in SYSTEMS.values() if s.is_v070} == {"A", "B", "B-fp16"}


def test_a_symlinked_env_is_replaced_by_a_copy_and_the_owner_file_is_untouched(repo, tmp_path):
    owner = tmp_path / "owner.env"
    owner.write_text("SECRET=keep\nWHISPER_COMPUTE_TYPE=float16\n")
    wt = repo / ".claude" / "worktrees" / "wt"
    _git(repo, "worktree", "add", "--detach", str(wt), "HEAD")
    (wt / ".env").symlink_to(owner)
    worktrees.prepare_env(
        wt, owner, {"ENGINE_DIARIZER_BACKEND": "pyannote", "WHISPER_COMPUTE_TYPE": None}
    )
    target = wt / ".env"
    assert not target.is_symlink() and target.stat().st_mode & 0o777 == 0o600
    assert target.read_text() == "SECRET=keep\nENGINE_DIARIZER_BACKEND=pyannote\n"
    assert owner.read_text() == "SECRET=keep\nWHISPER_COMPUTE_TYPE=float16\n"


def test_an_env_in_a_worktree_that_git_does_not_ignore_is_refused(tmp_path):
    root = tmp_path / "plain"
    root.mkdir()
    _git(root, "init", "-q")
    src = tmp_path / "src.env"
    src.write_text("X=1\n")
    with pytest.raises(StepError, match="not git-ignored"):
        worktrees.prepare_env(root, src, {"X": "2"})


def test_the_worktree_is_created_detached_at_the_pin_and_a_wrong_commit_is_refused(repo):
    spec = SYSTEMS["C"]
    wt = repo / ".claude" / "worktrees" / "paper-v080"
    _git(repo, "tag", "-a", "paper/v080-sut-test", "-m", "t")
    worktrees.worktree_step(spec, wt, repo, "paper/v080-sut-test").call({})
    assert (wt / "a.txt").is_file()
    (repo / "b.txt").write_text("b")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "two")
    _git(repo, "tag", "-a", "paper/v080-sut-next", "-m", "t")
    with pytest.raises(StepError, match="needs paper/v080-sut-next"):
        worktrees.worktree_step(spec, wt, repo, "paper/v080-sut-next").call({})


def test_system_c_without_a_freeze_tag_is_refused_and_v070_uses_the_pinned_commit():
    with pytest.raises(StepError, match="--freeze-tag"):
        worktrees.system_ref(SYSTEMS["C"], None)
    assert worktrees.system_ref(SYSTEMS["A"], None).startswith("b4df535d1")


def test_the_dry_run_of_a_v070_leg_lists_the_worktree_and_env_steps_before_the_stack():
    lines: list[str] = []
    opts = run.Options(dry_run=True, window_id="d", sets=("paper_timing_t3",), only=("IS1009a",))
    assert run.accuracy_leg("A-A", opts, lines.append) == 0
    text = "\n".join(lines)
    assert "paper-v070-a" in text and "[python] env-file-A" in text
    assert text.index("env-file-A") < text.index("opentr.sh start dev")
    assert "ENGINE_DIARIZER_BACKEND=pyannote" in text
    assert plan.stack_up_steps(SYSTEMS["A"], Path("/w"))[0].env == {}
