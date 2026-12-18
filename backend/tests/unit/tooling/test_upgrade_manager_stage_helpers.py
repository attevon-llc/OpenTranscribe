"""Staging ``common.sh`` alone produces a manager that fails at run time.

``scripts/lib/common.sh`` resolves its helpers relative to **its own directory**::

    voiceprint_helper_path() {
      here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
      echo "$here/voiceprint-backup.py"
    }

``test-upgrade.sh``'s ``_stage_manager_at`` copied ``opentranscribe.sh`` and
``scripts/lib/common.sh`` into a staging directory and nothing else, so the staged manager had
a ``common.sh`` whose one runtime dependency was absent.

Observed 2026-09-07: the upgrade hop reached phase 06b, ran ``./opentranscribe.sh backup``,
and aborted with

    ❌ Voiceprint export failed — this backup is INCOMPLETE.

Phases 07-18 never ran. **And the reason was invisible**: the helper-missing message was
echoed to *stdout*, which in ``export`` mode IS the artifact
(``_voiceprint_run ... > "$out_file"``), and the failure path then ``rm -f``'d it. Diagnosing
it meant reading the staging function, not the logs. Both halves are fixed — the message goes
to stderr, and the helper is staged.

⚠️ This test exists because the *enumeration* is the fragile part, not the copy. A second
sibling helper added to ``common.sh`` would reproduce this exactly, and would again only show
up as an unexplained failure several phases into a long rehearsal.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import COMMON_MODULES
from tests.unit.support._shell_extract import common_text
from tests.unit.support._shell_extract import script_text

REPO_ROOT = Path(__file__).resolve().parents[4]
COMMON_SH = REPO_ROOT / "scripts" / "lib" / "common.sh"
UPGRADE = REPO_ROOT / "scripts" / "release-tests" / "test-upgrade.sh"
STAGING_LIB = REPO_ROOT / "scripts" / "release-tests" / "lib" / "compose-patch.sh"

# `$here/<path>` — how common.sh names a helper it needs at run time, from its own folder.
_SIBLING = re.compile(r'"?\$here/([A-Za-z0-9._/-]+)"?')


def _siblings_common_sh_needs() -> set[str]:
    """Repo-relative paths of the helpers (``$here`` is ``scripts/lib``)."""
    here = COMMON_SH.parent.relative_to(REPO_ROOT)
    return {os.path.normpath(here / found) for found in _SIBLING.findall(common_text())}


@pytest.mark.skipif(not COMMON_SH.is_file(), reason="scripts/lib/common.sh not in this checkout")
def test_the_sibling_helper_set_is_not_empty():
    """Non-vacuity: an empty set would make the real check below pass for free."""
    siblings = _siblings_common_sh_needs()
    assert siblings, (
        "no `$here/<file>` references found in scripts/lib/common.sh. Either the helper "
        "resolution changed shape (re-point this scanner) or the coupling is gone and "
        "this module can be deleted — do not leave it passing over nothing."
    )
    assert "scripts/ops/voiceprint-backup.py" in siblings, (
        f"voiceprint-backup.py is no longer resolved via $here (found: {sorted(siblings)}); "
        "this module's premise needs re-checking"
    )


@pytest.mark.skipif(
    not COMMON_SH.is_file() or not UPGRADE.is_file(),
    reason="scripts/lib/common.sh or test-upgrade.sh not in this checkout",
)
def test_every_helper_common_sh_needs_is_staged_beside_it():
    # test-upgrade.sh stages through cp_copy_manager_helpers, which copies the list in the library.
    assert "cp_copy_manager_helpers" in script_text(UPGRADE)
    staging = STAGING_LIB.read_text(encoding="utf-8")
    missing = [name for name in sorted(_siblings_common_sh_needs()) if name not in staging]
    assert not missing, (
        "test-upgrade.sh stages scripts/lib/common.sh but never copies these helpers it "
        f"resolves at run time: {missing}. The staged manager will fail mid-rehearsal — "
        "this is exactly how `./opentranscribe.sh backup` aborted the upgrade hop at "
        "phase 06b, taking phases 07-18 with it."
    )


def test_every_module_common_sh_sources_is_staged_beside_it():
    """common.sh refuses to load without the concerns it sources from its own folder."""
    staging = STAGING_LIB.read_text(encoding="utf-8")
    missing = [m for m in COMMON_MODULES if f"scripts/lib/{m}" not in staging]
    assert not missing, f"cp_copy_manager_helpers never stages: {missing}"


@pytest.mark.skipif(not COMMON_SH.is_file(), reason="scripts/lib/common.sh not in this checkout")
def test_the_helper_missing_message_goes_to_stderr_not_the_artifact():
    """In export mode stdout IS the backup artifact, and it is deleted on failure.

    A diagnostic written there is not merely misplaced — it is destroyed, which is what
    made this cost a full rehearsal cycle to find.
    """
    text = common_text()
    block = re.search(r'if \[ ! -f "\$helper" \]; then(?P<body>.*?)\n\s*return 1', text, re.S)
    assert block, "the helper-missing branch in _voiceprint_run has moved; re-point this guard"

    offenders = [
        line.strip()
        for line in block.group("body").splitlines()
        if line.strip().startswith("echo ") and ">&2" not in line
    ]
    assert not offenders, (
        "these diagnostics go to stdout, which os_export_speaker_indices redirects into "
        "the artifact file and then rm -f's on failure — so the operator is told the "
        "export failed and never told why:\n  " + "\n  ".join(offenders)
    )
