"""A speaker profile an e2e test owns, and the delete that removes it (registered in ``conftest.py``).

Suites used to act on whatever profile the dev library held, which made their assertions
statements about the stack's data. Each profile created here is deleted through the app's own
route however the test ends.
"""

from __future__ import annotations

import uuid
import warnings
from collections.abc import Iterator

import pytest
import requests

#: Page ceiling for the teardown walk of the profile list (100 profiles a page).
_PROFILE_PAGES_MAX = 50


def delete_speaker_profile(
    api_session: requests.Session, backend_url: str, profile_uuid: str
) -> None:
    """Delete one speaker profile through the app's own delete path.

    ``DELETE /speaker-profiles/profiles/{uuid}`` also removes the ``profile_<uuid>``
    OpenSearch document, the voiceprints of the speakers linked to it and detaches them,
    which a direct row delete would not. It answers 202 with the purge that proves it
    (issue #1132). A 404 means it is already gone (another teardown got there first). Never
    raises — it runs in teardown and must not mask the test's own failure — but a
    failure is surfaced as a warning naming the profile rather than swallowed.
    """
    try:
        resp = api_session.delete(
            f"{backend_url}/api/speaker-profiles/profiles/{profile_uuid}", timeout=15
        )
        if resp.status_code in (202, 404):
            return
        outcome = f"DELETE -> {resp.status_code} {resp.text[:200]}"
    except requests.RequestException as exc:
        outcome = f"DELETE raised {exc!r}"
    warnings.warn(
        f"speaker profile {profile_uuid} is LEFT on the stack: {outcome}",
        stacklevel=2,
    )


def assign_speaker_to_profile(
    api_session: requests.Session, backend_url: str, speaker_uuid: str, profile_uuid: str
) -> None:
    """Link one speaker to a profile the way the speakers page does: ``batch-verify`` ``assign``.

    The single-speaker ``assign-profile`` route was deleted in this release; the bulk route is
    the one the SPA calls. It answers 200 even when it did nothing (``failed_count > 0``), so the
    counters are the assertion: exactly one speaker updated and none failed.

    Raises:
        AssertionError: the route refused, or the speaker was not linked.
    """
    resp = api_session.post(
        f"{backend_url}/api/speaker-clusters/batch-verify",
        json={"speaker_uuids": [speaker_uuid], "profile_uuid": profile_uuid, "action": "assign"},
        timeout=30,
    )
    assert resp.status_code == 200, f"could not assign speaker {speaker_uuid}: {resp.text[:300]}"
    body = resp.json()
    assert body.get("updated_count") == 1 and body.get("failed_count") == 0, (
        f"speaker {speaker_uuid} was not linked to profile {profile_uuid}: {body}"
    )


def delete_profiles_named(api_session: requests.Session, backend_url: str, name: str) -> None:
    """Delete every speaker profile called ``name`` (case-insensitive), by uuid.

    For profiles a test CAUSES rather than creates: a speaker rename queues a labeling step that
    mints a profile of the new name when none exists. ``name`` must carry a uuid suffix, so this
    can only ever match the test's own objects. Walks every page of ``GET /speaker-profiles/profiles``
    (``{"items", "next_cursor"}``), so a profile past the first page is still found. Runs in
    teardown, so it never raises: an unreadable listing is a warning naming the profile.
    """
    wanted = name.strip().casefold()
    cursor: str | None = None
    # Bounded: a server that never ends the cursor chain cannot hang a teardown.
    for _ in range(_PROFILE_PAGES_MAX):
        params: dict[str, str | int] = {"limit": 100}
        if cursor:
            params["cursor"] = cursor
        try:
            resp = api_session.get(
                f"{backend_url}/api/speaker-profiles/profiles", params=params, timeout=15
            )
            page = resp.json() if resp.status_code == 200 else None
        except (requests.RequestException, ValueError) as exc:
            warnings.warn(f"could not list profiles to remove {name!r}: {exc!r}", stacklevel=2)
            return
        if not isinstance(page, dict) or not isinstance(page.get("items"), list):
            warnings.warn(
                f"could not list profiles to remove {name!r}: {resp.status_code} {resp.text[:200]}",
                stacklevel=2,
            )
            return
        for profile in page["items"]:
            if (
                isinstance(profile, dict)
                and str(profile.get("name", "")).strip().casefold() == wanted
            ):
                delete_speaker_profile(api_session, backend_url, str(profile["uuid"]))
        cursor = page.get("next_cursor")
        if not cursor:
            return
    warnings.warn(f"profile listing did not end while removing {name!r}", stacklevel=2)


@pytest.fixture
def owned_profile(api_session: requests.Session, backend_url: str) -> Iterator[str]:
    """A speaker profile the admin session OWNS, deleted however the test ends.

    Suites used to act on whatever profile the dev library held: the gender-confirm tests
    re-confirmed an ambient profile's gender (``confirm_profile_gender`` also bulk-updates
    every linked ``Speaker`` row, silently coercing members across files), and the sharing
    tests read "the admin's own profiles" that a stack may simply not have. Owning the
    profile makes the write unambiguous and the read deterministic.

    Yields:
        The created profile's UUID.
    """
    # `name`/`description` are bare function params on the handler, so FastAPI treats
    # them as QUERY parameters — a JSON body is silently ignored here. The prefix is one the
    # orphan sweep knows (scripts/dev/cleanup_test_data/shapes.py), for a run killed mid-test.
    resp = api_session.post(
        f"{backend_url}/api/speaker-profiles/profiles",
        params={"name": f"e2e-gender-{uuid.uuid4().hex[:8]}"},
        timeout=15,
    )
    assert resp.status_code in (200, 201), f"Create profile failed: {resp.status_code} {resp.text}"
    profile_uuid = str(resp.json()["uuid"])
    try:
        yield profile_uuid
    finally:
        # In a `finally`: a cleanup on the happy path is the one that does not run
        # when the assertion above it fails.
        delete_speaker_profile(api_session, backend_url, profile_uuid)
