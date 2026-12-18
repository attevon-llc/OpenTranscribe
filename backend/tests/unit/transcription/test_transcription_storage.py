"""Persistence tests for ``app/tasks/transcription/storage.py``.

This module is the **single write path that ends a transcription**. Every ASR route in
the product — local WhisperX, the cloud providers, the legacy task, and the rediarize
retry — funnels into ``save_transcript_segments()`` and
``update_media_file_transcription_status()`` (see ``finalize.py`` L174/L287,
``rediarize_task.py`` L341). It is also the point where ``MediaFile.status`` flips to
``COMPLETED``.

That makes its failure mode the worst one in ``app/tasks``: nothing here raises a 500 that
anybody sees. A defect either **loses transcript rows**, **doubles them on a retry**, or
**writes a wrong scalar onto the MediaFile** — and the user just gets a file that looks
finished and is quietly wrong. It had no tests at all.

What is pinned here, in order:

1. **Round-trip fidelity** — every segment reaches the DB with its own field values, not
   its neighbour's.
2. **Re-save replaces, never appends.** The delete-then-insert guard at L40-L50 is the only
   thing standing between a retried transcription and a doubled transcript.
3. **Word-timestamp filtering** — entries without both ``start`` and ``end`` are dropped,
   and a segment left with nothing stores SQL ``NULL`` rather than ``[]``.
4. **The completion state transition** — status, language, and the model-provenance
   columns.
5. **The duration write.** A probed media duration is never overwritten (issues #455,
   #969); speech extent is only a fallback for an unprobed file, and then it is max(end)
   (``test_completing_with_no_segments_keeps_the_probed_duration``,
   ``test_unprobed_duration_falls_back_to_the_latest_segment_end``). Plus a stable-order
   guard on ``get_unique_speaker_names``.

Following the characterization-test convention of ``tests/unit/search/test_chunking_service.py``.
"""

from __future__ import annotations

import ast
import uuid as uuid_module
from typing import Any

import pytest

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment
from app.tasks.transcription.storage import generate_full_transcript
from app.tasks.transcription.storage import get_unique_speaker_names
from app.tasks.transcription.storage import save_transcript_segments
from app.tasks.transcription.storage import update_media_file_transcription_status

#: A duration a real pipeline would already have written from ffprobe, in
#: ``metadata_extractor.py`` L455, well before transcription finishes.
PROBED_DURATION = 3600.0


def _segment(start: float, end: float, text: str, **extra: Any) -> dict[str, Any]:
    """Build a processed segment in the shape ``process_segments_with_speakers`` emits."""
    seg: dict[str, Any] = {"start": start, "end": end, "text": text}
    seg.update(extra)
    return seg


@pytest.fixture
def media_file(db_session, normal_user) -> MediaFile:
    """A MediaFile mid-processing, with the duration ffprobe would already have set."""
    mf = MediaFile(
        uuid=uuid_module.uuid4(),
        user_id=normal_user.id,
        filename="storage_test.mp3",
        storage_path=f"user_{normal_user.id}/storage_test.mp3",
        file_size=4096,
        content_type="audio/mpeg",
        status=FileStatus.PROCESSING,
        duration=PROBED_DURATION,
    )
    db_session.add(mf)
    db_session.commit()
    db_session.refresh(mf)
    return mf


def _stored_segments(db_session, file_id: int) -> list[TranscriptSegment]:
    """Every persisted segment for a file, in start-time order."""
    rows: list[TranscriptSegment] = (
        db_session.query(TranscriptSegment)
        .filter(TranscriptSegment.media_file_id == file_id)
        .order_by(TranscriptSegment.start_time)
        .all()
    )
    return rows


# --------------------------------------------------------------------------------------
# 1. Round-trip fidelity
# --------------------------------------------------------------------------------------


def test_every_segment_round_trips_with_its_own_field_values(db_session, media_file):
    """Each saved row carries its own start/end/text/confidence, not a neighbour's.

    A bulk insert that reuses one record dict, or zips the columns wrongly, produces
    exactly the right number of rows with the wrong contents — which a count-only
    assertion would pass.
    """
    segments = [
        _segment(0.0, 1.5, "first", confidence=0.91),
        _segment(1.5, 3.25, "second", confidence=0.82),
        _segment(3.25, 7.0, "third", confidence=0.73),
    ]

    save_transcript_segments(db_session, media_file.id, segments)

    rows = _stored_segments(db_session, media_file.id)
    assert len(rows) == 3, "expected one row per input segment"
    assert [r.text for r in rows] == ["first", "second", "third"]
    assert [r.start_time for r in rows] == [0.0, 1.5, 3.25]
    assert [r.end_time for r in rows] == [1.5, 3.25, 7.0]
    assert [r.confidence for r in rows] == [
        pytest.approx(0.91),
        pytest.approx(0.82),
        pytest.approx(0.73),
    ]
    assert len({r.uuid for r in rows}) == 3, "each row needs its own uuid"


