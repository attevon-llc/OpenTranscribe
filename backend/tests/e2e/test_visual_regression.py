"""E2E visual-regression screenshot baselines.

Pixel-level regression guard for the four primary surfaces touched by the
frontend component refactor (branch: refactor/frontend-overhaul), captured in
BOTH light and dark themes:

- gallery / home (``/``)
- file-detail / transcript (``/files/{uuid}``)
- speakers (``/speakers``)
- the Settings modal

pytest-playwright (Python) has no built-in ``to_have_screenshot`` (that's the
JS runner), so this implements a pragmatic approach: take a full-page
``page.screenshot`` at a FIXED viewport and compare against a committed baseline
PNG under ``__screenshots__/`` using a small numpy pixel diff (numpy + Pillow are
already project deps — no new dependency). A change fails only when the fraction
of differing pixels exceeds a small tolerance (anti-aliasing slack).

**To refresh the baselines, use the wrapper — not the env var**::

    ./scripts/test/e2e/update-visual-baselines.sh --reason "<what changed in the UI>"
    ./scripts/test/e2e/update-visual-baselines.sh --reason "..." --surface chat_trace

``UPDATE_SCREENSHOTS=1`` below is the raw mechanism and is deliberately NOT the
documented path. It writes whatever the stack in front of it renders, so run
against the shared dev stack it bakes the developer's own library content into
the reference image — which is not hypothetical: ``chat_trace`` reproduced
*itself* to 0.0253% on the shared stack while differing 3.06% from the committed
baseline, entirely because masked chips carrying real corpus counts changed the
flex-wrap point of their row. The wrapper refuses the shared stack, stands up the
isolated seeded one, shows the per-surface diff before anything is accepted, and
records the reason and the commit each image came from.

Then re-run WITHOUT update mode to compare against the committed baselines::

    pytest backend/tests/e2e/test_visual_regression.py -v \
        --base-url=... --backend-url=...   # the isolated stack's ports

Requirements:
- An ISOLATED, seeded stack — never the shared live dev stack (issue #451).
  The wrapper above starts one (``--fresh visual --port-offset 100``) and imports
  the neutral demo-bundle slice in ``scripts/test/e2e/visual-seed-corpus.json`` into it
  (#43: never the benchmark recordings); point ``--base-url``/``--backend-url``
  (or ``base_url``/``backend_url``, see conftest) at its ports. Keep it with
  ``--keep`` to compare against it.
- admin@example.com / password (seeded automatically on a fresh deployment)

Why isolation is not optional here (issue #451): ``gallery`` and ``file_detail``
are full-page captures of live, mutable, newest-first content, and
``transcribed_file_uuid`` below deliberately selects the NEWEST completed file
with segments — the same query the app itself uses. Against the shared dev
stack, any upload from any other session repoints that query at a different
file and invalidates the baseline; the fix is not to make the query
order-independent (the app's own "newest first" behavior is exactly what
should be under test) but to run against a stack nothing else will ever touch.
On a single-purpose ``--fresh`` deployment, "newest" is as deterministic as a
hard-coded UUID, because nothing else can upload to it between two runs.
"""

from __future__ import annotations

import io
import json
import os
import re
import socket
import uuid as uuid_pkg
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import requests

# Flat import, NOT `from tests.e2e._visual_diff import ...`.
#
# This module only ever runs under `tests/e2e/pytest.ini`, which makes
# `tests/e2e` the rootdir; `tests/` is not a package and never reaches sys.path
# there, so the dotted form raises `ModuleNotFoundError: No module named 'tests'`
# and the ENTIRE visual suite fails to collect. It shipped that way briefly and
# was invisible because the eight baselines were already failing for unrelated
# reasons, so nobody ran the module. `tests/unit/tooling/test_visual_diff_fraction.py`
# keeps the dotted form, which is correct under the repo-root rootdir it runs in.
from _visual_capture import login
from _visual_capture import make_context as _make_context
from _visual_capture import pin_server_build
from _visual_capture import stabilize as _stabilize
from _visual_diff import DIFF_TOLERANCE
from _visual_diff import diff_fraction as _diff_fraction
from first_run_gate import complete_first_run_wizard
from PIL import Image
from playwright.sync_api import Page
from playwright.sync_api import expect
from privacy_ui import PRIVACY_SURFACES
from privacy_ui import open_privacy_surface
from speaker_clusters_seed import wait_for_clustered_speakers
from styling_screens import load_fixture
from timeouts import APP_SHELL_READY_MS

from tests.fixtures.stack_preflight import is_isolated_stack

pytestmark = pytest.mark.visual  # run-e2e.sh runs visual tests serially (quiet stack)

# This module used to define its own ``FRONTEND_URL``/``BACKEND_URL`` constants here.
# A module constant is evaluated at import time, so it could not see ``--base-url`` /
# ``--backend-url`` and this file always drove whatever was on the default ports — even
# when the run was aimed at an isolated stack (issue #431). Everything below takes
# conftest's ``base_url`` / ``backend_url`` fixtures instead.
TEST_ADMIN_EMAIL = os.environ.get("E2E_ADMIN_EMAIL", "admin@example.com")
TEST_ADMIN_PASSWORD = os.environ.get("E2E_ADMIN_PASSWORD", "password")

SCREENSHOT_DIR = Path(__file__).parent / "__screenshots__"

# Set to "1" to (re)write baselines instead of comparing.
UPDATE_SCREENSHOTS = os.environ.get("UPDATE_SCREENSHOTS") == "1"


def _png_to_array(data: bytes) -> np.ndarray:
    """Decode PNG bytes into an RGB uint8 numpy array."""
    with Image.open(io.BytesIO(data)) as img:
        return np.asarray(img.convert("RGB"), dtype=np.uint8)


