"""``page_transcript_segments`` seeks on the segment content index (pending the wave run).

The keyset predicate is the row comparison ``(start_time, end_time, id) > (...)`` with
``media_file_id`` fixed; ``uq_transcript_segment_content`` leads with
``(media_file_id, start_time, end_time)``, which serves it as an index condition. EXPLAINed
with ``enable_seqscan = off`` (``tests/app_plan.py``) over a 3,000-segment file.
"""

from __future__ import annotations

from app_plan import assert_no_seq_scan
from app_plan import explain_last
from fixtures.media_rows import add_media_file
from sqlalchemy import text

from app.services.files.file_route_queries import page_transcript_segments


def test_a_later_segment_page_reads_the_segment_index(ddl_session, ddl_normal_user):
    media = add_media_file(ddl_session, ddl_normal_user.id, prefix="segplan")
    ddl_session.execute(
        text(
            "INSERT INTO transcript_segment (uuid, media_file_id, start_time, end_time, text) "
            "SELECT gen_random_uuid(), :f, g, g + 0.9, 'segment ' || g "
            "FROM generate_series(1, 3000) g"
        ),
        {"f": media.id},
    )
    ddl_session.execute(text("ANALYZE transcript_segment"))
    first = page_transcript_segments(ddl_session, media.id, 500, None)
    assert first.next_cursor is not None and len(first.rows) == 500

    plan = explain_last(
        ddl_session,
        lambda: page_transcript_segments(ddl_session, media.id, 500, first.next_cursor),
        forced=True,
    )

    assert_no_seq_scan(plan, "transcript_segment")
    later = page_transcript_segments(ddl_session, media.id, 500, first.next_cursor)
    assert (later.start_index, later.total) == (500, 3000)
