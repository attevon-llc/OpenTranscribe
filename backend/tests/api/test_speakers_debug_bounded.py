"""The speaker diagnostics are bounded and read in a fixed number of statements.

``/debug/cross-media-data`` loaded every file, speaker and profile of the caller, and
``/debug/cross-media-by-name`` ran two queries (and a lazy file load per row) for each matching
speaker. Now each list is capped with a ``truncated`` flag, and the by-name report reads the
speakers of all matching profiles and names in one statement each.
"""

from __future__ import annotations

import uuid as uuid_pkg

import pytest

from app.api.endpoints.speakers import speakers_debug
from tests.fixtures.speaker_cleanup_seams import make_file
from tests.fixtures.speaker_cleanup_seams import make_profile
from tests.fixtures.speaker_cleanup_seams import make_speaker
from tests.query_budget import count_at_two_sizes

pytestmark = pytest.mark.unit


def _headers(h: dict) -> dict:
    return {k: v for k, v in h.items() if not k.startswith("_")}


def _named(db, user, name: str, count: int, *, profile=None) -> list:
    rows = []
    for _ in range(count):
        rows.append(
            make_speaker(
                db,
                user,
                make_file(db, user),
                display_name=name,
                profile_id=profile.id if profile else None,
                identity_source="human",
            )
        )
    db.commit()
    return rows


def _by_name(client, headers, name: str):
    response = client.get(
        "/api/speakers/debug/cross-media-by-name",
        params={"speaker_name": name},
        headers=_headers(headers),
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("linked", [False, True], ids=["by_name", "by_profile"])
def test_the_by_name_report_costs_the_same_statements_for_a_few_and_many_matches(
    client, admin_token_headers, db_session, admin_user, linked
):
    names = {}
    for size in (2, 12):
        name = f"Dbg {uuid_pkg.uuid4().hex[:8]}"
        profile = make_profile(db_session, admin_user, name) if linked else None
        _named(db_session, admin_user, name, size, profile=profile)
        names[size] = name
    seen: dict[int, dict] = {}

    def call(size: int) -> None:
        seen[size] = _by_name(client, admin_token_headers, names[size])

    def control(size: int) -> None:
        body = seen[size]
        assert body["speakers_found"] == size
        assert all(len(r["occurrences"]) == size for r in body["cross_media_results"])

    count_at_two_sizes(call, db_session.connection(), budget=40, control=control)


def test_matches_and_occurrences_are_capped_and_flagged(
    client, admin_token_headers, db_session, admin_user, monkeypatch
):
    monkeypatch.setattr(speakers_debug, "DEBUG_NAME_MATCHES_LIMIT", 2)
    monkeypatch.setattr(speakers_debug, "DEBUG_OCCURRENCES_LIMIT", 2)
    name = f"Dbg {uuid_pkg.uuid4().hex[:8]}"
    _named(db_session, admin_user, name, 5)

    body = _by_name(client, admin_token_headers, name)

    assert body["speakers_found"] == 2 and body["truncated"] is True and body["limit"] == 2
    for result in body["cross_media_results"]:
        assert result["occurrences_truncated"] is True
        assert result["similar_speakers_found"] == 2
        # itself first, then at most the cap of namesakes
        assert len(result["occurrences"]) == 3


def test_a_report_within_the_caps_says_so(client, admin_token_headers, db_session, admin_user):
    name = f"Dbg {uuid_pkg.uuid4().hex[:8]}"
    _named(db_session, admin_user, name, 3)

    body = _by_name(client, admin_token_headers, name)

    assert body["speakers_found"] == 3 and body["truncated"] is False
    assert {r["occurrences_truncated"] for r in body["cross_media_results"]} == {False}


def test_the_data_report_caps_each_list_and_flags_what_it_cut(
    client, admin_token_headers, db_session, admin_user, monkeypatch
):
    monkeypatch.setattr(speakers_debug, "DEBUG_ROWS_LIMIT", 2)
    monkeypatch.setattr(speakers_debug, "_collect_index_debug_documents", lambda uid: {})
    name = f"Dbg {uuid_pkg.uuid4().hex[:8]}"
    for n in range(3):  # a user's profile names are unique within a tenant
        make_profile(db_session, admin_user, f"{name} {n}")
    _named(db_session, admin_user, name, 3)

    response = client.get(
        "/api/speakers/debug/cross-media-data", headers=_headers(admin_token_headers)
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["limit"] == 2
    assert len(body["speakers"]) == 2 and len(body["profiles"]) == 2
    assert body["truncated"]["speakers"] is True and body["truncated"]["profiles"] is True
    assert body["analysis"]["total_speakers"] == 2
