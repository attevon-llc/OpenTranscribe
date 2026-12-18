"""opentranscribe.sh keeps standalone copies of two helpers; they must not drift from common.sh.

The script is sometimes run without ``scripts/lib/common.sh`` (see the sourcing note at the top of
``opentranscribe.sh``), so ``host_architecture`` and ``effective_deployment_mode`` are defined in
both places. The bodies are compared with whitespace and `;` removed (layout may differ).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
COMMON_SH = REPO_ROOT / "scripts" / "lib" / "common.sh"
OPENTRANSCRIBE = REPO_ROOT / "opentranscribe.sh"


def _body(text: str, name: str, indent: str = "") -> str:
    m = re.search(rf"^{indent}{name}\(\) \{{\n.*?^{indent}\}}\n", text, re.S | re.M)
    assert m, name
    # Layout is not part of the contract: scripts/lib/common.sh is shfmt-formatted, the manager's
    # copy is not yet, so compare the tokens with all whitespace and `;` separators removed.
    return re.sub(r"[\s;]+", "", m.group(0))


@pytest.mark.parametrize("name", ["host_architecture", "effective_deployment_mode"])
def test_opentranscribe_fallback_matches_common(name: str):
    canonical = _body(COMMON_SH.read_text(encoding="utf-8"), name)
    fallback = _body(OPENTRANSCRIBE.read_text(encoding="utf-8"), name, indent="    ")
    assert canonical == fallback
