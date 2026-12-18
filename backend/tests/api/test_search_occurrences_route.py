"""``GET /api/search/occurrences``: the in-file "show all" list's route (#1076 SQ-P, 9.4).

The service is replaced by a recorder: what is under test is the route's contract. It checks
the file through the permission chokepoint before any search, answers a tampered cursor with
400 ``invalid_cursor`` and an expired one with 410 ``cursor_expired``, and serialises the page.
The paging itself is ``tests/unit/search/test_infile_paging.py`` and, on a real engine,
``tests/integration/test_infile_paging_opensearch.py``.
"""

from __future__ import annotations

import uuid as uuid_pkg
from typing import Any

import pytest

from app.models.media import MediaFile
from app.models.user import User
from app.services.search import infile_paging
from app.services.search.search_cursor import InvalidCursorError
from app.services.search.search_types import SearchOccurrence

ROUTE = "/api/search/occurrences"


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.error: Exception | None = None

    def __call__(self, query: str, **kwargs: Any) -> infile_paging.OccurrencePage:
        self.calls.append({"query": str(query), **kwargs})
        if self.error is not None:
            raise self.error
        occurrence = SearchOccurrence(
            snippet="<mark>budget</mark> review",
            speaker="Ann",
            start_time=12.0,
            end_time=20.0,
            chunk_index=3,
            score=1.0,
        )
        return infile_paging.OccurrencePage(
            occurrences=[occurrence], total=7, next_cursor="next-token"
        )


@pytest.fixture
def listed(monkeypatch) -> _Recorder:
    from app.api.endpoints.search import search_occurrences

    recorder = _Recorder()
    monkeypatch.setattr(search_occurrences, "list_file_occurrences", recorder)
    return recorder


def _make_file(db_session, owner: User, **overrides) -> MediaFile:
    file_uuid = uuid_pkg.uuid4()
    media_file = MediaFile(
        uuid=file_uuid,
        user_id=owner.id,
        filename="occurrences.wav",
        storage_path=f"x/{file_uuid.hex}.wav",
        file_size=1,
        content_type="audio/wav",
        status="completed",
        **overrides,
    )
    db_session.add(media_file)
    db_session.commit()
    db_session.refresh(media_file)
    return media_file


def test_a_page_is_served_with_its_cursor(
    client, user_token_headers, normal_user, db_session, listed
):
    mine = _make_file(db_session, normal_user)

    response = client.get(
        ROUTE,
        headers=user_token_headers,
        params={"q": "budget", "file_uuid": str(mine.uuid), "cursor": "prev", "limit": 25},
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "occurrences": [
            {
                "snippet": "<mark>budget</mark> review",
                "speaker": "Ann",
                "start_time": 12.0,
                "end_time": 20.0,
                "chunk_index": 3,
            }
        ],
        "total": 7,
        "next_cursor": "next-token",
    }
    assert listed.calls[0]["file_uuid"] == str(mine.uuid)
    assert listed.calls[0]["cursor"] == "prev"
    assert listed.calls[0]["limit"] == 25
    assert listed.calls[0]["user_id"] == normal_user.id


def test_a_file_the_caller_cannot_see_is_refused_before_any_search(
    client, user_token_headers, other_user, db_session, listed
):
    theirs = _make_file(db_session, other_user)

    response = client.get(
        ROUTE, headers=user_token_headers, params={"q": "budget", "file_uuid": str(theirs.uuid)}
    )

    # Not shared with the caller: a 404, so the route is no existence signal.
    assert response.status_code == 404, response.text
    assert listed.calls == []


def test_an_invalid_operator_value_is_a_400_with_its_fixed_code(
    client, user_token_headers, normal_user, db_session, listed
):
    mine = _make_file(db_session, normal_user)

    response = client.get(
        ROUTE, headers=user_token_headers, params={"q": "date:soon", "file_uuid": str(mine.uuid)}
    )

    # The detail is built where the parser raises (a DomainError), never from caught text.
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == {"code": "search.syntax.invalid_date", "operator": "date"}
    assert listed.calls == []


def test_a_tampered_cursor_is_a_400(client, user_token_headers, normal_user, db_session, listed):
    mine = _make_file(db_session, normal_user)
    listed.error = InvalidCursorError("cursor signature")

    response = client.get(
        ROUTE,
        headers=user_token_headers,
        params={"q": "budget", "file_uuid": str(mine.uuid), "cursor": "forged"},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == {"code": "invalid_cursor"}


def test_an_expired_cursor_is_a_410(client, user_token_headers, normal_user, db_session, listed):
    mine = _make_file(db_session, normal_user)
    listed.error = infile_paging.CursorExpiredError("expired")

    response = client.get(
        ROUTE,
        headers=user_token_headers,
        params={"q": "budget", "file_uuid": str(mine.uuid), "cursor": "old"},
    )

    assert response.status_code == 410
    assert response.json()["detail"] == {"code": "cursor_expired"}


def test_a_page_size_above_the_bound_is_refused(client, user_token_headers, listed):
    response = client.get(
        ROUTE,
        headers=user_token_headers,
        params={"q": "budget", "file_uuid": str(uuid_pkg.uuid4()), "limit": 1000},
    )

    assert response.status_code == 422
    assert listed.calls == []
