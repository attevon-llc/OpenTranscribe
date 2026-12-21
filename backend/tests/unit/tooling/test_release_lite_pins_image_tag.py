"""Scenario C (lite) pins ``OT_IMAGE_TAG`` to the build under test (D-050, F7).

Phase 03 pinned the frontend, the workers and the prod overlay's ``ot-engine`` by name, but the
lite overlay re-defines ``ot-engine`` through ``${OT_IMAGE_TAG:-latest}`` and ``docs`` resolves
through it too. With ``RELEASE_REHEARSE_SOURCE=origin`` the installer writes
``OT_IMAGE_TAG=latest``, so with ``PULL_POLICY=never`` the stack either found no image or ran a
stale ``:latest`` engine. ``test-fresh-install.sh`` already pins the one line; lite now does too.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]
_LITE = _REPO / "scripts" / "release-tests" / "test-lite-mode.sh"
_LITE_OVERLAY = _REPO / "deploy" / "compose" / "docker-compose.lite.yml"


def _phase_03() -> str:
    text = _LITE.read_text(encoding="utf-8")
    start = text.index("phase_03_pin_and_layer_overlays() {")
    return text[start : text.index("\n}\n", start)]


def test_the_lite_overlay_resolves_an_image_through_ot_image_tag():
    """Non-vacuity: the pin matters only while the overlay reads the variable."""
    assert "${OT_IMAGE_TAG:-latest}" in _LITE_OVERLAY.read_text(encoding="utf-8")


def test_phase_03_pins_ot_image_tag_to_the_build_under_test():
    body = _phase_03()
    pin = re.compile(r'^\s*sc_env_set "\$target/\.env" OT_IMAGE_TAG "\$LOCAL_IMAGE_TAG"\s*$', re.M)
    assert pin.search(body), (
        "phase 03 must write OT_IMAGE_TAG=$LOCAL_IMAGE_TAG into the install's .env"
    )
    # Before the namespace step, which is the last write to .env and must see the final file.
    assert body.index("OT_IMAGE_TAG") < body.index('sc_apply_namespace "$target"')
