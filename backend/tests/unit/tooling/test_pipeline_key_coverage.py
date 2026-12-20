"""Every cacheable leg's key covers the scripts it runs (``scripts/pipeline/legs.toml``).

An L2 key hashes only the files its ``input_globs`` (plus ``cache.GLOBAL_INPUTS``) match. A leg
whose entry script, or a file that script sources, lies outside those globs could be reused after
that file changed: a false PASS. The sourced files are resolved statically from ``source`` and
``.`` lines, following the ``X="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"`` assignments the
repo's scripts use; a ``source`` line this cannot resolve fails the test rather than pass unseen.
L1 and S keys cover the whole tree, so only L2 legs can miss a file.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from tests.unit.tooling._pipeline_pkg import PIPELINE
from tests.unit.tooling._pipeline_pkg import ROOT
from tests.unit.tooling._pipeline_pkg import load
from tests.unit.tooling._pipeline_pkg import write_table

cache = load("cache")
model = load("model")

_ASSIGN = re.compile(r"^\s*(?:export\s+|readonly\s+|local\s+)?([A-Za-z_]\w*)=(.+?)\s*$")
_SOURCE = re.compile(r"^\s*(?:source|\.)\s+(\S+)")
_CD_PWD = re.compile(r'^"?\$\(cd "([^"]+)" && pwd\)"?$')
_SCRIPT_DIR = re.compile(r'\$\(dirname "(?:\$\{BASH_SOURCE\[0\]\}|\$0)"\)')
_VAR = re.compile(r"\$\{?([A-Za-z_]\w*)\}?")


def _path(expr: str, here: Path, names: dict[str, Path]) -> Path | None:
    """The path a shell word names, or None when it depends on something not resolved here."""
    text = _SCRIPT_DIR.sub(str(here), expr)
    cd = _CD_PWD.match(text)
    text = cd.group(1) if cd else text.strip('"')
    unknown = [m.group(1) for m in _VAR.finditer(text) if m.group(1) not in names]
    if unknown or "$(" in text or "`" in text:
        return None
    text = _VAR.sub(lambda m: str(names[m.group(1)]), text)
    path = Path(text) if text.startswith("/") else here / text
    return Path(*_normalise(path.parts))


def _normalise(parts: tuple[str, ...]) -> list[str]:
    out: list[str] = []
    for part in parts:
        if part == "..":
            out.pop()
        elif part != ".":
            out.append(part)
    return out


def sourced(repo: Path, script: str) -> tuple[set[str], list[str]]:
    """Repo-relative files ``script`` sources, transitively, and the lines that could not resolve."""
    found: set[str] = set()
    unresolved: list[str] = []
    todo = [script]
    while todo:
        rel = todo.pop()
        path = repo / rel
        names: dict[str, Path] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            if assign := _ASSIGN.match(line):
                value = _path(assign.group(2), path.parent, names)
                if value is not None:
                    names[assign.group(1)] = value
            elif src := _SOURCE.match(line):
                target = _path(src.group(1), path.parent, names)
                if target is None:
                    unresolved.append(f"{rel}: {line.strip()}")
                    continue
                name = target.relative_to(repo).as_posix()
                if name not in found:
                    found.add(name)
                    todo.append(name)
    return found, unresolved


def _git_ls(repo: Path, globs: list[str]) -> set[str]:
    out = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "-z", "--", *[f":(glob){g}" for g in globs]],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    return set(filter(None, out.split("\0")))


def uncovered(repo: Path, leg: Any) -> list[str]:
    """The files ``leg`` runs or sources that its key does not cover, plus unresolved sources."""
    entries = cache.entry_scripts(leg.command, repo)
    needed = set(entries)
    problems: list[str] = []
    for entry in entries:
        if entry.endswith(".sh"):
            files, unresolved = sourced(repo, entry)
            needed |= files
            problems += [f"cannot resolve {u}" for u in unresolved]
    covered = _git_ls(repo, [*leg.input_globs, *cache.GLOBAL_INPUTS])
    return sorted(needed - covered) + problems


def _cacheable_l2(table: Any) -> list[Any]:
    return [
        leg for leg in table.legs.values() if leg.cacheable and not leg.group and leg.inputs == "L2"
    ]


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=root,
        check=True,
        capture_output=True,
        timeout=60,
    )


def test_a_leg_that_sources_a_file_outside_its_globs_is_found(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    files = {
        "tool/run.sh": (
            '#!/bin/bash\nHERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
            'source "$HERE/inner.sh"\n'
        ),
        "tool/inner.sh": 'ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"\n'
        '. "$ROOT/lib/outside.sh"\n',
        "lib/outside.sh": "X=1\n",
    }
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "c")
    legs = """
    [[leg]]
    id = "narrow"
    command = 'tool/run.sh'
    modes = ["prep"]
    inputs = "L2"
    input_globs = ["tool/**"]
    expected_s = 1
    timeout_s = 1

    [[leg]]
    id = "wide"
    command = 'tool/run.sh --all'
    modes = ["prep"]
    inputs = "L2"
    input_globs = ["tool/**", "lib/**"]
    expected_s = 1
    timeout_s = 1
    """
    table = model.load(write_table(tmp_path / "legs.toml", legs))
    assert uncovered(repo, table.legs["narrow"]) == ["lib/outside.sh"]
    assert uncovered(repo, table.legs["wide"]) == []


def test_an_unresolvable_source_line_is_a_finding(tmp_path: Path) -> None:
    script = tmp_path / "run.sh"
    script.write_text('source "$SOMEWHERE/x.sh"\n', encoding="utf-8")
    _, unresolved = sourced(tmp_path, "run.sh")
    assert unresolved == ['run.sh: source "$SOMEWHERE/x.sh"']


def test_every_cacheable_l2_leg_covers_the_scripts_it_runs() -> None:
    table = model.load(PIPELINE / "legs.toml")
    legs = _cacheable_l2(table)
    assert legs, "no cacheable L2 leg found: the check would prove nothing"
    gaps = {leg.id: uncovered(ROOT, leg) for leg in legs}
    assert {k: v for k, v in gaps.items() if v} == {}
