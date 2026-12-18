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