def test_saving_an_empty_segment_list_writes_nothing_and_does_not_raise(db_session, media_file):
    """A silent recording must not produce a phantom row or an exception."""
    save_transcript_segments(db_session, media_file.id, [])

    assert _stored_segments(db_session, media_file.id) == []


def test_overlap_marking_round_trips_and_non_overlapping_segments_stay_clean(
    db_session, media_file
):
    """Overlap flags group simultaneous speech in the UI; they must not bleed across rows.

    Note what this test deliberately does NOT claim: that the ``uuid_module.UUID(...)``
    coercion at L66 is load-bearing. It is not — deleting it leaves this test green,
    because psycopg2 adapts the string itself. The fail-fast behaviour that coercion *does*
    buy is pinned by the next test instead.
    """
    group_id = uuid_module.uuid4()
    segments = [
        _segment(
            0.0,
            1.0,
            "alpha",
            is_overlap=True,
            overlap_group_id=str(group_id),
            overlap_confidence=0.64,
        ),
        _segment(1.0, 2.0, "beta", is_overlap=False),
    ]

    save_transcript_segments(db_session, media_file.id, segments)

    rows = _stored_segments(db_session, media_file.id)
    assert len(rows) == 2
    assert rows[0].is_overlap is True
    assert rows[0].overlap_group_id == group_id
    assert rows[0].overlap_confidence == pytest.approx(0.64)
    assert rows[1].is_overlap is False
    assert rows[1].overlap_group_id is None
    assert rows[1].overlap_confidence is None


def test_a_malformed_overlap_group_id_fails_in_python_not_inside_the_transaction(
    db_session, media_file
):
    """The L66 coercion is what makes a bad group id a ``ValueError`` and not a DB error.

    ``save_transcript_segments`` runs inside the finalize path's ``session_scope``. A
    malformed value that reaches Postgres raises a ``DataError`` that puts the connection
    into "current transaction is aborted", so every *subsequent* statement in that scope —
    including ``update_media_file_transcription_status`` — fails too and the file is left
    in PROCESSING forever. Failing in Python keeps the session usable.

    Drop the coercion and this test fails with ``psycopg2.errors.InvalidTextRepresentation``
    instead of ``ValueError``.
    """
    with pytest.raises(ValueError):
        save_transcript_segments(
            db_session,
            media_file.id,
            [_segment(0.0, 1.0, "bad", is_overlap=True, overlap_group_id="not-a-uuid")],
        )

    # The session is still usable — a subsequent write in the same scope succeeds. Under a
    # DataError the connection would be in "current transaction is aborted" and this raises.
    save_transcript_segments(db_session, media_file.id, [_segment(0.0, 1.0, "recovered")])
    assert [r.text for r in _stored_segments(db_session, media_file.id)] == ["recovered"]


# --------------------------------------------------------------------------------------
# 2. Re-save replaces rather than appends
# --------------------------------------------------------------------------------------


def test_resaving_replaces_the_previous_transcript_instead_of_doubling_it(db_session, media_file):
    """The retry path (rediarize, recovery re-run) must not append to the old transcript.

    Without the delete at L48 a re-run leaves both copies interleaved, and the file still
    reads as COMPLETED. The assertion is on the surviving *text*, not just the count: a
    delete that removed the new rows instead of the old ones would keep the count right.
    """
    save_transcript_segments(
        db_session,
        media_file.id,
        [
            _segment(0.0, 1.0, "old-one"),
            _segment(1.0, 2.0, "old-two"),
            _segment(2.0, 3.0, "old-three"),
        ],
    )
    assert len(_stored_segments(db_session, media_file.id)) == 3, "precondition: first save landed"

    save_transcript_segments(
        db_session,
        media_file.id,
        [_segment(0.0, 1.0, "new-one"), _segment(1.0, 2.0, "new-two")],
    )

    rows = _stored_segments(db_session, media_file.id)
    assert [r.text for r in rows] == ["new-one", "new-two"]


