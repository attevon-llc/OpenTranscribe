"""Every shell function a release scenario can reach is defined by something it sources.

The offline scenario never sourced ``lib/test-secrets.sh`` or ``lib/versions.sh``: its pre-flight
printed ``ts_load_secrets: command not found`` and its schema check would have derived an empty
alembic head. Bash reports such a call only when it runs, hours into a rehearsal, so this reads the
scripts instead: from each ``test-*.sh`` it follows the ``source`` lines, walks the functions the
scenario can reach, and lists every call to a repository function that none of those files define.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
RELEASE_TESTS = REPO_ROOT / "scripts" / "release-tests"
SCENARIOS = sorted(RELEASE_TESTS.glob("test-*.sh"))

#: ``source "$X_DIR/lib.sh"``, ``source "$REPO_ROOT/..."``, the ``$(dirname ...)`` forms and the
#: helper container's ``/ot-lib`` mount of ``lib/``.
_SOURCE = re.compile(r'^\s*(?:source|\.)\s+"?(?P<target>[^\n#;]+?\.sh)"?\s*$', re.MULTILINE)
_DEFINITION = re.compile(r"^\s*([A-Za-z_]\w*)\s*\(\)\s*[{(]")
#: A word where bash would run it as a command (``((`` is arithmetic, not a subshell).
_CALL = re.compile(
    r"(?:^|(?<!\()\((?!\()|[;&|{!]|\b(?:if|then|do|else|elif|while|until)\b)"
    r"\s*([A-Za-z_]\w*)(?=$|\s|;|\))"
)
_WORD = re.compile(r"[A-Za-z_]\w*")
_HEREDOC = re.compile(r"(?<!<)<<-?\s*\\?['\"]?([A-Za-z_]\w*)")
#: Defined by a block the upgrade rehearsal cuts out of the installer and sources at run time.
_RUNTIME_SOURCED = frozenset({"release_signing_begin", "release_signing_check_staged"})


def _code(text: str) -> list[str]:
    """The lines bash parses as commands: comments, here-document bodies and the body of a
    multi-line ``-c '...'`` program are blanked."""
    lines: list[str] = []
    heredoc_end, in_program = "", False
    for line in text.splitlines():
        if heredoc_end:
            heredoc_end = "" if line.strip() == heredoc_end else heredoc_end
            lines.append("")
        elif in_program:
            in_program = not line.startswith("'")
            lines.append("")
        else:
            lines.append("" if line.lstrip().startswith("#") else line)
            heredoc = _HEREDOC.search(lines[-1])
            heredoc_end = heredoc.group(1) if heredoc else ""
            in_program = lines[-1].endswith(" -c '")
    return lines


def _resolve(target: str, sourcing_file: Path) -> Path | None:
    """The file a ``source`` line names, whatever variable or ``$(...)`` its path starts with."""
    suffix = re.sub(r"^.*(\$\{?\w+\}?|\)|/ot-lib)/", "", target)
    bases = (sourcing_file.parent, RELEASE_TESTS / "lib", REPO_ROOT)
    return next((base / suffix for base in bases if (base / suffix).is_file()), None)


def _sourced_files(script: Path) -> set[Path]:
    seen: set[Path] = set()
    todo = [script]
    while todo:
        path = todo.pop().resolve()
        if path in seen:
            continue
        seen.add(path)
        for match in _SOURCE.finditer("\n".join(_code(path.read_text(encoding="utf-8")))):
            found = _resolve(match.group("target"), path)
            if found is not None:
                todo.append(found)
    return seen


def _split_functions(path: Path) -> tuple[list[str], dict[str, list[str]]]:
    """(top-level lines, function name -> body lines), by this repository's layout: a body runs
    from its ``name() {`` line to the closing brace at the same indent."""
    top: list[str] = []
    functions: dict[str, list[str]] = {}
    name, indent = "", ""
    for line in _code(path.read_text(encoding="utf-8")):
        if name:
            functions[name].append(line)
            if line in (f"{indent}}}", f"{indent})"):
                name = ""
            continue
        definition = _DEFINITION.match(line)
        if not definition:
            top.append(line)
            continue
        body = line[definition.end() :]
        functions[definition.group(1)] = [body]
        if not body.rstrip().endswith(("}", ")")):
            name, indent = definition.group(1), line[: len(line) - len(line.lstrip())]
    return top, functions


def _repository_functions() -> set[str]:
    libs = [*RELEASE_TESTS.glob("lib/*.sh"), *(REPO_ROOT / "scripts" / "lib").glob("*.sh")]
    return {name for lib in libs for name in _split_functions(lib)[1]}


def undefined_calls(script: Path) -> set[str]:
    known = _repository_functions()
    roots: list[str] = []
    defined: dict[str, list[str]] = {}
    for path in _sourced_files(script):
        top, functions = _split_functions(path)
        roots += top
        defined.update(functions)
        if path == script.resolve():
            roots += [line for body in functions.values() for line in body]
    missing: set[str] = set()
    reached: set[str] = set()
    todo = roots
    while todo:
        line = todo.pop()
        missing |= set(_CALL.findall(line)) & known - defined.keys() - _RUNTIME_SOURCED
        # Any mention reaches a function: phases are dispatched by name (`phase 00 phase_00_x`).
        for name in set(_WORD.findall(line)) & defined.keys() - reached:
            reached.add(name)
            todo += defined[name]
    return missing


@pytest.mark.unit
def test_the_scan_sees_every_scenario() -> None:
    assert len(SCENARIOS) >= 5, SCENARIOS


@pytest.mark.unit
@pytest.mark.parametrize("script", SCENARIOS, ids=lambda p: p.name)
def test_a_scenario_sources_every_function_it_can_reach(script: Path) -> None:
    assert len(_sourced_files(script)) >= 8, "the source lines were not followed"
    assert not undefined_calls(script), f"{script.name} calls functions it never sources"
