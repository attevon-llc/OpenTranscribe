"""The retroactive speaker-match completion signal.

The ranked list named an endpoint for this row; the code is the service
``speaker_matching/speaker_match_notify.py`` (no route), so the test pins its contract: nothing is
sent when nothing was applied, and one event goes to the trigger's own user, once, with the counts.
"""

from __future__ import annotations

import pytest

from app.services.speaker_matching import speaker_match_notify as notify


@pytest.fixture
def sent(monkeypatch):
    events: list[tuple[int, str, dict]] = []
    monkeypatch.setattr(
        notify, "send_ws_event", lambda uid, kind, data: events.append((uid, kind, data))
    )
    return events


_TRIGGER = {"user_id": 7, "id": 55, "display_name": "Ada"}


def test_nothing_applied_sends_nothing_even_with_suggestions(sent):
    notify.send_bulk_update_notification(_TRIGGER, auto_applied_count=0, suggested_count=4)

    assert sent == []


def test_an_applied_match_notifies_the_trigger_owner_once_with_the_counts(sent):
    notify.send_bulk_update_notification(_TRIGGER, auto_applied_count=3, suggested_count=2)

    assert len(sent) == 1
    uid, kind, data = sent[0]
    assert (uid, kind) == (7, "speakers_bulk_updated")
    assert data["trigger_speaker_id"] == 55
    assert (data["auto_applied_count"], data["suggested_count"]) == (3, 2)
    assert data["message"] == "Auto-applied 'Ada' to 3 additional speakers"


def test_the_event_goes_to_no_other_user(sent):
    notify.send_bulk_update_notification({**_TRIGGER, "user_id": 99}, 1, 0)

    assert [uid for uid, _k, _d in sent] == [99]
