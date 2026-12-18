"""Every consumer of ``TEST_MEDIA_DIR`` shares one host-neutral default.

The default used to be a path on one developer's machine, so a release preflight run
anywhere else warned about missing fixtures that ``provision-test-media.sh`` had written
elsewhere. All of them now resolve under the XDG cache directory.
"""

from __future__ import annotations

import re

import pytest

from tests.unit.support._shell_extract import REPO_ROOT

pytestmark = pytest.mark.unit

CONSUMERS = [
    "scripts/release/10-preflight.sh",
    "scripts/release-tests/test-fresh-install.sh",
    "scripts/release-tests/test-upgrade.sh",
    "scripts/release-tests/provision-test-media.sh",
]
EXPECTED = "${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/test-media"


@pytest.mark.parametrize("rel", CONSUMERS)
def test_default_is_the_shared_host_neutral_path(rel):
    text = (REPO_ROOT / rel).read_text(encoding="utf-8")
    match = re.search(r"^TEST_MEDIA_DIR=\"\$\{TEST_MEDIA_DIR:-(.+)\}\"$", text, re.M)

    assert match, rel
    assert match.group(1) == EXPECTED
