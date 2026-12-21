"""The release-stage staleness gate for visual baselines must actually fire.

A committed screenshot baseline is a picture of what the UI should look like.
When `frontend/src` changes and the baselines are not re-captured, they describe
an app that no longer exists — and nothing reported it: the images went 28
frontend commits stale, six of the ten surfaces were being skipped the whole
time, and the suite stayed green throughout.

`scripts/release/30-verify.sh` now records a `visual-baselines-fresh` criterion
that compares two git facts. `test_release_criteria_wiring.py` already proves the
id is declared and recorded; it cannot prove the comparison WORKS. This does, by
running the real fragment out of the real script against throwaway git repos in
three states — fresh, drifted, re-captured — because a gate that always reports 0
is indistinguishable from a clean tree, which is the exact failure mode the whole
visual suite was suffering from.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
VERIFY_SH = REPO_ROOT / "scripts" / "release" / "30-verify.sh"
BASELINE_DIR = "backend/tests/e2e/__screenshots__"


def _drift_expression() -> str:
    """Pull the real drift computation out of 30-verify.sh.

    Extracted rather than re-implemented: a copy in the test would keep passing
    after the script's own logic was changed or deleted.
    """
    source = VERIFY_SH.read_text(encoding="utf-8")
    pathspec = re.search(r"^VISUAL_UI_PATHSPEC=\(\n.*?^\)$", source, re.M | re.S)
    assert pathspec, "the VISUAL_UI_PATHSPEC array the drift count reads is gone from 30-verify.sh"
    match = re.search(r'^\s*(ui_drift="\$\(git log .*?\)"\s*)$', source, re.M)
    assert match, (
        "the `ui_drift=` computation is gone from 30-verify.sh — if the gate was "
        "renamed or removed, update this test rather than deleting it, because a "
        "silently absent staleness gate is what issue #777 was written about"
    )
    return pathspec.group(0) + "\n" + match.group(1).strip()


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _commit(repo: Path, path: str, content: str, message: str) -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)


def _measure_drift(repo: Path) -> int:
    """Run the script's own expression in *repo* and return the commit count."""
    script = (
        "set -uo pipefail\n"
        f'cd "{repo}"\n'
        f'baseline_commit="$(git log -1 --format=%H -- {BASELINE_DIR} 2>/dev/null || true)"\n'
        f"{_drift_expression()}\n"
        'printf "%s" "$ui_drift"\n'
    )
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"drift expression failed:\n{proc.stderr}"
    return int(proc.stdout.strip())


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A throwaway repo whose only commit refreshes the baselines."""
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q", ".")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "t")
    _commit(r, f"{BASELINE_DIR}/gallery-light.png", "img-v1", "baselines")
    return r


def test_baselines_newer_than_the_ui_report_no_drift(repo: Path) -> None:
    """The clean state. If this were the only case, a dead gate would pass it."""
    assert _measure_drift(repo) == 0


def test_ui_commits_after_the_baselines_are_counted(repo: Path) -> None:
    """The must-fire case — the 28-commit rot, in miniature."""
    _commit(repo, "frontend/src/App.svelte", "a", "ui 1")
    _commit(repo, "frontend/src/App.svelte", "ab", "ui 2")
    assert _measure_drift(repo) == 2, (
        "frontend/src moved twice after the baselines were committed and the gate "
        "did not notice. As written it would report a release as verified against "
        "screenshots of a UI that no longer exists."
    )


def test_re_capturing_the_baselines_clears_the_drift(repo: Path) -> None:
    """The gate must be self-clearing, or the only way past it is an override."""
    _commit(repo, "frontend/src/App.svelte", "a", "ui 1")
    assert _measure_drift(repo) == 1
    _commit(repo, f"{BASELINE_DIR}/gallery-light.png", "img-v2", "refresh baselines")
    assert _measure_drift(repo) == 0


def test_changes_outside_the_ui_do_not_count_as_drift(repo: Path) -> None:
    """Scoped to frontend/src. A backend commit is not a reason to re-shoot."""
    _commit(repo, "backend/app/main.py", "x = 1", "backend change")
    _commit(repo, "docs-site/docs/intro.md", "hi", "docs change")
    assert _measure_drift(repo) == 0, (
        "a non-UI commit counted as baseline drift. The gate would then fire on "
        "commits a re-capture cannot possibly fix, and get overridden by habit."
    )


@pytest.mark.parametrize(
    "path",
    [
        "frontend/src/lib/api/tags.contract.test.ts",
        "frontend/src/lib/api/tags.requests.spec.ts",
        "frontend/src/components/settings/__snapshots__/SettingsModal.test.ts.snap",
        "frontend/src/test-mocks/playerMocks.ts",
        "frontend/src/stores/__mocks__/auth.ts",
        "frontend/src/test-setup.ts",
    ],
)
def test_a_commit_that_touches_only_tests_is_not_drift(repo: Path, path: str) -> None:
    """A test file renders nothing, so re-capturing cannot change what it shows.

    2026-12-20: an axios bump that touched only two `*.test.ts` files made the
    blocking gate fail with nothing on screen changed. The only ways past were a
    pointless re-capture or an override, which is how gates get overridden by habit.
    """
    _commit(repo, path, "x", "tests only")
    assert _measure_drift(repo) == 0, f"a commit touching only {path} counted as UI drift"


def test_a_commit_with_a_test_and_a_component_still_counts(repo: Path) -> None:
    """The exclusion is per path, not per commit: a component change beside its test is drift."""
    (repo / "frontend/src/components").mkdir(parents=True)
    (repo / "frontend/src/components/Tag.svelte").write_text("<b/>", encoding="utf-8")
    (repo / "frontend/src/components/Tag.test.ts").write_text("t", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "component and test")
    assert _measure_drift(repo) == 1
