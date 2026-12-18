"""The speaker lists page by keyset cursor: ``GET /speakers`` (the full list, cursor in the
``X-Next-Cursor`` header), ``GET /speaker-clusters`` and ``GET /speaker-clusters/unverified/inbox``.

Needs the migrated Postgres (pending the wave run). Red against the OFFSET routes: they ignored
``cursor``, so a walk served page 1 again; the cluster and inbox orders also had no ``id``
tie-break, so equal keys could come back in a different order on each page. The plan half
EXPLAINs the captured page statements with ``enable_seqscan = off`` (``tests/app_plan.py``).
"""

from __future__ import annotations

import uuid
from typing import Any

from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from fixtures.keyset_walk import api_fetch
from fixtures.keyset_walk import assert_each_once
from fixtures.keyset_walk import walk_pages
from fixtures.media_rows import add_media_file
from sqlalchemy import text

from app.db.list_indexes import SPEAKER_USER_NUMBER
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.services.clustering.queries import unverified_speakers_page
from app.services.speakers.speaker_list_queries import list_speakers_page
from app.services.speakers.speaker_list_queries import speaker_number


def _speaker(db, owner, media_file, name: str, **columns: Any) -> Speaker:
    row = Speaker(
        uuid=uuid.uuid4(),
        user_id=owner.id,
        media_file_id=media_file.id,
        name=name,
        **columns,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_speaker_number_matches_the_sql_expression_and_never_overflows():
    assert speaker_number("SPEAKER_07") == 7
    assert speaker_number("SPEAKER_123456789") == 123456789
    assert speaker_number("SPEAKER_1234567890") == 999  # ten digits: not a number label
    assert speaker_number("Alice") == 999
    assert speaker_number(None) == 999


def test_a_speaker_added_between_two_pages_of_the_full_list_is_neither_repeated_nor_skipped(
    client, user_token_headers, normal_user, db_session
):
    # A label is unique per file, so the ties on the number key (SPEAKER_01 twice, two
    # unnumbered names) come from two files; plus a label too long to be a number.
    file_a = add_media_file(db_session, normal_user.id, prefix="spkpage")
    file_b = add_media_file(db_session, normal_user.id, prefix="spkpage")
    named = [(file_a, "SPEAKER_01"), (file_b, "SPEAKER_01"), (file_a, "SPEAKER_00")]
    named += [(file_a, "Alice"), (file_b, "Bob"), (file_b, "SPEAKER_99999999999")]
    originals = [_speaker(db_session, normal_user, f, n) for f, n in named]
    media_file = add_media_file(db_session, normal_user.id, prefix="spkpage")

    def fetch(cursor: str | None) -> tuple[list[str], str | None]:
        params: dict[str, Any] = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        response = client.get("/api/speakers", params=params, headers=user_token_headers)
        assert response.status_code == 200, response.text
        return [row["uuid"] for row in response.json()], response.headers.get("X-Next-Cursor")

    seen = walk_pages(
        fetch, between=lambda: _speaker(db_session, normal_user, media_file, "SPEAKER_00")
    )

    original = {str(s.uuid) for s in originals}
    assert_each_once([k for k in seen if k in original], original)
    assert len(seen) == len(set(seen))


def test_a_speaker_verified_between_two_inbox_pages_does_not_push_another_off_the_list(
    client, user_token_headers, normal_user, db_session
):
    media_file = add_media_file(db_session, normal_user.id, prefix="inboxpage")
    originals = [
        _speaker(db_session, normal_user, media_file, f"SPEAKER_0{i}", confidence=0.5)
        for i in range(5)
    ]
    fetch = api_fetch(
        client,
        "/api/speaker-clusters/unverified/inbox",
        params={"per_page": 2},
        headers=user_token_headers,
        key="speaker_uuid",
    )
    first_keys: list[str] = []

    def verify_one_already_seen() -> None:
        reviewed = next(s for s in originals if str(s.uuid) in first_keys)
        reviewed.verified = True
        db_session.commit()

    def fetch_recording(cursor: str | None) -> tuple[list[str], str | None]:
        keys, nxt = fetch(cursor)
        if cursor is None:
            first_keys.extend(keys)
        return keys, nxt

    seen = walk_pages(fetch_recording, between=verify_one_already_seen)

    assert_each_once(seen, {str(s.uuid) for s in originals})


def test_cluster_pages_walk_the_whole_list_once(
    client, user_token_headers, normal_user, db_session
):
    clusters = []
    for i in range(5):
        cluster = SpeakerCluster(
            uuid=uuid.uuid4(), user_id=normal_user.id, label=None, member_count=2 + i % 2
        )
        db_session.add(cluster)
        clusters.append(cluster)
    db_session.commit()
    fetch = api_fetch(
        client, "/api/speaker-clusters", params={"per_page": 2}, headers=user_token_headers
    )

    def add_one() -> None:
        db_session.add(SpeakerCluster(uuid=uuid.uuid4(), user_id=normal_user.id, member_count=9))
        db_session.commit()

    seen = walk_pages(fetch, between=add_one)

    original = {str(c.uuid) for c in clusters}
    assert_each_once([k for k in seen if k in original], original)


def test_a_foreign_cursor_is_422_on_every_speaker_list(client, user_token_headers):
    for path, params in (
        ("/api/speakers", {"cursor": "x"}),
        ("/api/speaker-clusters", {"cursor": "x"}),
        ("/api/speaker-clusters/unverified/inbox", {"cursor": "x"}),
    ):
        response = client.get(path, params=params, headers=user_token_headers)
        assert response.status_code == 422, (path, response.text)


def test_the_full_speaker_list_seeks_on_the_user_number_index(ddl_session, ddl_normal_user):
    media_file = add_media_file(ddl_session, ddl_normal_user.id, prefix="spkplan")
    ddl_session.execute(
        text(
            "INSERT INTO speaker (uuid, user_id, media_file_id, name, verified) "
            "SELECT gen_random_uuid(), :user, :file, 'SPEAKER_' || lpad(g::text, 4, '0'), "
            "false FROM generate_series(1, 3000) g"
        ),
        {"user": ddl_normal_user.id, "file": media_file.id},
    )
    ddl_session.execute(
        text(SPEAKER_USER_NUMBER.create_sql().replace("INDEX CONCURRENTLY", "INDEX IF NOT EXISTS"))
    )
    ddl_session.execute(text("ANALYZE speaker"))
    criteria = [Speaker.user_id == ddl_normal_user.id]
    first, cursor = list_speakers_page(
        ddl_session, criteria, verified_only=False, file_id=None, cursor=None, page_size=100
    )
    assert len(first) == 100 and cursor is not None

    plan = explain_last(
        ddl_session,
        lambda: list_speakers_page(
            ddl_session, criteria, verified_only=False, file_id=None, cursor=cursor, page_size=100
        ),
        forced=True,
    )

    assert_index_used(plan, SPEAKER_USER_NUMBER.name)
    assert_no_seq_scan(plan, "speaker")


def test_the_inbox_page_reads_the_callers_speakers_by_index(ddl_session, ddl_normal_user):
    media_file = add_media_file(ddl_session, ddl_normal_user.id, prefix="inboxplan")
    ddl_session.execute(
        text(
            "INSERT INTO speaker (uuid, user_id, media_file_id, name, verified) "
            "SELECT gen_random_uuid(), :user, :file, 'SPEAKER_' || g, false "
            "FROM generate_series(1, 3000) g"
        ),
        {"user": ddl_normal_user.id, "file": media_file.id},
    )
    ddl_session.execute(text("ANALYZE speaker"))

    def page(cursor: str | None) -> Any:
        return unverified_speakers_page(
            ddl_session,
            user_id=ddl_normal_user.id,
            cursor=cursor,
            per_page=20,
            include_quarantined=False,
            organization_id=None,
        )

    _, cursor, total = page(None)
    assert total == 3000 and cursor is not None

    plan = explain_last(ddl_session, lambda: page(cursor), forced=True)

    assert_no_seq_scan(plan, "speaker")
    assert_index_used(plan)