def test_resaving_only_clears_the_target_files_segments(db_session, normal_user, media_file):
    """The delete is filtered by ``media_file_id`` — a sibling file's transcript survives.

    An unfiltered ``TranscriptSegment.delete()`` would wipe the whole table on every
    completion, which is unrecoverable and would still leave this file looking correct.
    """
    other = MediaFile(
        uuid=uuid_module.uuid4(),
        user_id=normal_user.id,
        filename="bystander.mp3",
        storage_path=f"user_{normal_user.id}/bystander.mp3",
        file_size=1024,
        content_type="audio/mpeg",
        status=FileStatus.COMPLETED,
    )
    db_session.add(other)
    db_session.commit()
    db_session.refresh(other)

    save_transcript_segments(db_session, other.id, [_segment(0.0, 1.0, "bystander-text")])
    save_transcript_segments(db_session, media_file.id, [_segment(0.0, 1.0, "target-a")])
    save_transcript_segments(db_session, media_file.id, [_segment(0.0, 1.0, "target-b")])

    assert [r.text for r in _stored_segments(db_session, other.id)] == ["bystander-text"]
    assert [r.text for r in _stored_segments(db_session, media_file.id)] == ["target-b"]


def test_an_empty_resave_leaves_the_existing_transcript_untouched(db_session, media_file):
    """``save_transcript_segments`` returns early on ``[]`` — *before* the delete.

    That ordering is load-bearing: an empty result from a failed re-run must not erase a
    transcript the user already has. Pinning it stops the early-return being "tidied" to
    after the delete.
    """
    save_transcript_segments(db_session, media_file.id, [_segment(0.0, 1.0, "keep-me")])

    save_transcript_segments(db_session, media_file.id, [])

    assert [r.text for r in _stored_segments(db_session, media_file.id)] == ["keep-me"]


# --------------------------------------------------------------------------------------
# 3. Word-level timestamp filtering
# --------------------------------------------------------------------------------------


def test_word_entries_without_both_timestamps_are_dropped_and_the_rest_survive(
    db_session, media_file
):
    """Word timestamps drive the click-to-seek UI; a half-specified word would break it."""
    segments = [
        _segment(
            0.0,
            2.0,
            "one two three four",
            words=[
                {"word": "one", "start": 0.0, "end": 0.4, "score": 0.9},
                {"word": "two", "start": 0.4},  # no end
                {"word": "three", "end": 1.4},  # no start
                {"word": "four", "start": 1.4, "end": 2.0, "probability": 0.55},
            ],
        )
    ]

    save_transcript_segments(db_session, media_file.id, segments)

    rows = _stored_segments(db_session, media_file.id)
    assert len(rows) == 1
    stored_words = rows[0].words
    assert stored_words is not None, "the segment had two usable words"
    assert [w["word"] for w in stored_words] == ["one", "four"]
    assert stored_words[0]["score"] == pytest.approx(0.9)
    # `probability` is the faster-whisper spelling and is read as the score fallback.
    assert stored_words[1]["score"] == pytest.approx(0.55)


def test_a_word_without_a_score_defaults_to_full_confidence(db_session, media_file):
    """Neither ``score`` nor ``probability`` present → 1.0, never a missing key."""
    save_transcript_segments(
        db_session,
        media_file.id,
        [_segment(0.0, 1.0, "solo", words=[{"word": "solo", "start": 0.0, "end": 1.0}])],
    )

    rows = _stored_segments(db_session, media_file.id)
    assert len(rows) == 1
    assert rows[0].words == [{"word": "solo", "start": 0.0, "end": 1.0, "score": 1.0}]


def test_a_segment_whose_words_are_all_unusable_stores_null_not_an_empty_list(
    db_session, media_file
):
    """``[]`` and ``NULL`` read differently downstream — pin which one is written."""
    save_transcript_segments(
        db_session,
        media_file.id,
        [
            _segment(0.0, 1.0, "no usable words", words=[{"word": "x"}]),
            _segment(1.0, 2.0, "no words key at all"),
            _segment(2.0, 3.0, "explicitly empty", words=[]),
        ],
    )

    rows = _stored_segments(db_session, media_file.id)
    assert len(rows) == 3
    assert [r.words for r in rows] == [None, None, None]


# --------------------------------------------------------------------------------------
# 4. The completion state transition
# --------------------------------------------------------------------------------------


