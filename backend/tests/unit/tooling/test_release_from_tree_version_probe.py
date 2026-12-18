"""The upgrade scenario finds the ``/api/version`` endpoint in a FROM tree of either layout.

``test-upgrade.sh`` decides whether B-5 (``/api/version`` after a rollback) can run by looking
for the endpoint's module in the worktree of the release being upgraded FROM. The module moved
to a domain folder (BE-6), so a FROM tree has it at the old flat path or at the new one. A probe
that knows one path only would skip B-5 for every release of the other layout, silently.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import script_text

_REPO_ROOT = Path(__file__).resolve().parents[4]
_RELEASE_TESTS = _REPO_ROOT / "scripts" / "release-tests"
_VERSIONS = _RELEASE_TESTS / "lib" / "versions.sh"
_BASH = shutil.which("bash") or "/bin/bash"

_FLAT = "backend/app/api/endpoints/version.py"  # move-map: keep
_DOMAIN = "backend/app/api/endpoints/system/version.py"


def _probe(tree: Path) -> int:
    return subprocess.run(  # fixed argv: bash sourcing the repo's versions.sh
        [
            _BASH,
            "-c",
            f'source "{_VERSIONS}"; ver_tree_has_version_endpoint "$1"',
            "probe",
            str(tree),
        ],
        env={"REPO_ROOT": str(_REPO_ROOT), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=60,
    ).returncode


@pytest.mark.parametrize("layout", [_FLAT, _DOMAIN], ids=["flat-layout", "domain-layout"])
def test_a_from_tree_of_either_layout_has_the_endpoint(tmp_path: Path, layout: str) -> None:
    module = tmp_path / layout
    module.parent.mkdir(parents=True)
    module.write_text("")
    assert _probe(tmp_path) == 0


def test_a_from_tree_without_the_module_has_no_endpoint(tmp_path: Path) -> None:
    (tmp_path / "backend/app/api/endpoints").mkdir(parents=True)
    assert _probe(tmp_path) == 1


def test_this_tree_has_the_endpoint_where_the_probe_looks() -> None:
    assert (_REPO_ROOT / _DOMAIN).is_file()
    assert _probe(_REPO_ROOT) == 0


def test_the_upgrade_scenario_uses_the_probe() -> None:
    text = script_text(_RELEASE_TESTS / "test-upgrade.sh")
    assert 'ver_tree_has_version_endpoint "$from_worktree"' in text