def _compare_or_write(name: str, png_bytes: bytes) -> None:
    """Compare a screenshot against its baseline, or write it in update mode.

    Args:
        name: Baseline file stem (theme + surface), e.g. ``gallery-dark``.
        png_bytes: Full-page PNG screenshot bytes.
    """
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    baseline_path = SCREENSHOT_DIR / f"{name}.png"

    if UPDATE_SCREENSHOTS:
        baseline_path.write_bytes(png_bytes)
        return

    if not baseline_path.exists():
        # A missing baseline is a FAILURE, never an auto-write.
        #
        # This used to write the file and `pytest.skip`, which made the suite
        # self-approving in two runs with no human ever looking at the image:
        # run once to write, run again to "pass" against what the possibly
        # broken build just produced. `scripts/test/e2e/run-e2e.sh` treats skips as
        # success, so the first run was green too.
        pytest.fail(
            f"No baseline for '{name}' at {baseline_path}. A screenshot is only "
            f"a baseline once a human has looked at it. Generate it with:\n"
            f"    ./scripts/test/e2e/update-visual-baselines.sh "
            f"--reason '<why>' --surface {name.rsplit('-', 1)[0]}\n"
            f"which captures against an isolated seeded stack and shows you the "
            f"image before it is accepted."
        )

    current = _png_to_array(png_bytes)
    baseline = _png_to_array(baseline_path.read_bytes())

    # Shapes may differ; _diff_fraction charges the non-overlapping area as
    # differing rather than cropping it away unseen.
    fraction = _diff_fraction(current, baseline)
    if fraction > DIFF_TOLERANCE:
        # Persist the failing capture next to the baseline for inspection.
        actual_path = SCREENSHOT_DIR / f"{name}.actual.png"
        actual_path.write_bytes(png_bytes)
        pytest.fail(
            f"Visual regression on '{name}': {fraction:.2%} of pixels changed "
            f"(tolerance {DIFF_TOLERANCE:.2%}). Wrote {actual_path.name} for "
            f"inspection. If the UI legitimately changed, refresh with:\n"
            f"    ./scripts/test/e2e/update-visual-baselines.sh "
            f"--reason '<why>' --surface {name.rsplit('-', 1)[0]}\n"
            f"NOT with a bare UPDATE_SCREENSHOTS=1 against this stack — if this "
            f"is the shared dev stack, that records its library content as the "
            f"reference image and the next upload invalidates it again."
        )


# ---------------------------------------------------------------------------
# Discover a transcribed file for the file-detail surface.
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def api_token(backend_url: str) -> str:
    """Authenticate once per module via the backend API.

    Also dismisses the FirstRunWizard (``FirstRunWizard.svelte`` +
    ``POST /admin/first-run-wizard/complete``) for the super_admin account. It
    mounts unconditionally in the root layout and, on an account that has never
    completed it — true of a brand-new ``--fresh`` capture-stack admin —
    opens a `BaseModal` on first authenticated page load whose backdrop
    intercepts every click, including the settings surface's `.user-button`.
    There is no localStorage/query-param gate to suppress it with; its
    visibility is entirely server-derived from `SystemSettings`, so the only
    way to keep it from appearing is to call the same completion endpoint the
    UI's own skip button calls. Idempotent — safe to call even if already
    completed.
    """
    resp = requests.post(
        f"{backend_url}/api/auth/token",
        data={"username": TEST_ADMIN_EMAIL, "password": TEST_ADMIN_PASSWORD},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30,
    )
    if resp.status_code != 200:
        pytest.skip(f"Cannot authenticate against dev stack (HTTP {resp.status_code})")
    token = str(resp.json()["access_token"])
    complete_first_run_wizard(backend_url, token)
    return token


@pytest.fixture(scope="module")
def transcribed_file_uuid(owned_transcribed_file: dict[str, Any]) -> str:
    """The file the ``file_detail`` capture is taken of — owned, not discovered.

    This used to list ``/api/files``, take the NEWEST completed entry with segments,
    and ``pytest.skip`` when there was none. Two problems:

    * It was a **parameter of the parametrized test**, so it was constructed for all
      eight surface x theme combinations. On a library with no transcript it therefore
      skipped ``settings`` and ``chat_trace`` as well — two surfaces that have nothing
      to do with a transcript and are the only ones that run on a shared stack at all.
      The test body now resolves it lazily, inside the ``file_detail`` branch.
    * "Newest completed file" is by construction not reproducible. The module docstring
      answers that with "run against a ``--fresh --seed-benchmark`` stack, where nothing
      else can upload" — true only because the capture wrapper now asserts the library is
      exactly the seed corpus before it photographs (#1238), and even then it makes the
      baseline a property of the seeding script rather than of the UI. ``owned_transcribed_file`` is the committed 10 s
      clip through the real pipeline: the same audio, the same transcript, on any stack.

    Refresh the ``file_detail-{light,dark}`` baselines with
    ``./scripts/test/e2e/update-visual-baselines.sh --surface file_detail``, which stands up
    the isolated stack this module requires, shows the diff, and records the commit the
    image came from. ``_skip_unless_isolated_stack`` deselects ``file_detail`` on the
    shared dev stack that ``scripts/test/e2e/run-e2e.sh`` drives.
    """
    return str(owned_transcribed_file["uuid"])


#: HOST-side probe port — see the same constant in `test_chat_trace_panel.py`.
#: `--port-offset N` moves it, and a hardcoded 5199 silently SKIPS this surface
#: on an offset stack while appearing to pass.
MOCK_LLM_PORT = int(
    os.environ.get("OT_RESOLVED_MOCK_LLM_PORT") or os.environ.get("MOCK_LLM_PORT", "5199")
)
#: CONTAINER-side port, which the offset never moves.
MOCK_LLM_URL_FOR_BACKEND = "http://mock-llm:5199/v1"
ROOMY_CONTEXT_WINDOW = 32_000
TRACE_PANEL = '[data-testid="chat-trace-panel"]'
TRACE_NODE = '[data-testid="trace-node"]'
#: Asked identically by the warm-up turn and the captured turn — the retrieval
#: cache is keyed on user + org + query + scope + settings revision, so they
#: must match exactly or the capture is a miss.
TRACE_QUESTION = "Which risks did the speakers highlight?"


def _mock_llm_running() -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", MOCK_LLM_PORT)) == 0