def test_completion_flips_status_and_records_the_processing_provenance(db_session, media_file):
    """The transition the whole pipeline exists to reach, asserted on the real row."""
    segments = [_segment(0.0, 10.0, "hello"), _segment(10.0, 42.5, "world")]

    update_media_file_transcription_status(
        db_session,
        media_file.id,
        segments,
        language="de",
        whisper_model="large-v3-turbo",
        diarization_model="pyannote/speaker-diarization-community-1",
        diarization_provider="native",
        embedding_mode="v4",
        asr_provider="deepgram",
        asr_model="nova-3",
        asr_task="translate",
        diarization_disabled=False,
    )

    db_session.refresh(media_file)
    assert media_file.status == FileStatus.COMPLETED
    assert media_file.language == "de"
    assert media_file.completed_at is not None
    assert media_file.whisper_model == "large-v3-turbo"
    assert media_file.diarization_model == "pyannote/speaker-diarization-community-1"
    assert media_file.diarization_provider == "native", (
        "issue #706: the engine that actually served diarization must land on the row, "
        "not just the model name"
    )
    assert media_file.embedding_mode == "v4"
    assert media_file.asr_provider == "deepgram"
    assert media_file.asr_model == "nova-3"
    assert media_file.asr_task == "translate", "E-7: which task ran is recorded on the file"
    assert media_file.diarization_disabled is False
    assert media_file.duration == pytest.approx(PROBED_DURATION), (
        "issue #969: completion must keep the probed media duration, not replace it with "
        "the transcript's speech extent (42.5)"
    )


def test_completion_does_not_clobber_a_file_quarantined_mid_transcription(db_session, media_file):
    """Issue #824: a file quarantined while still transcribing must not have its
    display status clobbered by this unrelated pipeline write, and must still be
    releasable afterwards -- the pipeline's real verdict lands in
    pre_quarantine_status, which is exactly what release_file reads back to
    restore the file's true state on release."""
    media_file.status = FileStatus.QUARANTINED
    media_file.is_quarantined = True
    media_file.legal_hold = True
    media_file.completed_at = None
    db_session.commit()

    update_media_file_transcription_status(
        db_session,
        media_file.id,
        [_segment(0.0, 10.0, "hello")],
        language="en",
    )

    db_session.refresh(media_file)
    assert media_file.status == FileStatus.QUARANTINED, (
        "quarantine display status was clobbered by an unrelated pipeline write"
    )
    assert media_file.pre_quarantine_status == FileStatus.COMPLETED.value, (
        "the pipeline's real verdict must land in pre_quarantine_status so release_file "
        "can restore it -- issue #824's original fix just discarded it, stranding the "
        "file at PROCESSING forever once release ran (see TestPriorStatusRestore in "
        "test_takedown_quarantine.py for the full release round-trip)"
    )
    assert media_file.completed_at is not None, (
        "completed_at must still be stamped -- the retention sweep (#664) already "
        "excludes held rows from its predicate, so withholding it here only strands "
        "the file with no real completion time once it is eventually released"
    )
    assert media_file.is_quarantined is True
    assert media_file.legal_hold is True
    # Everything unrelated to the guard still writes normally -- this is not a
    # blanket "skip the whole function for a held file" guard.
    assert media_file.language == "en"
    # issue #969: the container duration survives here too -- the quarantine guard
    # is unrelated to the duration-provenance fix, and both must hold at once.
    assert media_file.duration == pytest.approx(PROBED_DURATION)


def test_completion_still_completes_a_file_under_legal_hold_but_not_quarantined(
    db_session, media_file
):
    """legal_hold alone (no active quarantine) does NOT block completion. The
    file is not display-QUARANTINED, so there is no display state to protect --
    and unlike a quarantine, a legal-hold-only file has no release path that
    would ever un-stick it, so withholding COMPLETED here would strand it
    permanently."""
    media_file.legal_hold = True
    media_file.completed_at = None
    db_session.commit()

    update_media_file_transcription_status(
        db_session, media_file.id, [_segment(0.0, 5.0, "x")], language="en"
    )

    db_session.refresh(media_file)
    assert media_file.status == FileStatus.COMPLETED, (
        "a legal-hold-only file must still complete -- withholding it here has no "
        "recovery mechanism, unlike a quarantine's release_file restore"
    )
    assert media_file.completed_at is not None
    assert media_file.legal_hold is True, (
        "completing the file must not itself clear the hold -- that stays a "
        "separate, admin-only action"
    )


