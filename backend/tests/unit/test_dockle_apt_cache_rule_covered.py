"""Dockle's apt-cache rule is ignored only while hadolint still checks our own layers.

``scripts/lib/scan-dockle.sh`` (sourced by ``scripts/security/security-scan.sh``) passes
``--ignore DKL-DI-0005`` to dockle: the rule fails on the python:3.13-slim-trixie base layer,
which clears the apt lists with apt 3's ``apt-get dist-clean`` that dockle v0.4.15 does not
recognise (goodwithtech/dockle#282). That ignore is
only safe while hadolint's DL3009 (delete the apt lists after installing) gates every RUN line
we write, so the two settings are pinned together here.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]


def _dockle_ignores() -> set[str]:
    source = (ROOT / "scripts" / "lib" / "scan-dockle.sh").read_text()
    return set(re.findall(r"--ignore\s+([A-Z]+-[A-Z]+-\d{4})", source))


def _hadolint_ignored() -> set[str]:
    config = yaml.safe_load((ROOT / ".hadolint.yaml").read_text())
    return set(config.get("ignored") or [])


def test_the_dockle_ignore_is_paired_with_hadolint_dl3009():
    assert "DKL-DI-0005" in _dockle_ignores(), "the dockle ignore this test guards is gone"
    assert "DL3009" not in _hadolint_ignored(), (
        "dockle's DKL-DI-0005 is ignored for the base image's `apt-get dist-clean`; with "
        "hadolint DL3009 also ignored, nothing checks that our own RUN lines clear the apt lists"
    )


def test_every_ignored_dockle_rule_is_explained_next_to_it():
    """An ignore without a reason beside it cannot be re-evaluated when dockle is upgraded."""
    source = (ROOT / "scripts" / "lib" / "scan-dockle.sh").read_text()
    match = re.search(r"local dockle_args=\((.*?)\n\s*\)\n", source, re.S)
    assert match is not None, "scan-dockle.sh no longer builds a dockle_args array"
    block = match.group(1)
    assert "DKL-DI-0005" in block
    assert "dist-clean" in block and "#282" in block