def _warm_retrieval_cache(backend_url: str, auth: dict[str, str], provider_uuid: str) -> None:
    """Ask ``TRACE_QUESTION`` once in a THROWAWAY conversation, then delete it.

    A throwaway one rather than the conversation about to be captured: a second
    turn in the same thread has history, so the query rewriter runs and rewrites
    the question — which changes the cache key and misses the very cache this
    call exists to populate, while also flipping the ``Rewritten`` row.

    Best-effort. A stack without Redis simply captures a cache miss, and the
    baseline written from it is still internally consistent; failing the whole
    visual suite over a warm-up would be worse than the noise it prevents.
    """
    conversation = requests.post(
        f"{backend_url}/api/chat/conversations",
        headers=auth,
        json={
            "llm_config_uuid": provider_uuid,
            "scope": {"file_uuids": [], "collection_uuids": [], "tag_names": [], "speakers": []},
            "settings": {"use_context": True},
        },
        timeout=30,
    )
    if not conversation.ok:
        return
    warmup_uuid = str(conversation.json()["uuid"])
    try:
        with requests.post(
            f"{backend_url}/api/chat/conversations/{warmup_uuid}/messages",
            headers={**auth, "Accept": "text/event-stream"},
            json={"content": TRACE_QUESTION},
            stream=True,
            timeout=180,
        ) as response:
            # Drain to completion: the cache is written when retrieval finishes,
            # and abandoning the stream early would race it.
            for _ in response.iter_lines(decode_unicode=True):
                pass
    except requests.RequestException:
        return
    finally:
        try:
            requests.delete(
                f"{backend_url}/api/chat/conversations/{warmup_uuid}", headers=auth, timeout=30
            )
        except requests.RequestException:
            pass


@pytest.fixture
def trace_conversation_uuid(
    api_token: str, backend_url: str, request: pytest.FixtureRequest
) -> Iterator[str]:
    """A FRESH conversation pinned to the mock LLM, for the ``chat_trace`` surface.

    ⚠️ Function-scoped, and that is what makes the baselines reproducible. A
    module-scoped conversation was shared by both themes, so the light capture
    was turn 1 (no history, ``Rewritten`` reports SKIPPED) and the dark capture
    was turn 2 (history exists, the rewriter runs and reports DONE, and the
    rewritten query's length moves the excerpt budget). Both images were
    correct; neither could survive the themes running in a different order or
    in isolation. One conversation per capture makes every capture turn 1.

    ⚠️ It also WARMS THE RETRIEVAL CACHE before yielding, which is not an
    optimisation. Whether the captured turn is a cache hit or a miss changes
    four rows — ``Cache`` reads CACHED or EMPTY, and search/rerank/sample read
    SKIPPED or DONE — so leaving it to chance means the baseline depends on
    whether anything asked the same question inside ``cache_ttl_seconds``. The
    first run of a fresh stack would record a miss and every later run would
    fail against it. Warming it makes the hit deliberate and time-independent,
    and a hit is the more interesting image anyway: it is the state that shows
    skipped work being reported rather than omitted.

    Torn down in a ``finally`` — the assertion most likely to fail is the one
    AFTER these were created.
    """
    if not _mock_llm_running():
        pytest.skip("chat_trace needs the mock LLM: ./opentr.sh start dev --with-mock-llm")
    # The retrieval cache stores only a non-empty result, so the warm-up needs indexed
    # transcript chunks to hit; a stack whose library is empty records a miss every time.
    request.getfixturevalue("owned_transcribed_file")

    auth = {"Authorization": f"Bearer {api_token}"}
    provider = requests.post(
        f"{backend_url}/api/llm-settings",
        headers=auth,
        json={
            "name": f"gh514-visual-{uuid_pkg.uuid4().hex[:8]}",
            "provider": "custom",
            "model_name": "mock-gpt",
            "base_url": MOCK_LLM_URL_FOR_BACKEND,
            "api_key": "not-needed",
            "max_tokens": ROOMY_CONTEXT_WINDOW,
        },
        timeout=30,
    )
    assert provider.ok, f"Could not create provider: {provider.status_code} {provider.text}"
    provider_uuid = str(provider.json()["uuid"])

    # The backend only auto-activates a config when it is the user's FIRST one
    # ever; the shared e2e account accumulates configs across runs, so this is
    # essentially never true here. ChatComposer's disabled state is driven by
    # that global "active" pointer (GET /api/llm/status), not by the
    # conversation's own pinned llm_config_uuid — without this the composer
    # stays disabled with "Chat needs a language model" and the traced turn
    # below never sends. This mutates the SHARED e2e account's active-config
    # pointer, which the dev-data-hygiene rule covers just as much as a
    # created row does — captured before activating, restored in the finally.
    status = requests.get(f"{backend_url}/api/llm-settings", headers=auth, timeout=30)
    assert status.ok, f"Could not read prior LLM status: {status.status_code} {status.text}"
    prior_active_uuid = status.json().get("active_configuration_id")

    activate = requests.post(
        f"{backend_url}/api/llm-settings/set-active",
        headers=auth,
        json={"configuration_id": provider_uuid},
        timeout=30,
    )
    assert activate.ok, f"Could not activate provider: {activate.status_code} {activate.text}"

    conversation_uuid = ""
    try:
        conversation = requests.post(
            f"{backend_url}/api/chat/conversations",
            headers=auth,
            json={
                "llm_config_uuid": provider_uuid,
                "scope": {
                    "file_uuids": [],
                    "collection_uuids": [],
                    "tag_names": [],
                    "speakers": [],
                },
                "settings": {"use_context": True},
            },
            timeout=30,
        )
        assert conversation.ok, f"Could not create conversation: {conversation.status_code}"
        conversation_uuid = str(conversation.json()["uuid"])
        _warm_retrieval_cache(backend_url, auth, provider_uuid)
        yield conversation_uuid
    finally:
        for url in (
            f"{backend_url}/api/chat/conversations/{conversation_uuid}"
            if conversation_uuid
            else "",
            f"{backend_url}/api/llm-settings/config/{provider_uuid}",
        ):
            if not url:
                continue
            try:
                requests.delete(url, headers=auth, timeout=30)
            except requests.RequestException:
                pass
        if prior_active_uuid:
            try:
                requests.post(
                    f"{backend_url}/api/llm-settings/set-active",
                    headers=auth,
                    json={"configuration_id": prior_active_uuid},
                    timeout=30,
                )
            except requests.RequestException:
                pass


def _login(page: Page, base_url: str) -> None:
    """Log in as the suite's admin (see ``_visual_capture.login``)."""
    login(page, base_url, TEST_ADMIN_EMAIL, TEST_ADMIN_PASSWORD)


# Surfaces parametrized over both themes. Each entry: (surface, theme).
SURFACES = [
    "gallery",
    "file_detail",
    "speakers",
    "settings",
    "chat_trace",
    "privacy_settings",
    "purge_dialog",
    "about",
    "search",
    "chat_answer",
]
THEMES = ["light", "dark"]