def test_a_held_files_existing_completion_time_is_never_moved_forward(db_session, media_file):
    """The one real hazard in #824's original rationale: a file that ALREADY
    completed before takedown must not have completed_at pushed forward by a
    re-process while held -- that would extend retention past what the sweep
    already had queued when the hold was applied."""
    import datetime as dt

    old_completed_at = dt.datetime(2020, 1, 1, tzinfo=dt.UTC)
    media_file.status = FileStatus.COMPLETED
    media_file.completed_at = old_completed_at
    media_file.legal_hold = True
    db_session.commit()

    update_media_file_transcription_status(
        db_session, media_file.id, [_segment(0.0, 5.0, "x")], language="en"
    )

    db_session.refresh(media_file)
    assert media_file.completed_at == old_completed_at, (
        "a held file's EXISTING completion time must never move forward -- that "
        "restarts the retention clock the sweep already computed at takedown time"
    )


def test_an_unheld_files_existing_completion_time_still_moves(db_session, media_file):
    """Control for the test above: with no hold in effect, a re-process DOES
    refresh completed_at, proving the guard above is about the hold specifically
    and not a blanket "never touch an existing timestamp" rule."""
    import datetime as dt

    old_completed_at = dt.datetime(2020, 1, 1, tzinfo=dt.UTC)
    media_file.status = FileStatus.COMPLETED
    media_file.completed_at = old_completed_at
    db_session.commit()

    update_media_file_transcription_status(
        db_session, media_file.id, [_segment(0.0, 5.0, "x")], language="en"
    )

    db_session.refresh(media_file)
    assert media_file.completed_at != old_completed_at, (
        "an unheld file's completed_at must refresh on re-process -- only a held "
        "file's existing timestamp is protected"
    )


def test_the_task_status_writer_also_respects_a_takedown(db_session, media_file):
    """The SECOND status writer -- ``file_status.update_media_file_status``,
    reached via ``postprocess.py -> update_task_status ->
    update_media_file_from_task_status`` -- used to write status/completed_at
    completely unconditionally, with no quarantine/legal-hold awareness at all.
    That made the FIRST writer's guard (storage.py, above) vacuous: it would
    decline to write and this function would clobber QUARANTINED with COMPLETED
    moments later, on the very same pipeline run."""
    from app.services.files.file_status import update_media_file_status

    media_file.status = FileStatus.QUARANTINED
    media_file.is_quarantined = True
    media_file.legal_hold = True
    media_file.completed_at = None
    db_session.commit()

    update_media_file_status(db_session, media_file.id, FileStatus.COMPLETED)

    db_session.refresh(media_file)
    assert media_file.status == FileStatus.QUARANTINED, (
        "the second writer clobbered the display status the first writer had just preserved"
    )
    assert media_file.pre_quarantine_status == FileStatus.COMPLETED.value
    assert media_file.completed_at is not None
    assert media_file.is_quarantined is True


def test_the_task_status_writer_is_idempotent_under_a_takedown(db_session, media_file):
    """Calling the second writer twice on a quarantined file must not drift --
    ``pre_quarantine_status`` stays the single recorded verdict and ``status``
    stays QUARANTINED after BOTH calls, not just the first."""
    from app.services.files.file_status import update_media_file_status

    media_file.status = FileStatus.QUARANTINED
    media_file.is_quarantined = True
    media_file.completed_at = None
    db_session.commit()

    update_media_file_status(db_session, media_file.id, FileStatus.COMPLETED)
    update_media_file_status(db_session, media_file.id, FileStatus.COMPLETED)

    db_session.refresh(media_file)
    assert media_file.status == FileStatus.QUARANTINED
    assert media_file.pre_quarantine_status == FileStatus.COMPLETED.value


def test_omitted_provenance_fields_do_not_erase_what_is_already_stored(db_session, media_file):
    """``None`` means "no new information", not "clear the column".

    The cloud-ASR path passes ``diarization_model=None`` when diarization is off; that must
    not blank a value an earlier pass recorded.
    """
    media_file.whisper_model = "large-v3"
    media_file.embedding_mode = "v3"
    media_file.diarization_provider = "native"
    db_session.commit()

    update_media_file_transcription_status(
        db_session,
        media_file.id,
        [_segment(0.0, 5.0, "x")],
        language="en",
        whisper_model=None,
        diarization_model=None,
        diarization_provider=None,
        embedding_mode=None,
    )

    db_session.refresh(media_file)
    assert media_file.whisper_model == "large-v3"
    assert media_file.embedding_mode == "v3"
    assert media_file.diarization_provider == "native", (
        "diarization_provider=None must mean 'no new information', same as the other "
        "provenance columns — never blank a value an earlier pass recorded"
    )
    assert media_file.status == FileStatus.COMPLETED


