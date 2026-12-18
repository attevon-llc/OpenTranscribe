"""Batch "accept" must not apply a voiceprint suggestion the privacy policy withholds.

The Inbox hides a ``voice_match`` / ``profile_match`` suggestion while voiceprints are off for
the speaker's file (``redact_speaker_rows``), and the UI hides its Accept button. The batch
route read ``speaker.suggested_name`` straight from the row, so a direct API call applied the
withheld, voiceprint-derived name. A suggestion from anything else (a language model, a
metadata hint) is not voice data and is still accepted. No database: the speaker, batch and
privacy view are stand-ins; ``_apply_name`` (the write) is replaced by a recorder.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from typing import cast

import pytest

from app.services.clustering import verification
from app.services.privacy.policy import Decision
from app.services.speakers.speaker_cleanup import SpeakerImpact

pytestmark = pytest.mark.unit


class _View:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled
        self.asked: list[int] = []

    def voiceprints(self, file_id: int) -> Decision:
        self.asked.append(file_id)
        return Decision(enabled=self.enabled)


def _run(source: str, voiceprints_on: bool, monkeypatch) -> tuple[verification._Batch, list[str]]:
    applied: list[str] = []
    monkeypatch.setattr(
        verification, "_apply_name", lambda _s, _b, _sp, _u, name, _i: applied.append(name)
    )
    monkeypatch.setattr(
        verification, "canonical_speaker_label_for_row", lambda _sp, _view: "SPEAKER_00"
    )
    batch = verification._Batch(
        user_id=1,
        action="accept",
        profile=None,
        display_name=None,
        override_unassignment=False,
        speaker_count=1,
        refused_names={},
        touched=SpeakerImpact(),
    )
    speaker = SimpleNamespace(
        id=7, media_file_id=42, suggested_name="Alice", suggestion_source=source
    )
    service = SimpleNamespace(_privacy=_View(voiceprints_on))
    verification._verify_speaker(cast(Any, service), batch, "uuid-7", cast(Any, speaker))
    return batch, applied


@pytest.mark.parametrize("source", ["voice_match", "profile_match"])
def test_a_withheld_voiceprint_suggestion_is_not_applied(source, monkeypatch) -> None:
    batch, applied = _run(source, voiceprints_on=False, monkeypatch=monkeypatch)
    assert applied == []
    assert batch.failed == 1
    assert batch.updated == 0
    assert "uuid-7" in batch.errors[0]


def test_control_the_same_suggestion_is_applied_while_voiceprints_are_on(monkeypatch) -> None:
    batch, applied = _run("voice_match", voiceprints_on=True, monkeypatch=monkeypatch)
    assert applied == ["Alice"]
    assert batch.failed == 0


def test_a_non_voice_suggestion_is_applied_with_voiceprints_off(monkeypatch) -> None:
    batch, applied = _run("llm_analysis", voiceprints_on=False, monkeypatch=monkeypatch)
    assert applied == ["Alice"]
    assert batch.failed == 0