#: Regions whose pixels change without the UI changing, per surface (issue #451).
#:
#: These are masked out of the capture rather than tolerated by the diff budget.
#: Two back-to-back runs on identical code and data differ by 0.08–0.09% purely
#: because of these elements — live CPU/disk/GPU-VRAM gauges and a relative
#: "Last run: 21m ago" chip. That is inside the 0.5% tolerance today, so the suite
#: passes, but the headroom is only ~5.5x and it shrinks as digit widths change
#: over longer intervals. A tolerance absorbing known noise is a tolerance that
#: cannot also catch a small real regression.
#:
#: The counters are masked for a second and more important reason: they render
#: live dev-database totals (users, files, segments, clusters, profiles). A
#: baseline containing them is invalidated by the next upload, which is exactly
#: why the current 8 baselines cannot be honestly refreshed.
#:
#: ⚠️ Only selectors VERIFIED to match on the live app are listed. A first draft
#: also carried `settings`: `.stat-value`, `.stat-detail`, `.progress-fill`,
#: `.model-value` — all four matched **zero** elements, because the query was
#: made right after `.settings-modal` became visible, before its default
#: `system-statistics` section finished its own async `GET /system/stats` call
#: (`SystemStatisticsPanel.svelte`; `statsLoading` gates the whole grid, and the
#: GPU card can retry once more with its own 5s delay). The settings branch of
#: `test_visual_regression` now waits for `.stats-grid` itself before capturing,
#: which is what makes the entry below actually match something.
#:
#: `settings` masks the ENTIRE `.stats-grid`, not the individual `.stat-value` /
#: `.stat-detail` / `.progress-fill` classes inside it. Those classes are reused
#: across every card in the grid (users, files, tasks, throughput, queue depth,
#: model names, CPU/mem/disk/GPU) with no per-metric class, and one card
#: (Search Index) only renders once its own async status has loaded — so
#: `:nth-child` targeting is order-fragile in a way a single outer selector is
#: not. Every number in that grid is either live host telemetry (CPU/disk/GPU%)
#: or a DB total that is only stable because nothing else can write to this
#: isolated stack between two runs; masking the whole region is the box that
#: still lets the surrounding chrome (sidebar nav, modal frame, section header)
#: be compared for real.
#: Do not add a selector here without checking `page.locator(sel).count()`.
_VOLATILE_SELECTORS: dict[str, tuple[str, ...]] = {
    # `.count-chip` (GalleryCountChip.svelte) renders the true library total /
    # loaded-count, which reflows the grid on every upload elsewhere in the
    # stack; `.notifications-btn` (Navbar.svelte) is the navbar bell on every
    # authenticated page. Neither is a layout fix (see module docstring
    # issue #451 note) — row/page-height drift from card count is NOT maskable
    # and is instead handled by the isolated-stack skip guard below.
    #
    # ⚠️ Mask the BUTTON, not the `.notification-badge` pill inside it. The pill
    # is `{#if $unreadCount > 0}`, so it exists in one notification state and not
    # the other — and a mask that only sometimes applies produces two different
    # baselines for identical UI (absent: real navbar pixels; present: a magenta
    # box). A single unread notification on the capture stack would silently
    # invalidate every surface. `.notifications-btn` is unconditional and
    # encloses the pill, so the masked region is identical either way. The cost
    # is that a regression in the 20x20 bell glyph is no longer compared — cheap
    # next to a baseline whose validity depends on nobody having notifications.
    # `.meta-line` (VirtualGrid.svelte) is the per-card "Sep 06, 2026 · 23 MB ·
    # 4 spk" strip. Masked because it is what BOUND these baselines to a single
    # deployment: the upload date is the day the stack was seeded, so a baseline
    # containing it can never match a re-seeded stack, and `fresh-destroy` on
    # the capture deployment silently retired the whole suite. That is the
    # mechanism by which these baselines rotted for 28 frontend commits. Losing
    # the pixel comparison of a date/size/speaker-count string costs nothing a
    # visual baseline is for — layout, chrome, spacing and theme are still
    # compared in full — and buys baselines that survive a re-seed on any host.
    "gallery": (".count-chip", ".notifications-btn", ".meta-line"),
    # "Last run: N minutes ago" (1 element) + per-cluster membership counts (20)
    # + the three tab counters ("13/1/11" etc, `.speakers-page .badge`) + the
    # shared navbar notification pill. Row-count drift itself is not maskable —
    # see the isolated-stack skip guard below.
    "speakers": (
        ".last-clustered-chip",
        ".member-count",
        ".speakers-page .badge",
        ".notifications-btn",
    ),
    # Users/files/tasks/throughput/queue/model/CPU/mem/disk/GPU cards — live
    # telemetry and DB totals, all inside one wrapper (see comment above). The
    # settings modal is captured with `full_page=False` over the gallery page
    # underneath it, which leaks `.count-chip` and the navbar's
    # `.notifications-btn` into the corner of the capture — `_volatile_regions`
    # is keyed per-surface, so those two must be listed again here even though
    # `gallery` already lists them.
    # Only the grid: the capture is the MODAL, and Playwright paints a mask at its page position
    # even when the element sits behind the overlay. The gallery's `.count-chip` under the modal
    # drew a magenta box into the image whose size followed the library total and whose place
    # followed every banner above the gallery (the voiceprint-upgrade banner moved it 33 px).
    "settings": (".settings-modal .stats-grid",),
    # Every trace node renders the real wall-clock cost of its stage (GH #514).
    # Those milliseconds differ on EVERY run by construction — that is the whole
    # point of measuring them — so a baseline containing them would be
    # un-reproducible from the very first commit. Masking them leaves the part
    # worth comparing: row order, marker shapes, labels, counts, and the
    # skipped-row de-emphasis. `.trace-chip` carries the retrieval/rerank/sample
    # counts (e.g. "12 found"), which move with corpus size between runs;
    # labels, outcome badges, and reasons stay unmasked as real semantic content.
    "chat_trace": (".trace-ms", ".trace-chip"),
    # Shared navbar notification pill, and the file title: the captured file is the
    # test-owned clip, whose name carries a per-run random suffix (`e2e-owned-<hex>`,
    # required so a killed run's upload can be swept), so it differs on every capture.
    # The two different-file problem (see issue #451 note in the module docstring) is
    # not maskable and is handled by the skip guard below.
    "file_detail": (".notifications-btn", ".title-display-container h1"),
    # The three privacy surfaces are element captures of the control itself, so nothing in
    # them depends on library content. The About header carries the build identity of the
    # stack that served it (version, commit, server version), which differs per build.
    "privacy_settings": (),
    "purge_dialog": (),
    "about": (".about-modal-wrapper .header-version",),
    # "N results in <time> ms" changes its text width on every run (#1282 C), and the navbar bell
    # is on every authenticated page.
    # The snippet's marks: for a stopword query the server marks either the keyword or a semantic
    # sentence of the same text, depending on a near-tie in the ranking, so two runs on one corpus differ.
    "search": (".result-summary", ".notifications-btn", ".occurrence .snippet"),
    # An element capture of one fixed, route-fulfilled answer: nothing volatile is in frame.
    "chat_answer": (),
}


