"""Every flag the paper driver passes to a tool exists in that tool.

Removing ``--pipeline-backend`` from ``benchmark_parallel.py`` (``5b23fb827``) left the driver passing
it, and nothing noticed because a dry-run only prints. This test replays every leg's dry-run, records
each step the driver would execute, and checks each ``--flag`` against the tool it goes to:

* Python scripts: the flag appears in the script's own ``--help`` (so argparse accepts it);
* ``./opentr.sh``: the flag appears literally in ``opentr.sh`` or ``scripts/lib/*.sh``, and, for a
  v0.7.0 system, in the same files at the pinned commit ``b4df535d1`` that stack is started from;
* shell scripts of the repo (``run-pipeline-leg.sh``): the flag appears in the script;
* the Rust tools (``ot-live-sim``, ``ot-engine-bench``, ``ot-whisper-bench``,
  ``spike-speakrs-diarize``): a clap ``#[arg]`` field of that name exists in the crate source (no binary
  is built here; a flag of another binary of the same crate would also pass).
"""

from __future__ import annotations

import functools
import re
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPTS = _REPO / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from paper_bench import legs
from paper_bench import run
from paper_bench import steps
from paper_bench.systems import SYSTEMS
from paper_bench.systems import V070_COMMIT

pytestmark = pytest.mark.unit

_FLAG = re.compile(r"(?<![\w-])--[A-Za-z0-9][\w-]*")
_RUST_SOURCES = {
    "ot-live-sim": [_REPO / "engine/crates/ot-engine-bench/src"],
    "ot-engine-bench": [_REPO / "engine/crates/ot-engine-bench/src"],
    "ot-whisper-bench": [_REPO / "engine/crates/ot-whisper-bench/src"],
    "spike-speakrs-diarize": [_REPO / "tools/engine-spikes/crates/spike-diar/src"],
}


@functools.cache
def _help_flags(script: str, sub: str) -> frozenset[str]:
    cmd = [sys.executable, script, *([sub] if sub else []), "--help"]
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=120, cwd=_REPO, check=False)
    return frozenset(_FLAG.findall(done.stdout)) if done.returncode == 0 else frozenset()


def _python_flags(argv: tuple[str, ...]) -> tuple[str, frozenset[str]]:
    script = argv[1]
    sub = argv[2] if len(argv) > 2 and not argv[2].startswith("-") else ""
    flags = _help_flags(script, sub) if sub else frozenset()
    if not flags:
        sub, flags = "", _help_flags(script, "")
    return f"{script} {sub}".strip(), flags


@functools.cache
def _clap_flags(tool: str) -> frozenset[str]:
    """Long flags clap derives from the ``#[arg]`` fields of the tool's crate (kebab-case)."""
    found: set[str] = set()
    for root in _RUST_SOURCES[tool]:
        for path in root.rglob("*.rs"):
            text = path.read_text(encoding="utf-8")
            for block in re.finditer(
                r"#\[arg\(([^\]]*)\)\]\s*(?:///[^\n]*\s*)*(?:pub\s+)?(\w+):", text
            ):
                explicit = re.search(r'long\s*=\s*"([\w-]+)"', block.group(1))
                name = explicit.group(1) if explicit else block.group(2).replace("_", "-")
                found.add(f"--{name}")
    return frozenset(found)


@functools.cache
def _shell_text(commit: str | None) -> str:
    names = ["opentr.sh", *[p.name for p in (_REPO / "scripts/lib").glob("*.sh")]]
    if commit is None:
        return "\n".join(
            (_REPO / ("opentr.sh" if n == "opentr.sh" else f"scripts/lib/{n}")).read_text(
                encoding="utf-8"
            )
            for n in names
        )
    listing = subprocess.run(
        ["git", "-C", str(_REPO), "ls-tree", "--name-only", commit, "scripts/lib/"],
        capture_output=True,
        text=True,
        check=False,
    )
    if listing.returncode != 0:
        pytest.skip(f"{commit} is not in this clone")
    paths = ["opentr.sh", *[line for line in listing.stdout.splitlines() if line.endswith(".sh")]]
    return "\n".join(
        subprocess.run(
            ["git", "-C", str(_REPO), "show", f"{commit}:{p}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for p in paths
    )


def _step_flags(argv: tuple[str, ...]) -> list[str]:
    return [m.group(0) for token in argv for m in [_FLAG.fullmatch(token.split("=")[0])] if m]


def _check(step: steps.Step) -> list[str]:
    argv = step.argv
    commit = V070_COMMIT if step.cwd is not None and "v070" in step.cwd.name else None
    if not argv:
        return []
    flags = _step_flags(argv)
    if argv[0] == sys.executable and len(argv) > 1 and argv[1].endswith(".py"):
        where, known = _python_flags(argv)
        return [f"{step.name}: {where} has no {f}" for f in flags if f not in known]
    if argv[0] == "./opentr.sh":
        text = _shell_text(commit)
        return [f"{step.name}: opentr.sh has no {f}" for f in flags if f not in text]
    tool = Path(argv[0]).name
    if tool.endswith(".sh"):
        text = Path(argv[0]).read_text(encoding="utf-8")
        return [f"{step.name}: {tool} has no {f}" for f in flags if f not in text]
    if tool in _RUST_SOURCES:
        known = _clap_flags(tool)
        return [f"{step.name}: {tool} has no {f}" for f in flags if f not in known]
    return []


class _Recorder:
    def __init__(self) -> None:
        self.seen: list[steps.Step] = []


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> _Recorder:
    rec = _Recorder()
    original = steps.Runner._one

    def spy(self: steps.Runner, step: steps.Step) -> None:
        rec.seen.append(step)
        original(self, step)

    monkeypatch.setattr(steps.Runner, "_one", spy)
    return rec


def _drive_everything() -> None:
    opts = run.Options(dry_run=True, window_id="dry")
    for leg_id in legs.dry_run_legs():
        code = legs.dispatch(leg_id, opts, lambda _line: None)
        assert code == 0, leg_id
    for window, session in legs.window_sessions():
        if session.kind != "timing":
            continue
        assert legs.run_session(window, session, opts, lambda _line: None) == 0, (window, session)


def test_every_flag_the_driver_passes_exists_in_the_tool_it_goes_to(recorded):
    _drive_everything()
    assert recorded.seen, "the dry-runs recorded no step"
    problems = [p for step in recorded.seen for p in _check(step)]
    assert problems == []


def test_the_removed_pipeline_backend_flag_is_no_longer_passed():
    assert "--pipeline-backend" not in _help_flags(str(_SCRIPTS / "benchmark_parallel.py"), "")
    for spec in SYSTEMS.values():
        assert "--pipeline-backend" not in spec.bench_flags


def test_the_v070_systems_start_from_the_pinned_commit():
    assert V070_COMMIT.startswith("b4df535d1")


def test_the_check_itself_catches_a_flag_no_tool_has():
    script = str(_SCRIPTS / "benchmark_parallel.py")
    bad = steps.Step("x", (sys.executable, script, "--no-such-flag", "--upload"))
    assert _check(bad) == [f"x: {script} has no --no-such-flag"]
    assert _check(steps.Step("y", ("ot-live-sim", "run", "--no-such-flag"))) != []
    assert _check(steps.Step("z", ("./opentr.sh", "start", "--no-such-flag"))) != []
