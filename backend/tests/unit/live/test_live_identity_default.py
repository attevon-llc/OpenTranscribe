"""How a live voice match is displayed by default (issue #69, H-2 of the live plan).

Until a measured HIGH-band precision says otherwise, a live voice match is a suggestion, never a
name. No database: the setting read is replaced by what a fresh install would return.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import cast

import pytest

import app.core.constants.live as live_constants
from app.services.live import claims_policy

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.unit

#: The setting read is replaced, so no session is ever used.
NO_DB = cast("Session", None)


def _setting_is(monkeypatch, stored: str | None) -> None:
    """``get_setting`` answers ``stored``, or the caller's default when nothing is stored."""
    monkeypatch.setattr(
        claims_policy,
        "get_setting",
        lambda _db, _key, default=None: default if stored is None else stored,
    )


def test_a_fresh_install_shows_a_live_match_as_a_suggestion(monkeypatch):
    _setting_is(monkeypatch, None)

    assert claims_policy.identity_display_claim(NO_DB, voiceprints=True) == "suggestion_only"


def test_the_default_setting_value_is_suggestion_only():
    assert live_constants.DEFAULT_LIVE_IDENTITY_DISPLAY == "suggestion_only"


def test_raising_the_setting_shows_the_name_unconfirmed(monkeypatch):
    _setting_is(monkeypatch, "follow_batch")

    assert claims_policy.identity_display_claim(NO_DB, voiceprints=True) == "name_unconfirmed"


def test_raising_the_setting_never_outranks_a_batch_that_would_not_match(monkeypatch):
    _setting_is(monkeypatch, "follow_batch")

    assert claims_policy.identity_display_claim(NO_DB, voiceprints=False) == "suggestion_only"


def test_an_unknown_stored_value_is_a_suggestion(monkeypatch):
    _setting_is(monkeypatch, "name_confirmed")

    assert claims_policy.identity_display_claim(NO_DB, voiceprints=True) == "suggestion_only"