#: Selectors that are CONDITIONALLY rendered, so matching nothing is normal.
#:
#: The "a masked surface must actually mask something" assertions below exist to
#: catch a CLASS RENAME silently disabling masking. They implement that as "does
#: this selector match right now", which conflates two different things: a stale
#: selector (a real defect) and an element the app correctly chose not to render
#: (normal). `.notification-badge` was the case that exposed this: it is
#: `{#if $unreadCount > 0}` in Navbar.svelte, so on a freshly seeded stack it
#: renders zero elements — and `file_detail`, whose entire mask list was that one
#: selector, FAILED both themes on a clean isolated stack while passing on the
#: shared dev stack that happened to have unread notifications. The guard was
#: reporting the cleanliness of the stack, not the health of the selector.
#:
#: **This set is deliberately EMPTY.** Exempting the badge would have made the
#: suite pass while leaving the real hazard in place: a mask that applies in one
#: notification state and not the other yields two different baselines for
#: identical UI. The fix was to mask its unconditional parent `.notifications-btn`
#: instead, so no exemption is needed. Prefer that shape — find a stable ancestor
#: — before adding an entry here.
#:
#: Membership suppresses only the RUNTIME match requirement, never the static
#: existence check in `tests/unit/tooling/test_visual_regression_selectors.py`, which
#: does not depend on what the app happened to render during one capture.
_CONDITIONAL_SELECTORS: frozenset[str] = frozenset()


def _assert_masks(page: Page, surface: str) -> list[Any]:
    """Return mask locators for *surface*, failing if a required one matched nothing.

    A selector listed in `_CONDITIONAL_SELECTORS` is allowed to match nothing;
    every other declared selector must match, because Playwright treats an
    unmatched locator as a silent no-op and the volatile region would drift back
    into the baseline with nothing in the run saying so.
    """
    regions: list[Any] = []
    missing: list[str] = []
    for selector in _VOLATILE_SELECTORS.get(surface, ()):
        locator = page.locator(selector)
        if locator.count():
            regions.append(locator)
        elif selector not in _CONDITIONAL_SELECTORS:
            missing.append(selector)
    if missing:
        pytest.fail(
            f"_VOLATILE_SELECTORS[{surface!r}] declares {missing}, which matched nothing "
            f"on the rendered page. Playwright masks nothing for an unmatched locator, so "
            f"this capture would bake a volatile region into its baseline. Either the class "
            f"was renamed (fix the selector) or the element is conditionally rendered (add "
            f"it to _CONDITIONAL_SELECTORS with a reason)."
        )
    return regions


#: Width every masked `chat_trace` chip is forced to before capture, in CSS px.
#:
#: Arbitrary by design — the region is painted over by the mask, so the number
#: is never compared. What matters is that it is a CONSTANT.
_TRACE_CHIP_PINNED_WIDTH_PX = 64


def _pin_masked_geometry(page: Page, surface: str) -> None:
    """Freeze the *size* of `chat_trace`'s masked chips, not just their pixels.

    ⚠️ **Masking hides a value; it does not stop that value changing the
    LAYOUT.** This is the `settings` failure of 2026-09-06 in its second form,
    and it took the same shape: a baseline that was really measuring how much
    content the deployment holds. `settings` was fixed by capturing the element
    instead of the viewport — `chat_trace` was already doing that, which is why
    it was left out of `_NEEDS_ISOLATED_STACK` with the claim that "masking
    makes them fully reproducible on the shared stack too". Measured
    2026-09-07, that claim is false.

    Mechanism: `ChatTraceNode.svelte` lays its row out in a `flex-wrap: wrap`
    box, and `.trace-chip` / `.trace-ms` render real numbers — retrieval counts
    ("12 found"), the kept/dropped pair, the character budget, the per-stage
    milliseconds. Those numbers have different DIGIT COUNTS on different
    corpora, so the chips have different widths, so the row wraps at a
    different point. On the `Budgeted` row it wrapped to two lines against the
    seeded stack the baseline was captured on and to one line against the
    shared dev stack, which shifts every row below it.

    The measurement that settles it, both against the committed baseline:

    ==========================================  =========
    comparison                                  differs
    ==========================================  =========
    shared-stack run 1 vs shared-stack run 2      0.0253%
    shared-stack run vs committed baseline        3.06%
    ==========================================  =========

    A surface that reproduces itself to 0.03% is not flaky. The 3.06% is
    entirely the corpus: three one-pixel-wide columns at the right edge of
    three masks (a digit's width) plus rows 423-492, the reflowed `Budgeted`
    and `Answered` rows. Nothing above row 203 differs at all.

    Pinning the chips to a constant width removes the last input the library
    has into this image, and that was measured rather than assumed: with the
    pin applied, two captures whose chip text was forced to ``"9"`` and to
    ``"1234567 kept · 987654321 dropped"`` are **identical to 0.0000%**. Without
    it, a single digit's width moves a row.

    The cost is that a chip's own width is no longer compared — which costs
    nothing that was being compared anyway, since the mask already paints over
    it — while row order, marker shapes, labels, outcome badges, reasons, and
    the skipped-row de-emphasis all still are.

    ⚠️ **The committed baselines predate this and must be refreshed once**, by a
    human looking at the images, on the isolated seeded stack the module
    docstring specifies. Do not refresh them from the shared dev stack: the
    other four surfaces' baselines came from the isolated one, and mixing
    provenance is how this suite's baselines rotted the last time.
    """
    if surface != "chat_trace":
        return
    selectors = ",".join(
        f"{TRACE_PANEL} {selector}" for selector in _VOLATILE_SELECTORS["chat_trace"]
    )
    page.add_style_tag(
        content=(
            f"{selectors}{{box-sizing:border-box!important;"
            f"width:{_TRACE_CHIP_PINNED_WIDTH_PX}px!important;"
            f"min-width:{_TRACE_CHIP_PINNED_WIDTH_PX}px!important;"
            f"max-width:{_TRACE_CHIP_PINNED_WIDTH_PX}px!important;"
            "overflow:hidden!important;white-space:nowrap!important}"
        )
    )
    # The style tag reflows the panel; the comparison is a pixel diff, so there is
    # no locator to auto-wait on (same reasoning as `_stabilize`'s settle).
    page.wait_for_timeout(300)


