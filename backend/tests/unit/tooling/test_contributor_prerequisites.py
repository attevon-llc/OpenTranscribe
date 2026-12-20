"""The contributor docs' "Host prerequisites" table names the files that pin each tool.

Both contributor pages (``docs/CONTRIBUTING.md`` and the docs-site developer guide) must name
every pin file, and the Docker Compose minimum they state must equal ``OT_COMPOSE_MIN_VERSION``
in ``opentranscribe.sh``, so a bump of a pin cannot leave the docs telling contributors the
old thing.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
DOCS = [
    REPO_ROOT / "docs" / "CONTRIBUTING.md",
    REPO_ROOT / "docs-site" / "docs" / "developer-guide" / "contributing.md",
]
PIN_FILES = [
    "frontend/.nvmrc",
    "engine/rust-toolchain.toml",
    "scripts/engine/engine-cargo-hook.sh",
    "OT_COMPOSE_MIN_VERSION",
    "backend/venv/bin/pre-commit install --install-hooks",
]


def _code_compose_min() -> str:
    text = (REPO_ROOT / "opentranscribe.sh").read_text()
    match = re.search(r'^OT_COMPOSE_MIN_VERSION="([\d.]+)"', text, re.MULTILINE)
    assert match, "OT_COMPOSE_MIN_VERSION not found in opentranscribe.sh"
    return match.group(1)


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
@pytest.mark.parametrize("pin", PIN_FILES)
def test_doc_names_pin_file(doc: Path, pin: str) -> None:
    assert pin in doc.read_text(), f"{doc.relative_to(REPO_ROOT)} does not name {pin}"


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_doc_compose_minimum_matches_code(doc: Path) -> None:
    versions = re.findall(r"Compose (\d+\.\d+\.\d+)", doc.read_text())
    assert versions, f"{doc.relative_to(REPO_ROOT)} states no Compose minimum"
    assert set(versions) == {_code_compose_min()}


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_doc_has_no_bare_pip_install_precommit(doc: Path) -> None:
    assert "pip install pre-commit" not in doc.read_text()
