"""The orphan detector must scale with references, and give the old detector's answers.

``find_orphans`` once compared every fixture with every module and scanned every helper stem
over every file's text: 156 s of a 168 s commit hook on the real tree. These tests pin the work
count (a deterministic call count, never a wall-clock limit) and the output, against a frozen
copy of the old implementation (``orphans_reference.py``) on random trees that use every rule
the detector knows: conftest nesting, ``pytest_plugins``, ``name=`` fixtures, overrides,
imported fixtures, autouse, string requests, hyphenated helper stems and a file that does not parse.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from pathlib import PurePosixPath
from types import ModuleType

import pytest

_GUARDS = Path(__file__).resolve().parents[4] / "scripts" / "guards"
sys.path.insert(0, str(_GUARDS))

from audit_tests import orphans

from tests.eval.synthetic.rng import Rng

_REF_PATH = Path(__file__).with_name("orphans_reference.py")
_SPEC = importlib.util.spec_from_file_location("orphans_reference", _REF_PATH)
assert _SPEC is not None and _SPEC.loader is not None
reference: ModuleType = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(reference)

_NAMES = ("alpha", "beta", "gamma", "delta", "eps", "zeta", "eta", "theta")
_DIRS = ("", "a", "a/b", "c", "c/d")


def _fixture_def(rng: Rng, name: str, other: str) -> str:
    kind = rng.choice(("plain", "plain", "autouse", "renamed", "override", "uses_other"))
    if kind == "autouse":
        return f"@pytest.fixture(autouse=True)\ndef {name}():\n    return 1\n"
    if kind == "renamed":
        return f"@pytest.fixture(name='{name}_x')\ndef _{name}():\n    return 1\n"
    if kind == "override":
        return f"@pytest.fixture\ndef {name}({name}):\n    return {name}\n"
    if kind == "uses_other":
        return f"@pytest.fixture\ndef {name}({other}):\n    return 1\n"
    return f"@pytest.fixture\ndef {name}():\n    return 1\n"


def _module_source(rng: Rng, rel: str, helpers: list[str]) -> str:
    parts = ["import pytest\n"]
    folder = rel.rsplit("/", 1)[0] if "/" in rel else ""
    for name in rng.sample(_NAMES, rng.randint(0, 4)):
        parts.append(_fixture_def(rng, name, rng.choice(_NAMES)))
    if rng.chance(0.3):
        mod = f"{folder.replace('/', '.')}.conftest".lstrip(".")
        parts.append(f"from {mod} import {rng.choice(_NAMES)}\n")
    if rel.endswith("conftest.py") and rng.chance(0.3):
        plugin = f"{rng.choice(_DIRS).replace('/', '.')}.plug".lstrip(".")
        parts.append(f"pytest_plugins = ['{plugin}']\n")
    if rel.endswith("conftest.py") and rng.chance(0.3):
        parts.append("pytest_plugins = ['plug', 'a.plug']\n")
    for _ in range(rng.randint(0, 3)):
        parts.append(
            f"def test_{rng.randint(0, 999999)}({', '.join(rng.sample(_NAMES, rng.randint(0, 3)))}):\n    assert 1\n"
        )
    if rng.chance(0.3):
        parts.append(
            f"@pytest.mark.usefixtures('{rng.choice(_NAMES)}')\ndef test_u():\n    assert 1\n"
        )
    if helpers and rng.chance(0.5):
        parts.append(f"X = '{rng.choice(helpers)}'\n")
    if rng.chance(0.1):
        parts.append("if __name__ == '__main__':\n    pass\n")
    return "\n".join(parts)


def _random_tree(seed: int) -> dict[str, str]:
    rng = Rng(seed)
    rels: list[str] = []
    for folder in _DIRS:
        prefix = f"{folder}/" if folder else ""
        if rng.chance(0.6):
            rels.append(f"{prefix}conftest.py")
        rels.extend(f"{prefix}test_m{i}.py" for i in range(rng.randint(0, 3)))
        rels.extend(
            f"{prefix}{h}.py"
            for h in rng.sample(
                ("helper_a", "helper_b", "my-helper", "plug", "util"), rng.randint(0, 3)
            )
        )
    helper_stems = ["helper_a", "helper_b", "my-helper", "plug", "util"]
    tree = {rel: _module_source(rng, rel, helper_stems) for rel in rels}
    if rng.chance(0.5):
        tree["broken.py"] = "def (:\n"
    return tree


@pytest.mark.unit
@pytest.mark.parametrize("seed", range(60))
def test_matches_the_frozen_reference_on_random_trees(seed: int) -> None:
    tree = _random_tree(seed)
    assert orphans.find_orphans(tree) == reference.find_orphans(tree)


@pytest.mark.unit
def test_random_trees_exercise_both_categories_and_clean_cases() -> None:
    found = [f for seed in range(60) for f in orphans.find_orphans(_random_tree(seed))]
    assert {f.category for f in found} == {"orphan-fixture", "orphan-helper"}
    assert len(found) > 30


class _CountingPath(PurePosixPath):
    """A path type that counts how many paths the detector builds."""

    built = 0

    def __init__(self, *segments: str) -> None:
        super().__init__(*segments)
        type(self).built += 1


@pytest.mark.unit
def test_path_work_grows_with_files_not_with_the_fixture_module_cross_product(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 300 orphan fixtures x 300 modules: the old detector built a path object per pair (about
    # 270,000 here). The bound is a small multiple of fixtures + modules.
    size = 300
    tree = {
        f"pkg/test_m{i}.py": f"import pytest\n\n@pytest.fixture\ndef unused_{i}():\n    return 1\n\n"
        f"def test_t{i}(other_{i}):\n    assert other_{i}\n"
        for i in range(size)
    }
    _CountingPath.built = 0
    monkeypatch.setattr(orphans, "PurePosixPath", _CountingPath)
    found = orphans.find_orphans(tree)
    assert len(found) == size
    assert _CountingPath.built <= 20 * size