#: Surfaces where masking cannot fully remove non-determinism — row/page-height
#: drift from a changing card/cluster count, or (`file_detail`) two runs simply
#: picking a different newest file. These need an isolated, seeded stack to be
#: meaningfully green.
#:
#: ⚠️ `settings` and `chat_trace` stay OUT of this set, but the reason is not the
#: one this comment used to give ("masking makes them fully reproducible"). Each
#: needed a second, specific repair before that was true, because masking alone
#: is not enough for either: `settings` is captured as an ELEMENT so the gallery
#: behind the modal is not in frame, and `chat_trace` additionally has its masked
#: chips pinned to a constant width by `_pin_masked_geometry`, because their
#: digit count was reflowing the panel. Do not move a surface out of this set on
#: the strength of adding a mask — measure two runs against two different
#: corpora first.
_NEEDS_ISOLATED_STACK = frozenset({"gallery", "speakers", "file_detail", "search"})


def _skip_unless_isolated_stack(surface: str, base_url: str, backend_url: str) -> None:
    """Skip *surface* when running against the shared dev stack, not a `--fresh` one.

    A missing isolated stack is not a UI regression, and this must never be a
    false PASS either — masking cannot remove the row/page-height drift these
    three surfaces have (see `_NEEDS_ISOLATED_STACK`), so comparing them against
    a stale baseline on a shared, mutable stack is guaranteed to either fail on
    ambient noise or (worse) silently pass because nobody has ever refreshed the
    baseline for this exact random content.
    """
    if surface not in _NEEDS_ISOLATED_STACK:
        return
    if not (is_isolated_stack(base_url) and is_isolated_stack(backend_url)):
        pytest.skip(
            f"'{surface}' visual capture needs an isolated, seeded stack — the shared dev "
            f"stack's file/cluster counts change between runs and cannot be fully masked "
            f"(row/page-height drift). To capture or refresh it, run:\n"
            f"    ./scripts/test/e2e/update-visual-baselines.sh "
            f"--reason '<why>' --surface {surface}\n"
            f"which brings that stack up (--fresh visual --port-offset 100 "
            f"--with-mock-llm), imports the neutral seed corpus (DEMO_SEED_BUNDLE), "
            f"refuses to capture unless the library is exactly that "
            f"corpus, and tears it down again. To COMPARE against it without "
            f"updating, add --keep and re-run this module with --base-url/--backend-url "
            f"pointed at the offset ports it prints."
        )


_SEED_CORPUS = (
    Path(__file__).resolve().parents[3] / "scripts" / "test" / "e2e" / "visual-seed-corpus.json"
)


def _skip_unless_library_is_seeded(surface: str, backend_url: str, token: str) -> None:
    """Skip a library-photographing surface when the stack does not hold the seed corpus.

    ``--fresh`` is isolated, not seeded: a stack that has just run the other e2e phases holds
    only their leftovers (or the one ``e2e-owned-`` file), while these baselines photograph the
    neutral seed corpus. Comparing them is a 11-16% diff that reads as a UI regression and
    measures the library. A library that is not seed corpus + the test's own owned file is NOT
    MEASURED (the skip ceiling turns it into that), never a red.
    """
    if surface not in _NEEDS_ISOLATED_STACK:
        return
    expected = len(json.loads(_SEED_CORPUS.read_text())["items"])
    response = requests.get(
        f"{backend_url}/api/files",
        headers={"Authorization": f"Bearer {token}"},
        params={"limit": 100},
        timeout=30,
    )
    response.raise_for_status()
    held = [
        f
        for f in response.json()["items"]
        if not str(f.get("filename", "")).startswith("e2e-owned-")
    ]
    if len(held) != expected:
        pytest.skip(
            f"'{surface}' photographs the seed corpus ({expected} files) and this stack's "
            f"library holds {len(held)} other file(s). Capture or compare on a stack seeded by "
            f"./scripts/test/e2e/update-visual-baselines.sh (--keep), not on the shared e2e stack."
        )


def _run_traced_turn(page: Page, base_url: str, conversation_uuid: str) -> None:
    """Ask one question and leave the finished trace panel on screen.

    ⚠️ **Capture must happen in the same page session as the turn.** Traces are
    live-only by design, so a reload — the obvious way to reach a known state —
    replaces the tree with the "not stored" notice and the baseline would record
    an empty panel that looks perfectly plausible.

    The context is built with ``reduced_motion="reduce"``, which is what makes
    this deterministic rather than merely slow: it bypasses the reveal pacer
    entirely, so every node is on screen the moment its frame lands instead of
    cascading on a 55 ms ticker that the capture could race.
    """
    page.goto(f"{base_url}/chat/{conversation_uuid}")
    composer = page.locator('[data-testid="chat-composer-input"]')
    expect(composer).to_be_visible(timeout=30000)
    composer.fill(TRACE_QUESTION)
    page.locator('[data-testid="chat-send"]').click()
    # Completion is read from the assistant bubble, NOT from Send returning:
    # Send is visible before the click flips it to Stop, so that assertion would
    # pass against the pre-click state and capture a half-drawn tree.
    expect(
        page.locator('[data-testid="chat-message-assistant"][data-status="complete"]').last
    ).to_be_visible(timeout=90000)

    if page.locator(TRACE_PANEL).count() == 0:
        page.locator('[data-testid="chat-trace-toggle"]').click()
    expect(page.locator(TRACE_PANEL)).to_be_visible(timeout=15000)
    expect(page.locator(TRACE_NODE).first).to_be_visible(timeout=15000)
    _stabilize(page)