def test_an_omitted_asr_task_keeps_the_recorded_one_and_an_unknown_one_is_refused(
    db_session, media_file
):
    from sqlalchemy.exc import IntegrityError

    media_file.asr_task = "transcribe"
    db_session.commit()
    update_media_file_transcription_status(
        db_session, media_file.id, [_segment(0.0, 5.0, "x")], language="en"
    )
    db_session.refresh(media_file)
    assert media_file.asr_task == "transcribe"

    media_file.asr_task = "dub"
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_diarization_provider_is_recorded_for_a_pyannote_fallback_run(db_session, media_file):
    """The other resolved value the vocabulary must round-trip (issue #706)."""
    update_media_file_transcription_status(
        db_session,
        media_file.id,
        [_segment(0.0, 5.0, "x")],
        diarization_model="pyannote/speaker-diarization-community-1",
        diarization_provider="pyannote",
    )

    db_session.refresh(media_file)
    assert media_file.diarization_provider == "pyannote"


def test_diarization_disabled_is_recorded_even_though_it_is_falsy(db_session, media_file):
    """``diarization_disabled`` is written unconditionally — ``True`` must survive."""
    update_media_file_transcription_status(
        db_session, media_file.id, [_segment(0.0, 5.0, "x")], diarization_disabled=True
    )

    db_session.refresh(media_file)
    assert media_file.diarization_disabled is True


def test_a_missing_media_file_is_logged_and_skipped_rather_than_raising(db_session, media_file):
    """An id with no row must not blow up the finalize path or touch a sibling row.

    ``update_media_file_transcription_status`` is called inside the GPU worker's critical
    path; an unhandled exception there strands the *other* files in the batch too.
    """
    missing_id = media_file.id + 10_000_000

    update_media_file_transcription_status(db_session, missing_id, [_segment(0.0, 9.0, "x")])

    db_session.refresh(media_file)
    assert media_file.status == FileStatus.PROCESSING, "the real file must be untouched"
    assert media_file.duration == pytest.approx(PROBED_DURATION)
    assert db_session.query(MediaFile).filter(MediaFile.id == missing_id).first() is None


# --------------------------------------------------------------------------------------
# 5. Duration provenance (issue #969, CLOSED) + one remaining characterization test
# --------------------------------------------------------------------------------------


def test_completing_with_no_segments_keeps_the_probed_duration(db_session, media_file):
    """A file that produced no segments must KEEP its probed duration (issue #455).

    It used to write **0.0**: ``duration = segments[-1]["end"] if segments else 0.0``
    unconditionally overwrote the column, so a silent or music-only recording — or a
    provider that returned nothing — lost the real ffprobe duration written by
    ``metadata_extractor.py`` L455 and was then marked COMPLETED. The true length was not
    recoverable from the DB afterwards.

    Not cosmetic downstream: ``recovery_tasks.youtube_metadata_backfill`` matches recovered
    rows to YouTube metadata *by duration*, so a zeroed row could never be matched again,
    and the gallery renders ``formatted_duration`` from this column.
    """
    assert media_file.duration == pytest.approx(PROBED_DURATION), "precondition: ffprobe ran"

    update_media_file_transcription_status(db_session, media_file.id, [])

    db_session.refresh(media_file)
    assert media_file.duration == pytest.approx(PROBED_DURATION), (
        "the probed duration was overwritten for a file with no segments"
    )
    assert media_file.status == FileStatus.COMPLETED
    assert media_file.duration_source is None, (
        "no write happened here at all, so provenance must stay untouched"
    )


