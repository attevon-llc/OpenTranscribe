"""The gates a transcript passes before it enters an export archive (#796 acceptance, #1132).

Each gate is asserted by what leaves, not that a function ran: an export-locked policy masks even
though no reveal is ever asked for, a scan that has not finished withholds the transcript, an
unreadable policy withholds it (fail closed, never raw), another member's comment stays out, and a
file that is not completed has no transcript. Held files are exported (a hold freezes changes, not
reading), so nothing here refuses on a hold.
"""

from __future__ import annotations

import json
from typing import cast

import pytest
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.core.redaction_config import EffectiveRedactionConfig
from app.models.comment import Comment
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.transcript_segment import TranscriptSegment
from app.models.user import User
from app.services.privacy.export import collect

pytestmark = pytest.mark.unit

TARGET = collect.ExportTarget(user_id=1, user_uuid="u", scope="account")


class _Resolver:
    def __init__(self, cfg=None, error: bool = False):
        self._cfg, self._error = cfg, error

    def for_organization(self, db, organization_id):
        if self._error:
            raise collect.RedactionUnavailableError
        return self._cfg


def _file(**over) -> MediaFile:
    base = {
        "id": 5,
        "uuid": "0192f3a1-0000-7000-8000-0000000000cc",
        "user_id": 1,
        "filename": "a.mp3",
        "status": FileStatus.COMPLETED,
        "redaction_status": "done",
        "summary_data": None,
        "duration": 3.0,
        "language": "en",
        "organization_id": None,
    }
    return MediaFile(**{**base, **over})


@pytest.fixture(autouse=True)
def _rows(monkeypatch):
    mine = Comment(timestamp=1.0, text="mine", user_id=1)
    mine.user = User(full_name="Me")
    theirs = Comment(timestamp=2.0, text="not mine", user_id=2)
    theirs.user = User(full_name="Other")
    monkeypatch.setattr(
        collect,
        "list_ordered_segments",
        lambda db, fid: [
            TranscriptSegment(start_time=0.0, end_time=1.0, text="damn it all", speaker_id=None)
        ],
    )
    monkeypatch.setattr(collect, "list_file_speakers", lambda db, fid: [Speaker(id=1, name="S")])
    monkeypatch.setattr(collect, "list_comments_by_time", lambda db, fid: [mine, theirs])


def _run(media, resolver):
    return collect._transcript(
        cast(Session, None), media, TARGET, cast(collect.RedactionResolver, resolver)
    )


def test_an_unrestricted_policy_exports_the_transcript_and_only_the_persons_own_comments():
    content, exclusion, masked = _run(_file(), _Resolver(EffectiveRedactionConfig(enabled=False)))

    assert exclusion is None and masked is False
    document = json.loads(content or "")
    assert document["segments"][0]["text"] == "damn it all"
    assert [c["text"] for c in document["comments"]] == ["mine"]


def test_a_scan_that_has_not_finished_withholds_the_transcript_and_says_why():
    cfg = EffectiveRedactionConfig(enabled=True, enabled_categories={"profanity"})
    content, exclusion, _ = _run(_file(redaction_status="pending"), _Resolver(cfg))

    assert content is None
    assert exclusion is not None
    assert (exclusion.kind, exclusion.reason) == ("transcript", "redaction_pending")


def test_an_unreadable_policy_withholds_the_transcript_never_exports_it_raw():
    content, exclusion, _ = _run(_file(), _Resolver(error=True))

    assert content is None
    assert exclusion is not None and exclusion.reason == "redaction_unavailable"


@pytest.mark.parametrize("export_locked", [True, False])
def test_the_export_masks_under_the_persons_policy_and_never_reveals(monkeypatch, export_locked):
    cfg = EffectiveRedactionConfig(
        enabled=True,
        enabled_categories={"profanity"},
        detectors={"wordlist"},
        export_locked=export_locked,
    )
    media = _file()
    segment = TranscriptSegment(
        start_time=0.0,
        end_time=1.0,
        text="damn it all",
        speaker_id=None,
        redactions=[
            {
                "char_start": 0,
                "char_end": 4,
                "category": "profanity",
                "entity_type": "PROFANITY",
                "detector": "wordlist",
                "confidence": 1.0,
            }
        ],
    )
    monkeypatch.setattr(collect, "list_ordered_segments", lambda db, fid: [segment])

    content, exclusion, masked = _run(media, _Resolver(cfg))

    assert exclusion is None and masked is True
    assert "damn" not in (content or "")


def test_a_file_that_is_not_completed_has_no_transcript_and_is_not_an_exclusion():
    content, exclusion, masked = _run(
        _file(status=FileStatus.PROCESSING), _Resolver(EffectiveRedactionConfig(enabled=False))
    )
    assert (content, exclusion, masked) == (None, None, False)


# --- chat answers in the subject-access export (issue #1213) ---------------------------------


def _conversation_export(monkeypatch, *, state, hidden_ids):
    from datetime import UTC
    from datetime import datetime
    from types import SimpleNamespace

    message = SimpleNamespace(
        id=31,
        uuid="0192f3a1-0000-7000-8000-0000000000dd",
        role="assistant",
        content="The board approved the budget.",
        source_state=state,
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    conversation = SimpleNamespace(
        id=4,
        uuid="0192f3a1-0000-7000-8000-0000000000ee",
        title="t",
        created_at=None,
        last_message_at=None,
    )
    monkeypatch.setattr(collect.q, "messages_by_conversation", lambda db, ids: {4: [message]})
    seen: list[list[int]] = []

    def hidden(db, message_ids):
        seen.append(list(message_ids))
        return set(hidden_ids)

    monkeypatch.setattr(collect, "quarantined_source_message_ids", hidden)
    (entry,) = collect.conversation_entries(cast(Session, None), [conversation])
    assert seen == [[31]], "one quarantine query for the page"
    return entry.messages[0]


def test_an_answer_under_takedown_exports_empty_and_withdrawn(monkeypatch):
    message = _conversation_export(monkeypatch, state=None, hidden_ids={31})

    assert (message.content, message.source_state) == ("", "withdrawn")


def test_a_withdrawn_answer_exports_empty_even_if_text_survived(monkeypatch):
    message = _conversation_export(monkeypatch, state="withdrawn", hidden_ids=set())

    assert (message.content, message.source_state) == ("", "withdrawn")


def test_a_normal_answer_exports_its_text(monkeypatch):
    message = _conversation_export(monkeypatch, state=None, hidden_ids=set())

    assert (message.content, message.source_state) == ("The board approved the budget.", None)


def test_an_answer_whose_source_was_deleted_keeps_its_text_and_says_so(monkeypatch):
    message = _conversation_export(monkeypatch, state="source_deleted", hidden_ids=set())

    assert (message.content, message.source_state) == (
        "The board approved the budget.",
        "source_deleted",
    )
