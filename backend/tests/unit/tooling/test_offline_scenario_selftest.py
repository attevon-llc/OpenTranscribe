"""Scenario O's own checks can fail: ``selftest-offline.sh`` runs in the unit suite (D-053, L2).

``scripts/release-tests/selftest-offline.sh`` drives the real ``test-offline-install.sh`` checks against
a fake ``docker`` (no daemon, no image, no network): a planted pull, a missing load event, an image id
that differs, an archive with no tag, a compose image no archive names, and cleanup that stays in its
namespace. Nothing ran it, so a check could rot into a pass. The rehearsal's daemon already holds every
image, which is why an untagged archive must be caught here and not by a stack that starts anyway.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
SELFTEST = REPO_ROOT / "scripts" / "release-tests" / "selftest-offline.sh"


@pytest.mark.unit
def test_the_offline_scenario_selftest_passes_every_case() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DOCKER_", "OT_SCENARIO"))}
    proc = subprocess.run(
        [str(SELFTEST)],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        stdin=subprocess.DEVNULL,
        timeout=300,
    )
    summary = re.search(r"^(\d+) passed, (\d+) failed$", proc.stdout, re.M)
    assert proc.returncode == 0 and summary, proc.stdout[-4000:] + proc.stderr[-2000:]
    assert summary.group(2) == "0" and int(summary.group(1)) >= 25, summary.group(0)
