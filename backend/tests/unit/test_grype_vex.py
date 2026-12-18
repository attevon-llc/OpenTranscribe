"""security/vex/*.openvex.json: what grype is told is fixed, and that it is told every time.

The FFmpeg the images build can carry backported fixes that NVD's version range
(``< 9.1``) cannot see, so grype reports them as CRITICAL. The OpenVEX document records each
one as ``fixed`` with its upstream evidence, scoped to the purl grype assigns the libraries
(``pkg:generic/ffmpeg@<version>``). A statement that outlived the version it was written for
would hide findings in a release nobody reviewed, hence the version cross-check against
backend/docker/ffmpeg.sh. OpenVEX spec: https://github.com/openvex/spec/blob/main/OPENVEX-SPEC.md
"""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
VEX_DIR = REPO / "security" / "vex"
SCAN_SCRIPT = REPO / "scripts" / "security" / "security-scan.sh"
GRYPE_LIB = REPO / "scripts" / "lib" / "scan-grype.sh"
FFMPEG_SCRIPT = REPO / "backend" / "docker" / "ffmpeg.sh"
STATUSES = {"not_affected", "affected", "fixed", "under_investigation"}


@cache
def _documents() -> dict[str, dict]:
    return {
        p.name: json.loads(p.read_text(encoding="utf-8"))
        for p in sorted(VEX_DIR.glob("*.openvex.json"))
    }


def _statements() -> list[tuple[str, dict]]:
    return [(name, st) for name, doc in _documents().items() for st in doc["statements"]]


def test_the_ffmpeg_vex_document_exists() -> None:
    assert "ffmpeg.openvex.json" in _documents()


@pytest.mark.parametrize("name", sorted(p.name for p in VEX_DIR.glob("*.openvex.json")))
def test_each_document_is_openvex(name: str) -> None:
    doc = _documents()[name]
    assert doc["@context"].startswith("https://openvex.dev/ns/v"), doc["@context"]
    for key in ("@id", "author", "timestamp", "version", "statements"):
        assert doc.get(key), f"{name}: missing required {key}"
    assert doc["statements"], f"{name}: no statements"


def test_every_statement_names_a_cve_a_product_and_its_evidence() -> None:
    statements = _statements()
    assert statements
    for name, st in statements:
        where = f"{name}: {st.get('vulnerability')}"
        assert re.fullmatch(r"CVE-\d{4}-\d{4,}", st["vulnerability"]["name"]), where
        assert st["status"] in STATUSES, where
        assert st.get("products") and all(p.get("@id") for p in st["products"]), where
        if st["status"] == "not_affected":
            assert st.get("justification") or st.get("impact_statement"), where
        else:
            assert re.search(r"https://\S+", st.get("status_notes", "")), (
                f"{where}: status_notes cites no evidence URL"
            )


def test_ffmpeg_statements_cover_exactly_the_pinned_ffmpeg() -> None:
    """Bumping FFMPEG_VERSION fails this until each statement is re-reviewed for the new release."""
    pinned = re.search(r'^FFMPEG_VERSION="([^"]+)"$', FFMPEG_SCRIPT.read_text(), re.MULTILINE)
    assert pinned
    products = [
        p["@id"]
        for _, st in _statements()
        for p in st["products"]
        if p["@id"].startswith("pkg:generic/ffmpeg")
    ]
    assert products, "no statement is scoped to the FFmpeg libraries"
    assert set(products) == {f"pkg:generic/ffmpeg@{pinned.group(1)}"}, products


def _grype_invocations() -> list[str]:
    text = "\n".join(p.read_text(encoding="utf-8") for p in (SCAN_SCRIPT, GRYPE_LIB))
    text = re.sub(r"\\\n", " ", text)
    # A bare `grype "..."` or one run as an `if ! grype "..."` condition.
    return [ln.strip() for ln in text.splitlines() if re.match(r"\s*(?:if\s+!\s+)?grype\s+\"", ln)]


def test_every_grype_scan_in_security_scan_passes_the_vex() -> None:
    """security-scan.sh and the scan-grype.sh it sources; the latter holds the grype leg."""
    invocations = _grype_invocations()
    assert len(invocations) >= 2, invocations  # the json report and the table copy, one target each
    missing = [ln for ln in invocations if '--vex "${vex}"' not in ln]
    assert not missing, "\n".join(missing)


def test_security_scan_reads_the_vex_from_this_directory() -> None:
    assert 'source "${SCRIPT_DIR}/lib/scan-grype.sh"' in SCAN_SCRIPT.read_text(encoding="utf-8")
    text = GRYPE_LIB.read_text(encoding="utf-8")
    assert 'VEX_DIR="${SCRIPT_DIR}/../security/vex"' in text
    assert '"${VEX_DIR}"/*.openvex.json' in text