def test_container_duration_survives_transcription(db_session, media_file):
    """The container duration must SURVIVE completion (issue #969).

    This is the red-first test for the defect the issue reports.
    ``media_file.duration`` starts at ``PROBED_DURATION`` (3600.0, as ffprobe would have
    set it before transcription runs — see the ``media_file`` fixture). Segments end at
    30.0. Pre-fix, ``update_media_file_transcription_status`` unconditionally overwrote
    the column with ``max(segment.end)`` — the transcript's SPEECH EXTENT, not the
    recording's length — discarding trailing silence, music or applause. Every completed
    row on the live dev DB was found to equal its speech extent exactly, to the
    millisecond: 10 of 10.
    """
    segments = [_segment(0.0, 10.0, "first"), _segment(10.0, 30.0, "second")]

    update_media_file_transcription_status(db_session, media_file.id, segments)

    db_session.refresh(media_file)
    assert media_file.duration == pytest.approx(PROBED_DURATION), (
        "the container duration must not be replaced by the transcript's speech extent"
    )


def test_unprobed_duration_falls_back_to_the_latest_segment_end(db_session, media_file):
    """With no probed duration, the fallback is the LATEST end, not the last element.

    Speech extent is only a last resort since issue #969 (a probed duration always wins);
    when it is used it must still be max(end) (issue #455), and it is recorded WITH its
    provenance rather than passed off as a measurement of the real recording.

    ``segments[-1]["end"]`` assumed the list was sorted by time. Overlap marking and the
    speaker-boundary resegmentation both reorder segments, and the cloud-ASR adapters emit
    provider order — so the last element is not necessarily the one that ends last. When it
    was not, the stored duration was **shorter than the transcript**, and the player could
    not seek to the end of it.
    """
    out_of_order = [
        _segment(0.0, 10.0, "first"),
        _segment(20.0, 30.0, "last to end"),
        _segment(10.0, 20.0, "middle"),
    ]
    media_file.duration = None
    db_session.commit()

    update_media_file_transcription_status(db_session, media_file.id, out_of_order)

    db_session.refresh(media_file)
    assert media_file.duration == pytest.approx(30.0), (
        "duration must be max(end), not the end of whichever segment happens to be last"
    )
    assert media_file.duration_source == "transcript_extent"


def test_zero_duration_is_treated_as_missing(db_session, normal_user):
    """A pre-#455 ``0.0`` artefact is filled from the transcript, same as a NULL.

    ``<= 0`` counts as unset: no real media has zero length, and a row written before
    #455 shipped can still carry the ``0.0`` that bug wrote.
    """
    mf = MediaFile(
        uuid=uuid_module.uuid4(),
        user_id=normal_user.id,
        filename="zero_duration.mp3",
        storage_path=f"user_{normal_user.id}/zero_duration.mp3",
        file_size=4096,
        content_type="audio/mpeg",
        status=FileStatus.PROCESSING,
        duration=0.0,
    )
    db_session.add(mf)
    db_session.commit()
    db_session.refresh(mf)

    update_media_file_transcription_status(db_session, mf.id, [_segment(0.0, 12.5, "x")])

    db_session.refresh(mf)
    assert mf.duration == pytest.approx(12.5)
    assert mf.duration_source == "transcript_extent"


def test_speech_extent_never_lowers_a_container_duration(db_session, media_file):
    """Explicit non-lowering guarantee, distinct intent from the survival test above.

    A short transcript (segments end at 30.0) must never shrink a much longer container
    duration (3600.0) even though both tests would catch the same code path — this one
    exists to pin the guarantee as a design invariant, not an accident of the fixture.
    """
    out_of_order = [
        _segment(0.0, 10.0, "first"),
        _segment(20.0, 30.0, "last to end"),
        _segment(10.0, 20.0, "middle"),
    ]

    update_media_file_transcription_status(db_session, media_file.id, out_of_order)

    db_session.refresh(media_file)
    assert media_file.duration == pytest.approx(PROBED_DURATION)
    assert media_file.duration_source is None, (
        "the container value was never replaced, so no provenance write happened"
    )