def _volatile_regions(page: Page, surface: str) -> list[Any]:
    """Locators to paint over before comparing, for *surface*.

    Only selectors that actually match are returned. Playwright masks every
    element a locator resolves to, and a selector matching nothing is silently a
    no-op — so a renamed class would quietly stop masking and reintroduce the
    noise it was added to remove. That is not hypothetical: the first draft of
    `_VOLATILE_SELECTORS` listed four settings selectors that matched **zero**
    elements, and nothing about the run said so.

    The masked surfaces therefore assert their own coverage below rather than
    trusting the table.
    """
    return [
        page.locator(selector)
        for selector in _VOLATILE_SELECTORS.get(surface, ())
        if page.locator(selector).count()
    ]


def _open_fixed_chat_answer(page: Page, base_url: str) -> None:
    """Render the canned assistant answer (bold, list, quote, KaTeX, fenced code) with no LLM.

    The two chat GETs are answered from the same fixtures the styling A/B tool's `chat-answer`
    screen uses (#1282 D), so the surface needs no provider and no library content.
    """
    conversation = load_fixture("chat_conversation_detail.json")
    messages = load_fixture("chat_messages_rendered_answer.json")
    page.route(
        re.compile(r"/api/chat/conversations/[0-9a-f-]+/messages"),
        lambda route: (
            route.fulfill(json=messages) if route.request.method == "GET" else route.continue_()
        ),
    )
    page.route(
        re.compile(r"/api/chat/conversations/[0-9a-f-]+$"),
        lambda route: (
            route.fulfill(json=conversation) if route.request.method == "GET" else route.continue_()
        ),
    )
    page.goto(f"{base_url}/chat/00000000-0000-4000-8000-000000001282")
    page.wait_for_selector(".chat-markdown pre .code-header", timeout=30000)
    page.wait_for_selector(".chat-markdown :is(.chat-math, .chat-math-display) math", timeout=30000)
    _stabilize(page)


