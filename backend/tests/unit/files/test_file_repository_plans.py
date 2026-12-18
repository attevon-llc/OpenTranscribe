"""Every statement of the file repository modules is served by an index, or is counted.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Covers ``comment_queries``, ``file_route_queries``, ``upload_prepare_queries``,
``analytics_queries``, ``file_availability_queries``, ``file_hash_queries``,
``file_provenance_queries`` and ``hidden_media_queries``. Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

import uuid

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from sqlalchemy import true

from app.core.tenancy import UNSCOPED
from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment
from app.services.files import analytics_queries
from app.services.files import comment_queries
from app.services.files import file_availability_queries
from app.services.files import file_hash_queries
from app.services.files import file_provenance_queries
from app.services.files import file_route_queries
from app.services.files import hidden_media_queries
from app.services.files import upload_prepare_queries
from app.services.files.file_availability import unavailable_pred
from tests.fixtures.speaker_cleanup_seams import make_speaker
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_tag
from tests.fixtures.tag_world import make_user
from tests.fixtures.tag_world import word

pytestmark = pytest.mark.unit

_UUID = uuid.UUID("00000000-0000-0000-0000-000000000001")


def assert_indexed_call(db, call, *, minimum: int = 1) -> None:
    captured = capture(db, call)
    assert len(captured) >= minimum
    for statement in captured:
        assert_no_seq_scan(app_explain(db, statement, forced=True))


def test_comment_statements_use_an_index(db_session):
    for call in (
        lambda: comment_queries.list_file_comments(db_session, 1, order_by_timestamp=True),
        lambda: comment_queries.load_comment(db_session, 1),
        lambda: comment_queries.get_comment_file(db_session, 1),
        lambda: comment_queries.file_organization_id(db_session, 1),
        lambda: comment_queries.file_org_and_owner(db_session, 1),
        lambda: comment_queries.file_owner_id(db_session, 1),
    ):
        assert_indexed_call(db_session, call)
    owner = make_user(db_session, "plan-comment")
    media = make_file(db_session, owner)
    comment = comment_queries.add_comment(
        db_session, media_file_id=media.id, user_id=owner.id, text="x", timestamp=1.0
    )
    assert comment.id > 0


def test_file_lookups_use_an_index(db_session):
    for call in (
        lambda: file_route_queries.get_file_by_id(db_session, 1),
        lambda: file_route_queries.get_file_by_public_uuid(db_session, _UUID),
        lambda: file_route_queries.get_owned_file_by_uuid(db_session, _UUID, 1),
        lambda: file_route_queries.get_owned_file_in_tenant(
            db_session, 1, user_id=1, organization_id=UNSCOPED
        ),
        lambda: file_route_queries.get_pending_upload(
            db_session, _UUID, user_id=1, organization_id=None
        ),
        lambda: file_route_queries.withdraw_pending_redaction(db_session, 1, None),
        lambda: file_route_queries.get_segment_with_speaker(db_session, _UUID, 1),
        lambda: file_route_queries.find_imported_duplicate(
            db_session, user_id=1, organization_id=None, normalized_url="u", video_id="v"
        ),
    ):
        assert_indexed_call(db_session, call)


def test_transcript_reads_and_deletes_use_an_index(db_session):
    for call in (
        lambda: file_route_queries.file_has_segments(db_session, 1),
        lambda: file_route_queries.list_ordered_segments(db_session, 1),
        lambda: file_route_queries.list_file_speakers(db_session, 1),
        lambda: file_route_queries.list_comments_by_time(db_session, 1),
        lambda: file_route_queries.page_transcript_segments(db_session, 1, 50, None),
        lambda: file_route_queries.count_speaker_turns(db_session, 1),
        lambda: file_route_queries.list_file_speaker_ids(db_session, 1),
        lambda: file_route_queries.delete_file_segments(db_session, 1),
        lambda: file_route_queries.unlink_segment_speakers(db_session, 1),
        lambda: file_route_queries.delete_file_speakers(db_session, 1),
        lambda: file_route_queries.delete_file_analytics(db_session, 1),
        lambda: file_route_queries.delete_file_topic_suggestions(db_session, 1),
        lambda: file_route_queries.list_file_tags(db_session, 1, None),
        lambda: file_route_queries.get_file_analytics(db_session, 1),
        lambda: file_route_queries.list_file_speakers_with_profile(db_session, 1),
    ):
        assert_indexed_call(db_session, call)


def test_the_unfinished_upload_probe_reads_segments_by_file(db_session):
    media = MediaFile(filename="p.mp3", storage_path="", content_type="audio/mpeg", user_id=1)
    media.id = 1
    assert_indexed_call(
        db_session, lambda: file_route_queries.is_unfinished_upload(db_session, media)
    )


def test_gallery_pages_are_keyset_pages_on_a_total_order(db_session):
    base, _owner = file_route_queries.gallery_base_query(
        db_session, [], user_id=1, org_scope=None, ownership="mine", sees_all=False
    )
    keyset = file_route_queries.gallery_keyset("upload_time", "desc")
    first_page = capture(
        db_session, lambda: file_route_queries.page_media_files(base, keyset, None, 20)
    )
    assert len(first_page) == 1
    assert "ORDER BY" in first_page[0].statement
    assert len(capture(db_session, lambda: file_route_queries.count_media_files(base))) == 1
    assert (
        len(
            capture(
                db_session,
                lambda: file_route_queries.gallery_page(
                    base, sort_by="filename", sort_order="asc", cursor=None, limit=20
                ),
            )
        )
        >= 1
    )
    for ownership in ("shared", "all"):
        query, _ = file_route_queries.gallery_base_query(
            db_session, [], user_id=1, org_scope=None, ownership=ownership, sees_all=False
        )
        assert len(capture(db_session, lambda query=query: query.limit(1).all())) == 1
    sees_all, _ = file_route_queries.gallery_base_query(
        db_session, [], user_id=1, org_scope=1, ownership="mine", sees_all=True
    )
    assert len(capture(db_session, lambda: sees_all.limit(1).all())) == 1
    assert file_route_queries.SEGMENT_KEYSET is not None
    assert file_route_queries.SegmentPage is not None


def test_upload_preparation_statements_use_an_index(db_session):
    owner = make_user(db_session, "plan-batch")
    media = make_file(db_session, owner)
    tag = make_tag(db_session, word("plan"), user_id=owner.id)
    for call in (
        lambda: upload_prepare_queries.insert_upload_batch_if_absent(
            db_session, _UUID, owner.id, "multi_upload"
        ),
        lambda: upload_prepare_queries.bump_upload_batch_file_count(db_session, 1),
        lambda: upload_prepare_queries.usable_collections_in_file_tenant(
            db_session, 1, 1, [str(_UUID)]
        ),
        lambda: upload_prepare_queries.member_collection_ids(db_session, [1], media.id),
        lambda: upload_prepare_queries.attach_tags_to_file(db_session, media.id, [tag.id]),
    ):
        assert_indexed_call(db_session, call)
    batch = upload_prepare_queries.get_or_create_upload_batch(db_session, _UUID, owner.id)
    assert upload_prepare_queries.get_upload_batch(db_session, _UUID) is batch
    upload_prepare_queries.add_file_to_collections(db_session, media.id, owner.id, [])
    upload_prepare_queries.add_tags_to_file(db_session, media.id, [], owner.id)


def test_analytics_segments_load_their_speakers_in_one_extra_statement(db_session):
    assert_indexed_call(db_session, lambda: analytics_queries.segments_for_analytics(db_session, 1))
    owner = make_user(db_session, "plan-analytics")
    media = make_file(db_session, owner)
    for i in range(4):
        speaker = make_speaker(db_session, owner, media, name=f"SPEAKER_0{i}")
        db_session.add(
            TranscriptSegment(
                media_file_id=media.id,
                speaker_id=speaker.id,
                start_time=float(i),
                end_time=float(i) + 0.5,
                text=f"line {i}",
            )
        )
    db_session.commit()
    db_session.expire_all()

    def names():
        segments = analytics_queries.segments_for_analytics(db_session, media.id)
        return [segment.speaker and segment.speaker.name for segment in segments]

    statements = capture(db_session, names)
    # the segment read, one IN-batched speaker read, and the speakers' own selectin of their
    # file: three statements for four speakers (a lazy load per segment would be six)
    assert len(statements) == 3


def test_availability_reads_use_an_index(db_session):
    for call in (
        lambda: file_availability_queries.unavailable_uuids(
            db_session, [_UUID], unavailable_pred()
        ),
        lambda: file_availability_queries.states_by_ids(db_session, [1]),
        lambda: file_availability_queries.unavailable_states(db_session, unavailable_pred()),
        lambda: file_availability_queries.state_by_id(db_session, 1),
        lambda: file_availability_queries.state_by_uuid(db_session, _UUID),
        lambda: file_availability_queries.states_by_uuids(db_session, [_UUID]),
    ):
        assert_indexed_call(db_session, call)


def test_fingerprint_lookups_use_an_index(db_session):
    for call in (
        lambda: file_hash_queries.user_has_organization_membership(db_session, 1),
        lambda: file_hash_queries.live_file_by_fingerprint(db_session, "ab", 1, None),
        lambda: file_hash_queries.live_file_by_imohash(db_session, "ab", 1, true()),
        lambda: file_hash_queries.failed_duplicates(db_session, "ab", 1, None),
    ):
        assert_indexed_call(db_session, call)


def test_provenance_writes_use_the_primary_key(db_session):
    assert_indexed_call(
        db_session,
        lambda: file_provenance_queries.write_stage(db_session, 1, "summary", "{}", new_run=False),
    )
    assert_indexed_call(
        db_session,
        lambda: file_provenance_queries.write_stage(db_session, 1, "summary", "{}", new_run=True),
    )
    assert_indexed_call(
        db_session, lambda: file_provenance_queries.set_diarization_columns(db_session, 1, "p", "m")
    )
    assert_indexed_call(
        db_session, lambda: file_provenance_queries.diarization_provider_of(db_session, 1)
    )


def test_hide_statements_use_an_index(db_session):
    owner = make_user(db_session, "plan-hide")
    media = make_file(db_session, owner)
    for call in (
        lambda: hidden_media_queries.hidden_file_uuids(db_session, owner.id),
        lambda: hidden_media_queries.hidden_ids_among(db_session, owner.id, [media.id]),
        lambda: hidden_media_queries.count_hidden(db_session, owner.id),
        lambda: hidden_media_queries.insert_hidden(db_session, owner.id, [media.id]),
        lambda: hidden_media_queries.delete_hidden(db_session, owner.id, [media.id]),
    ):
        assert_indexed_call(db_session, call)
    hidden_media_queries.lock_user_hides(db_session, 1102, 1)
