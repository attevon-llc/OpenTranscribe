"""Drive ``update_single_transcript_segment`` against a stub session, for the segment-edit tests."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any
from typing import cast

import pytest
from sqlalchemy.orm import Session

from app.core.redaction_config import EffectiveRedactionConfig
from app.schemas.transcript import TranscriptSegmentUpdate


class _Session:
    def __init__(self) -> None:
        self.commits = 0

    def commit(self) -> None:
        self.commits += 1

    def refresh(self, *_a: Any, **_k: Any) -> None:
        return None


def put_segment_text(
    monkeypatch: pytest.MonkeyPatch,
    new_text: str,
    cfg: EffectiveRedactionConfig,
    *,
    stored_text: str,
    redactions: list[dict] | None = None,
    words: list[dict] | None = None,
    redetect_seen: list | None = None,
):
    """Run one PUT of ``new_text`` over a segment holding ``stored_text``; return the segment.

    ``redetect_seen`` collects the ``words`` the segment held when re-detection ran.
    """
    from app.api import hold_refusal
    from app.api.endpoints.files import crud
    from app.api.endpoints.files import segment_edit_guard
    from app.services.redaction.service import RedactionService

    media = SimpleNamespace(id=11, uuid=uuid.uuid4(), user_id=5, language="en")
    segment = SimpleNamespace(
        uuid=uuid.uuid4(),
        text=stored_text,
        words=words,
        start_time=0.0,
        end_time=1.0,
        speaker=None,
        redactions=redactions,
        toxicity=None,
    )
    monkeypatch.setattr(crud, "get_media_file_by_uuid", lambda *_a, **_kw: media)
    monkeypatch.setattr(crud, "get_segment_with_speaker", lambda *_a: segment)
    monkeypatch.setattr(hold_refusal, "refuse_if_frozen", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        segment_edit_guard, "_resolve_redaction_for_request", lambda *_a, **_kw: (cfg, set())
    )

    def _redetect(_db: Any, _media: Any, edited: Any) -> str:
        if redetect_seen is not None:
            redetect_seen.append(edited.words)
        return "done"

    monkeypatch.setattr(RedactionService, "redetect_edited_segment", staticmethod(_redetect))
    monkeypatch.setattr(crud, "publish_text_edit_followups", lambda *_a, **_k: None)
    crud.update_single_transcript_segment(
        cast(Session, _Session()),
        str(media.uuid),
        str(segment.uuid),
        TranscriptSegmentUpdate(text=new_text),
        cast(Any, SimpleNamespace(id=5)),
    )
    return segment
