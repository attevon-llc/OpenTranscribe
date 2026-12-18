"""``segments?include=words`` and ``speaker-timeline`` over the real routes. Needs Postgres."""

from __future__ import annotations

import uuid

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.transcript_segment import TranscriptSegment
from app.services.speakers.speaker_timeline_queries import turns_statement

pytestmark = pytest.mark.usefixtures("speaker_os_seams")


def _file(db, owner, duration=60.0) -> MediaFile:
    mf = MediaFile(
        user_id=owner.id,
        filename="tl.wav",
        storage_path=f"test/{uuid.uuid4().hex}.wav",
        file_size=1,
        content_type="audio/wav",
        status="completed",
        duration=duration,
    )
    db.add(mf)
    db.commit()
    return mf


def _speaker(db, owner, mf, name) -> Speaker:
    spk = Speaker(user_id=owner.id, media_file_id=mf.id, name=name)
    db.add(spk)
    db.commit()
    return spk


def _seg(db, mf, start, end, text, speaker=None, words=None) -> None:
    db.add(
        TranscriptSegment(
            media_file_id=mf.id,
            start_time=start,
            end_time=end,
            text=text,
            speaker_id=speaker.id if speaker else None,
            words=words,
        )
    )
    db.commit()


def _w(*tokens):
    return [
        {"word": t, "start": i * 0.5, "end": i * 0.5 + 0.4, "score": 0.25 * (i + 1)}
        for i, t in enumerate(tokens)
    ]


def _segments(client, headers, mf, **params):
    return client.get(f"/api/files/{mf.uuid}/segments", headers=headers, params=params)


def test_include_words_returns_offsets_and_null_after_edit(
    client, user_token_headers, normal_user, db_session
):
    mf = _file(db_session, normal_user)
    _seg(db_session, mf, 0, 2, "Hello world", words=_w("Hello", "world"))
    _seg(db_session, mf, 2, 4, "edited text here", words=_w("original", "text"))
    segs = _segments(client, user_token_headers, mf, include="words").json()["transcript_segments"]
    assert segs[0]["words"] == [[0.0, 0.4, 0, 5, 0.25], [0.5, 0.9, 6, 11, 0.5]]
    assert segs[1]["words"] is None


def test_default_payload_has_no_word_timings(client, user_token_headers, normal_user, db_session):
    mf = _file(db_session, normal_user)
    _seg(db_session, mf, 0, 2, "Hello world", words=_w("Hello", "world"))
    seg = _segments(client, user_token_headers, mf).json()["transcript_segments"][0]
    assert seg["words"] is None


def test_timeline_merges_gaps_per_speaker_and_orders_ordinals(
    client, user_token_headers, normal_user, db_session
):
    mf = _file(db_session, normal_user, duration=30.0)
    a = _speaker(db_session, normal_user, mf, "SPEAKER_00")
    b = _speaker(db_session, normal_user, mf, "SPEAKER_01")
    _seg(db_session, mf, 0.0, 2.0, "a1", a)
    _seg(db_session, mf, 2.3, 4.0, "a2", a)  # gap 0.3 < 0.5: merges
    _seg(db_session, mf, 4.0, 5.0, "b1", b)
    _seg(db_session, mf, 6.0, 7.0, "a3", a)  # gap 2.0: new turn
    _seg(db_session, mf, 8.0, 9.0, "nobody")  # unattributed: omitted
    body = client.get(f"/api/files/{mf.uuid}/speaker-timeline", headers=user_token_headers).json()
    assert body["duration_s"] == 30.0
    assert body["turns"] == [[0.0, 4.0, 0], [4.0, 5.0, 1], [6.0, 7.0, 0]]
    assert [(s["uuid"], s["ordinal"]) for s in body["speakers"]] == [
        (str(a.uuid), 0),
        (str(b.uuid), 1),
    ]
    assert body["speakers"][0]["talk_s"] == 5.0
    assert body["speakers"][0]["first_start_s"] == 0.0


def test_timeline_overlapping_segments_stay_one_turn(
    client, user_token_headers, normal_user, db_session
):
    mf = _file(db_session, normal_user)
    a = _speaker(db_session, normal_user, mf, "SPEAKER_00")
    _seg(db_session, mf, 0.0, 10.0, "long", a)
    _seg(db_session, mf, 1.0, 2.0, "inside", a)
    _seg(db_session, mf, 10.2, 11.0, "next", a)
    turns = client.get(f"/api/files/{mf.uuid}/speaker-timeline", headers=user_token_headers).json()[
        "turns"
    ]
    assert turns == [[0.0, 11.0, 0]]


def test_timeline_etag_and_304(client, user_token_headers, normal_user, db_session):
    mf = _file(db_session, normal_user)
    a = _speaker(db_session, normal_user, mf, "SPEAKER_00")
    _seg(db_session, mf, 0.0, 1.0, "x", a)
    url = f"/api/files/{mf.uuid}/speaker-timeline"
    first = client.get(url, headers=user_token_headers)
    etag = first.headers["etag"]
    again = client.get(url, headers={**user_token_headers, "If-None-Match": etag})
    assert again.status_code == 304
    _seg(db_session, mf, 5.0, 6.0, "y", a)
    changed = client.get(url, headers={**user_token_headers, "If-None-Match": etag})
    assert changed.status_code == 200
    assert changed.headers["etag"] != etag


def test_timeline_cap_limits_rows(db_session, normal_user):
    mf = _file(db_session, normal_user)
    a = _speaker(db_session, normal_user, mf, "SPEAKER_00")
    for i in range(6):
        _seg(db_session, mf, i * 2.0, i * 2.0 + 1.0, f"s{i}", a)
    from app.services.speakers.speaker_timeline_queries import merged_turns

    assert len(merged_turns(db_session, mf.id, limit=4)) == 4


def test_timeline_other_users_file_is_404_like_unknown(
    client, other_user_auth_headers, normal_user, db_session
):
    mf = _file(db_session, normal_user)
    theirs = client.get(f"/api/files/{mf.uuid}/speaker-timeline", headers=other_user_auth_headers)
    unknown = client.get(
        f"/api/files/{uuid.uuid4()}/speaker-timeline", headers=other_user_auth_headers
    )
    assert theirs.status_code == unknown.status_code == 404
    assert theirs.json() == unknown.json()


def test_timeline_query_uses_the_segment_index(db_session, normal_user):
    mf = _file(db_session, normal_user)
    a = _speaker(db_session, normal_user, mf, "SPEAKER_00")
    _seg(db_session, mf, 0.0, 1.0, "x", a)
    plan = explain_last(
        db_session, lambda: db_session.execute(turns_statement(mf.id, limit=10)), forced=True
    )
    assert_no_seq_scan(plan, "transcript_segment")
    assert_index_used(plan)
