"""The upgrade scenario re-checks that it runs the build under test after every pull (D-050, F9).

``gr_assert_release_images_are_the_code_under_test`` ran once, before phase 02. Phases 08 and 17
run ``update`` and phase 17b ``update-full``; both call ``docker compose pull``, and only the
forced ``pull_policy: never`` kept a published ``:<version>`` from replacing the local build.
Nothing would have noticed if it had. The driver now asserts the images again after each of them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_DRIVER = Path(__file__).resolve().parents[4] / "scripts" / "release-tests" / "test-upgrade.sh"


def _driver_lines() -> list[str]:
    text = _DRIVER.read_text(encoding="utf-8")
    return [line.strip() for line in text[text.index("# ─── Driver") :].splitlines()]


@pytest.mark.parametrize(
    "phase",
    [
        "phase 01b phase_01b_build_docs_image",
        "phase 08 phase_08_start_new",
        "phase 17 phase_17_roll_forward_again",
        "phase 17b uv_phase_variants",
    ],
)
def test_the_images_are_asserted_right_after(phase):
    lines = _driver_lines()
    assert lines.count(phase) == 1, phase
    assert lines[lines.index(phase) + 1] == "ut_assert_release_images", lines[
        lines.index(phase) + 1
    ]


def test_the_assertion_names_every_image_the_upgraded_stack_runs():
    text = _DRIVER.read_text(encoding="utf-8")
    body = text[text.index("ut_assert_release_images() {") :]
    body = body[: body.index("\n}\n")]
    assert (
        'gr_assert_release_images_are_the_code_under_test "$LOCAL_IMAGE_TAG" backend frontend docs engine'
        in body
    )