# The seed-corpus surfaces carry `visual_corpus`, so a run on the shared e2e stack deselects them
# (`-m "visual and not visual_corpus"`) instead of skipping them as NOT MEASURED. They are
# measured by `./scripts/test/e2e/update-visual-baselines.sh --check`, which builds the stack they exist on.
_SURFACE_PARAMS = [
    pytest.param(surface, marks=pytest.mark.visual_corpus)
    if surface in _NEEDS_ISOLATED_STACK
    else surface
    for surface in SURFACES
]


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("surface", _SURFACE_PARAMS)
def test_visual_regression(
    browser: Any,
    theme: str,
    surface: str,
    base_url: str,
    request: pytest.FixtureRequest,
) -> None:
    """Capture and compare a full-page screenshot for each surface and theme."""
    backend_url = request.getfixturevalue("backend_url")
    _skip_unless_isolated_stack(surface, base_url, backend_url)
    if surface in _NEEDS_ISOLATED_STACK:
        _skip_unless_library_is_seeded(surface, backend_url, request.getfixturevalue("api_token"))
    # Dismiss the FirstRunWizard before ANY surface is captured. `api_token` is what
    # calls the completion endpoint (see its docstring), but its only other consumer is
    # `trace_conversation_uuid` — i.e. the `chat_trace` surface. So a subset run that
    # excludes chat_trace (`--surface gallery --surface file_detail --surface speakers
    # --surface settings`, exactly what update-visual-baselines.sh issues for a navbar
    # change) never instantiated it, and on a brand-new `--fresh` admin the wizard's
    # BaseModal stayed open over every page.
    #
    # That failed ASYMMETRICALLY, which is why it was not obvious: `settings` is the
    # only surface that CLICKS, so it alone went red ("<div class="modal-backdrop">
    # intercepts pointer events" on `.user-button`). gallery/file_detail/speakers merely
    # screenshot, so they PASSED while photographing the page through the wizard's
    # backdrop — a green run that would have baked the modal into three committed
    # baselines. Resolved here rather than added to the signature so it stays a
    # deliberate, explained step rather than an unused parameter.
    request.getfixturevalue("api_token")
    context = _make_context(browser, theme)
    page = context.new_page()
    try:
        _login(page, base_url)
        # Confirm the forced theme actually took effect.
        applied = page.evaluate("document.documentElement.getAttribute('data-theme')")
        assert applied == theme, f"Expected data-theme={theme}, got {applied}"

        if surface == "gallery":
            # The capture needs a card to photograph; the admin of an isolated stack owns none.
            request.getfixturevalue("owned_transcribed_file")
            page.goto(base_url)
            page.wait_for_selector(".gallery-action-buttons", timeout=APP_SHELL_READY_MS)
            page.wait_for_selector(".file-card, .file-list-row", timeout=30000)
            _stabilize(page)
            # A masked surface must actually mask something — see the speakers
            # branch below for why this is asserted rather than assumed.
            _assert_masks(page, "gallery")
        elif surface == "file_detail":
            # Resolved HERE, not as a test parameter: as a parameter it was built for
            # every surface, so a stack with no transcript skipped `settings` and
            # `chat_trace` too. See the fixture's docstring.
            page.goto(f"{base_url}/files/{request.getfixturevalue('transcribed_file_uuid')}")
            page.wait_for_selector(".transcript-segment", timeout=30000)
            _stabilize(page)
            # A masked surface must actually mask something — see the speakers
            # branch below for why this is asserted rather than assumed. This
            # surface's only volatile element is the navbar bell, which is
            # unconditional — masking the button rather than the conditional
            # badge inside it is what lets this assertion be meaningful here at
            # all (see `_CONDITIONAL_SELECTORS`).
            _assert_masks(page, "file_detail")
        elif surface == "speakers":
            # Cluster rows (and the chips the masks cover) exist only once speakers have been
            # through a real clustering run, and recluster only builds a cluster from 2 or more
            # speakers with matching voiceprints (a lone speaker stays unclustered). The clip is
            # single-voice, so a second upload of it supplies the second, matching speaker; the
            # factory deletes it on teardown.
            request.getfixturevalue("owned_transcribed_file")
            request.getfixturevalue("owned_media_factory")(request.getfixturevalue("admin_token"))
            wait_for_clustered_speakers(backend_url, request.getfixturevalue("api_token"))
            page.goto(f"{base_url}/speakers")
            page.wait_for_selector(".speakers-page", timeout=30000)
            _stabilize(page)
            # A masked surface must actually mask something. Playwright treats a
            # selector matching nothing as a silent no-op, so without this the
            # relative-time chip and the live cluster counts would drift back
            # into the baseline the moment a class is renamed — and the run would
            # look identical. Asserted here rather than in a separate test
            # because it is only knowable against the rendered page.
            _assert_masks(page, "speakers")
        elif surface == "settings":
            page.goto(base_url)
            page.wait_for_selector(".user-button", timeout=30000)
            page.locator(".user-button").click()
            settings_item = page.locator(".dropdown-menu .dropdown-item", has_text="Settings")
            expect(settings_item.first).to_be_visible(timeout=5000)
            settings_item.first.click()
            expect(page.locator(".settings-modal")).to_be_visible(timeout=10000)
            # The modal opens directly into the "System Statistics" section
            # (Navbar.svelte + settingsModalStore's default), but that section's
            # numbers arrive from its own async GET /system/stats — waiting on
            # `.settings-modal` alone races that call and is why an earlier draft
            # of _VOLATILE_SELECTORS found nothing to mask.
            page.wait_for_selector(".settings-modal .stats-grid", timeout=15000)
            _stabilize(page)
            # See the speakers branch above for why this assertion exists: a
            # masked surface must actually mask something, or a class rename
            # silently lets the live gauges/DB totals back into the baseline.
            _assert_masks(page, "settings")
        elif surface in PRIVACY_SURFACES:
            if surface == "about":
                # Before the dialog opens: it reads the server build once, on mount.
                pin_server_build(page)
            target = open_privacy_surface(page, base_url, surface)
            if surface == "about":
                # The masked build line is as wide as the version strings it holds, and that
                # width moves the box the mask covers. Pin it so a longer commit hash or
                # version cannot change the image (the same reason chat_trace pins its chips).
                page.add_style_tag(
                    content=(
                        ".about-modal-wrapper .header-version{display:block!important;"
                        "width:560px!important;height:22px!important;overflow:hidden!important;"
                        "white-space:nowrap!important}"
                    )
                )
            _stabilize(page)
            _assert_masks(page, surface)
        elif surface == "chat_trace":
            # Resolved lazily, NOT as a test parameter: the fixture skips without
            # the mock LLM, and a declared parameter would take the other four
            # surfaces down with it on a stack that simply has no LLM running.
            _run_traced_turn(page, base_url, request.getfixturevalue("trace_conversation_uuid"))
            # See the speakers branch: a masked surface must actually mask
            # something. Every row's `ms` is genuinely different each run, so an
            # unmatched selector here does not merely add noise — it guarantees
            # the baseline can never pass a second time.
            _assert_masks(page, "chat_trace")
            # The warm-up is only useful if it took effect. A miss here still
            # produces a plausible-looking image, and the image is the only
            # thing a reviewer sees — so the precondition is asserted rather
            # than hoped for.
            cached = page.locator(f'{TRACE_NODE}[data-outcome="cached"]')
            assert cached.count() == 1, (
                "expected exactly one cached node — the fixture's warm-up turn did not "
                f"populate the retrieval cache (saw {cached.count()}), so this baseline "
                "records a cache MISS and will not reproduce once the cache is warm."
            )
            # Ordered AFTER `_assert_masks`: the pin is applied to the same
            # selectors that assertion just proved are still matching, so a
            # renamed class fails there rather than silently pinning nothing.
            _pin_masked_geometry(page, "chat_trace")
        elif surface == "search":
            page.goto(f"{base_url}/search?q=the")
            page.wait_for_selector(".search-page, main", timeout=30000)
            page.wait_for_selector(".result-summary", timeout=30000)
            _stabilize(page)
            _assert_masks(page, "search")
        elif surface == "chat_answer":
            _open_fixed_chat_answer(page, base_url)
        else:  # defensive
            pytest.fail(f"Unknown surface: {surface}")

        if surface in PRIVACY_SURFACES:
            # The control only: an element capture, like `settings` and `chat_trace`, so the
            # gallery behind a modal cannot put library content into the baseline.
            png_bytes = target.screenshot(
                animations="disabled",
                mask=_volatile_regions(page, surface),
                mask_color="#ff00ff",
            )
        elif surface == "chat_answer":
            png_bytes = page.locator('[data-testid="chat-message-assistant"]').last.screenshot(
                animations="disabled"
            )
        elif surface == "chat_trace":
            # Capture the PANEL, not the page. The thread beside it carries the
            # model's answer and a relative timestamp, neither of which this
            # baseline is about; an element capture makes the image exactly the
            # feature under test.
            png_bytes = page.locator(TRACE_PANEL).screenshot(
                animations="disabled",
                mask=_volatile_regions(page, surface),
                mask_color="#ff00ff",
            )
        elif surface == "settings":
            # Capture the MODAL, not the page — the same reasoning as chat_trace above, and
            # for a failure measured on 2026-09-06.
            #
            # This used to capture the viewport, which meant the image included the GALLERY
            # BEHIND the overlay: its tag chips, speaker chips, date-range control and media
            # cards. Every one of those is dev-database content. The baseline was recorded
            # against a near-empty library, and both themes failed at 1.11% / tolerance 0.50%
            # as soon as the stack held two files — with the Settings modal itself
            # pixel-identical in baseline and actual. The suite was measuring how much data is
            # in the database, not the UI, so refreshing the baseline would only have deferred
            # the same failure to the next upload.
            #
            # Cropping to the modal is what makes the surface's name true. Masking cannot fix
            # this one: the background's card COUNT changes the layout of the region, and a
            # mask is a fixed rectangle over an element that may not even be present.
            png_bytes = page.locator(".settings-modal").screenshot(
                animations="disabled",
                mask=_volatile_regions(page, surface),
                mask_color="#ff00ff",
            )
        elif surface == "speakers":
            # The cluster list is clustering-model OUTPUT: two fresh stacks seeded with the
            # same media disagree on how many clusters there are and on each one's match %
            # and gender, so the full page differed by 17% (height 800 vs 954) with no UI
            # change, and masking cannot fix a row COUNT. Capture the page chrome above the
            # list (navbar, disclaimer banner, tabs, search + Re-cluster toolbar), which is
            # what the UI work in v0.6.0 changed and is identical on every stack.
            png_bytes = page.screenshot(
                full_page=True,
                clip={"x": 0, "y": 0, "width": 1280, "height": 340},
                animations="disabled",
                mask=_volatile_regions(page, surface),
                mask_color="#ff00ff",
            )
        else:
            png_bytes = page.screenshot(
                full_page=True,
                animations="disabled",
                mask=_volatile_regions(page, surface),
                mask_color="#ff00ff",
            )
        _compare_or_write(f"{surface}-{theme}", png_bytes)
    finally:
        page.close()
        context.close()