def test_unique_speaker_names_are_returned_in_a_stable_order(run_in_clean_process):
    """Byte-identical input must give a byte-identical list, in any process (issue #455).

    This was a CHARACTERIZATION guard pinning the opposite: ``get_unique_speaker_names``
    was ``list(set(...))``, and Python randomises string hashing per process
    (``PYTHONHASHSEED``), so the order changed between worker restarts for byte-identical
    input. That list is written straight into the full-document OpenSearch record
    (``search_indexing_task`` → ``index_transcript``), so **re-indexing an unchanged file
    produced a different document** — the same non-determinism class as issue #433, which
    this repo has shipped once already — and it made any snapshot or diff over the index
    noisy enough to hide a real change.

    Both are now ``sorted``: ``storage.get_unique_speaker_names`` and the sibling
    ``search_indexing_task``'s own ``speaker_names``. The guard fired when that landed,
    exactly as its own instructions said it would, and this is the assertion it asked for.

    Two children with DIFFERENT ``PYTHONHASHSEED`` values are the only way to observe this —
    an in-process test cannot, because the seed is fixed for the life of the interpreter.
    **That is why the defect survived as long as it did.** A single-process comparison
    cannot distinguish "sorted" from "happened to hash the same way this run", which is
    also why the assertion below is equality across two seeds rather than a sortedness
    check on one.
    """
    code = (
        "from app.tasks.transcription.storage import get_unique_speaker_names\n"
        "names = ['SPEAKER_00', 'SPEAKER_01', 'SPEAKER_02', 'SPEAKER_03',"
        " 'Alice', 'Bob', 'Carol', 'Dave']\n"
        "print(get_unique_speaker_names([{'speaker': n} for n in names]))\n"
    )

    first = run_in_clean_process(code, PYTHONHASHSEED="1")
    second = run_in_clean_process(code, PYTHONHASHSEED="4")

    assert first == second, (
        "the same speakers produced different list ORDER under a different hash seed, so "
        "re-indexing an unchanged file writes a different OpenSearch document "
        "(issue #433's class of bug)"
    )
    # `ast.literal_eval`, not `eval` — same parse, and no S307 suppression
    # needed. It is avoidable here, so per this repo's rule it is not taken.
    #
    # Written without the literal directive spelling on purpose: ruff scans the
    # text of EVERY comment for one, so prose describing a suppression parsed as
    # a malformed one and printed ruff's invalid-noqa-directive warning on every
    # run of the whole repo — permanent noise from a comment whose point is that nothing is
    # suppressed here.
    returned = ast.literal_eval(first.strip())

    # Two controls, because the equality above can hold trivially:
    #   - SORTED is the actual property. Two processes could agree on the same WRONG
    #     order, which equality alone would pass.
    #   - the full set really came back. A child that returned 3 of 8 names
    #     deterministically would satisfy both equality and sortedness.
    assert returned == sorted(returned), f"not in sorted order: {returned}"
    assert len(returned) == 8, f"expected all 8 distinct speakers, got {len(returned)}"


# --------------------------------------------------------------------------------------
# 6. The pure helpers
# --------------------------------------------------------------------------------------


def test_full_transcript_joins_segment_text_in_order_with_single_spaces():
    """The string handed to summarization, the LLM chat corpus and the full-doc index."""
    segments = [
        _segment(0.0, 1.0, "Hello"),
        _segment(1.0, 2.0, "there"),
        _segment(2.0, 3.0, "world"),
    ]

    assert generate_full_transcript(segments) == "Hello there world"


def test_full_transcript_of_no_segments_is_the_empty_string():
    assert generate_full_transcript([]) == ""


def test_full_transcript_preserves_text_verbatim_including_inner_punctuation():
    """No stripping or normalisation — the join must not silently rewrite the transcript."""
    segments = [_segment(0.0, 1.0, "  leading"), _segment(1.0, 2.0, "trailing  ")]

    assert generate_full_transcript(segments) == "  leading trailing  "


def test_unique_speaker_names_deduplicates_repeated_labels():
    """Order is asserted separately (and is a known defect); content is asserted here."""
    segments = [
        _segment(0.0, 1.0, "a", speaker="SPEAKER_00"),
        _segment(1.0, 2.0, "b", speaker="SPEAKER_01"),
        _segment(2.0, 3.0, "c", speaker="SPEAKER_00"),
        _segment(3.0, 4.0, "d", speaker="SPEAKER_01"),
    ]

    assert sorted(get_unique_speaker_names(segments)) == ["SPEAKER_00", "SPEAKER_01"]


def test_unique_speaker_names_raises_when_a_segment_has_no_speaker_key():
    """Pins the contract: this helper requires ``process_segments_with_speakers`` output.

    It subscripts ``segment["speaker"]`` rather than using ``.get``. Any future caller that
    passes raw WhisperX segments gets a KeyError, which in
    ``search_indexing_task.py`` is swallowed by the broad ``except`` around the
    full-document index — losing the document silently. Pinned so that a change to ``.get``
    (which would substitute ``None`` into the index instead) is a deliberate one.
    """
    with pytest.raises(KeyError):
        get_unique_speaker_names([_segment(0.0, 1.0, "no speaker here")])
