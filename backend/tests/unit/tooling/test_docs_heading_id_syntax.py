"""No docs heading carries a bare ``{#id}`` custom anchor.

This site compiles pages as MDX, where ``{#id}`` after a heading is parsed as a JavaScript
expression and fails the whole build ("Could not parse expression with acorn"). Pages link to the
generated slug instead. A lint pass once rewrote three headings to the bare form; the build only
runs at push time, so this test catches it at commit time.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
DOCS = REPO / "docs-site" / "docs"
BARE_ID = re.compile(r"^#{1,6} .*\{#[A-Za-z0-9_-]+\}\s*$")


def _bare_heading_ids(root: Path) -> list[str]:
    hits = []
    for page in sorted(root.rglob("*.md*")):
        for number, line in enumerate(page.read_text(encoding="utf-8").splitlines(), start=1):
            if BARE_ID.match(line):
                hits.append(f"{page.relative_to(root)}:{number}: {line.strip()}")
    return hits


@pytest.mark.unit
def test_no_docs_heading_uses_the_bare_id_form() -> None:
    hits = _bare_heading_ids(DOCS)
    assert not hits, "drop {#id} and link to the generated slug:\n" + "\n".join(hits)


@pytest.mark.unit
def test_the_check_finds_a_bare_id(tmp_path: Path) -> None:
    (tmp_path / "page.md").write_text(
        "## Title {#anchor}\n\n## Fine {/* #ok */}\n", encoding="utf-8"
    )
    hits = _bare_heading_ids(tmp_path)
    assert len(hits) == 1
    assert "{#anchor}" in hits[0]
