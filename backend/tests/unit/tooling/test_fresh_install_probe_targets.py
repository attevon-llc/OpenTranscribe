"""A rehearsal assertion must measure the stack UNDER TEST, and must not race it.

Two defects found on the v0.5.0 rehearsal (2026-09-13), both in
`test-fresh-install.sh`'s phase 06, both of which failed against a **working**
deployment. Neither was a product bug, and each cost a full scenario run to find.

**1. Wrong stack.** The GPU-residency probe of the old `diar-native-smoke.sh` hardcoded
`ENV_FILE="$REPO_ROOT/.env"`, so it compared the freshly-installed TEST deployment's sidecar
against the **developer's dev-stack** `GPU_DEVICE_ID` and failed against a working deployment.
Its successor, `engine-smoke.sh`, resolves the stack through compose labels and takes
`--project`; the scenario must hand it its own project (`GR_SCENARIO_PROJECT`), or it measures
whichever stack happens to be live. This is the repo's own `readiness-probe-target` shape.

**2. Racing the indexer.** `status=completed` means the TRANSCRIPT is written;
indexing into OpenSearch is a separate async Celery task. The hybrid-search
assertion fired one query the instant the file completed and asserted on it. It saw
**0 hits while `transcript_chunks` held 18 documents** by the time the failure was
investigated. Same class as the speaker-embedding race already fixed in
`test-lite-mode.sh`.

These are scanned structurally rather than executed: running them needs a real
installed deployment, a GPU and OpenSearch. Each check therefore carries a
must-fire control proving the scan can see the defect it describes — a scanner that
silently matches nothing reports a clean tree.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
FRESH_INSTALL = REPO_ROOT / "scripts" / "release-tests" / "test-fresh-install.sh"
ENGINE_SMOKE = REPO_ROOT / "scripts" / "engine" / "engine-smoke.sh"


def test_the_files_this_scans_exist():
    """GUARD THE GUARD: a missing path would make every scan below vacuously green."""
    assert FRESH_INSTALL.is_file(), f"missing {FRESH_INSTALL}"
    assert ENGINE_SMOKE.is_file(), f"missing {ENGINE_SMOKE}"


def test_the_engine_probe_takes_an_explicit_project():
    """THE property for defect 1. A caller must be able to aim it at another deployment."""
    source = ENGINE_SMOKE.read_text(encoding="utf-8")

    # shfmt writes a multi-pattern case arm as `--fresh | --project)`.
    assert re.search(r"--fresh\s*\|\s*--project\)", source), (
        "engine-smoke.sh cannot be aimed at a named compose project, so it would measure "
        "whichever stack is live instead of the one under test"
    )


def test_the_scenario_aims_the_probe_at_its_own_deployment():
    """The override is useless unless the caller actually passes it."""
    lines = FRESH_INSTALL.read_text(encoding="utf-8").splitlines()
    call_at = next(
        (i for i, line in enumerate(lines) if "engine-smoke.sh" in line and "--json" in line),
        None,
    )
    assert call_at is not None, "the scenario no longer invokes engine-smoke.sh --json"

    # The invocation is a line continuation, so --project sits on the same or the next line.
    block = "\n".join(lines[call_at : call_at + 2])
    assert '--project "$GR_SCENARIO_PROJECT"' in block, (
        f"engine-smoke.sh is invoked without the scenario's own project:\n{block}\n"
        "It would measure the wrong stack."
    )


def test_the_hybrid_search_assertion_is_polled_not_single_shot():
    """THE property for defect 2. Indexing is async; one query right after completion races it."""
    source = FRESH_INSTALL.read_text(encoding="utf-8")

    idx = source.index('as_assert_ge "hybrid search returns hits"')
    # The loop that feeds it must sit in the ~25 lines immediately above the assertion.
    preceding = source[:idx].rsplit("\n", 25)[-1] if "\n" in source[:idx] else source[:idx]
    window = "\n".join(source[:idx].splitlines()[-25:])

    assert "ac_search" in window, "the assertion no longer has a visible search call above it"
    assert re.search(r"for\s+\w+\s+in\s+\$\(seq\b", window), (
        "the hybrid-search assertion is single-shot. `status=completed` means the transcript "
        "is written, not that OpenSearch has indexed it — this assertion has already failed "
        "with 0 hits against an index that held 18 documents. Poll, as test-lite-mode.sh does."
    )
    assert "sleep" in window, "a retry loop with no sleep spins instead of waiting"
    assert preceding is not None  # keeps the narrower slice meaningful to a reader


def test_the_poll_detector_would_notice_the_single_shot_form():
    """GUARD THE GUARD: prove the scan distinguishes polled from unpolled.

    The pre-fix body is reproduced here verbatim in shape; it must NOT satisfy the
    check above, or that check could never have failed on the code it was written for.
    """
    single_shot = """
            local hits
            hits=$(ac_search "the" | python3 -c 'print(1)')
            as_assert_ge "hybrid search returns hits" "$hits" 1
"""
    assert re.search(r"for\s+\w+\s+in\s+\$\(seq\b", single_shot) is None
    assert "sleep" not in single_shot
