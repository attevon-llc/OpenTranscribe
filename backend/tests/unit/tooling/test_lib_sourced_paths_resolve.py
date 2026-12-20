"""Every file a ``scripts/lib`` library sources exists (a wrong path only prints "No such file").

``test-data-sweep.sh`` sourced ``scripts/testrun-registry.sh`` (the file is under ``scripts/test/``);
bash carried on, so every ``run-dev-tests.sh`` call printed the error and ran without the registry.
The path forms below are the ones the libraries use; a ``source`` of any other form is
reported, so a new idiom cannot slip past this check unread.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
LIB = REPO / "scripts" / "lib"

_CD_FORM = re.compile(
    r'^"\$\(cd "\$\(dirname "\$\{BASH_SOURCE\[0\]\}"\)(?P<up>(?:/[\w.]+)*)" && pwd\)/(?P<file>[\w.-]+\.sh)"$'
)
_DIRNAME_FORM = re.compile(r'^"\$\(dirname "\$\{BASH_SOURCE\[0\]\}"\)/(?P<file>[\w.-]+\.sh)"$')
_DIRVAR_FORM = re.compile(r'^"\$_\w*DIR/(?P<file>[\w.-]+\.sh)"$')
_ROOT_FORM = re.compile(r'^"\$REPO_ROOT/(?P<path>[\w./-]+\.sh)"$')


def _targets(script: Path) -> list[tuple[int, str, Path | None]]:
    found: list[tuple[int, str, Path | None]] = []
    for number, line in enumerate(script.read_text(encoding="utf-8").splitlines(), 1):
        match = re.match(r"^\s*(?:source|\.)\s+(\S.*?)\s*(?:#.*)?$", line)
        if not match or not match.group(1).startswith('"$'):
            continue
        arg = match.group(1)
        if re.search(r"/\$\w+\.sh\"$", arg):  # a module chosen at run time: nothing to resolve
            continue
        if m := _CD_FORM.match(arg):
            found.append((number, arg, (script.parent / m["up"].lstrip("/") / m["file"]).resolve()))
        elif (m := _DIRNAME_FORM.match(arg)) or (m := _DIRVAR_FORM.match(arg)):
            found.append((number, arg, script.parent / m["file"]))
        elif m := _ROOT_FORM.match(arg):
            found.append((number, arg, REPO / m["path"]))
        else:
            found.append((number, arg, None))
    return found


def test_every_sourced_path_in_scripts_lib_resolves() -> None:
    missing, unreadable = [], []
    for script in sorted(LIB.glob("*.sh")):
        for number, arg, target in _targets(script):
            where = f"{script.name}:{number} {arg}"
            if target is None:
                unreadable.append(where)
            elif not target.is_file():
                missing.append(f"{where} -> {target}")
    assert not missing, "sourced file does not exist:\n" + "\n".join(missing)
    assert not unreadable, "unrecognised source form, extend the parser:\n" + "\n".join(unreadable)


def test_the_parser_sees_the_sources_it_guards() -> None:
    sweep = _targets(LIB / "test-data-sweep.sh")
    assert [t.name for _, _, t in sweep if t] == ["testrun-registry.sh"]


def test_a_repo_root_source_is_resolved_against_the_repository(tmp_path: Path) -> None:
    script = tmp_path / "x.sh"
    script.write_text(
        'source "$REPO_ROOT/scripts/lib/model-cache-dir.sh"\n'
        'source "$REPO_ROOT/scripts/lib/no-such-library.sh"\n',
        encoding="utf-8",
    )
    (_, _, real), (_, _, gone) = _targets(script)
    assert real is not None and real.is_file()
    assert gone is not None and not gone.is_file()
