"""The model library's NVIDIA streaming rows: the licence of each model, whether it is accepted,
and which model the engine serves live sessions on, read from what the engines advertise (a fake
engine here: ``engine_pick.read_live_capacities`` replaced)."""

from __future__ import annotations

import pytest

from app.services.live import engine_pick
from app.services.live.engine_catalog import NEMOTRON_35_STREAMING_LANGUAGES
from app.services.live.engine_pick import LiveCapacity
from app.services.live.errors import NoFreeSlotError
from app.services.local_models import live_streaming_catalog as catalog
from app.services.local_models import streaming_models

pytestmark = pytest.mark.unit

EN, MULTI = (m.id for m in catalog.STREAMING_MODELS)


def _engines(monkeypatch, *engines: LiveCapacity) -> None:
    monkeypatch.setattr(engine_pick, "read_live_capacities", lambda: engines)


def _engine(*kinds: str, multilingual: bool = False) -> LiveCapacity:
    return LiveCapacity("e", 4, kinds, streaming_multilingual=multilingual)


def _serving(rows) -> dict[str, bool | None]:
    return {r.id: r.serving for r in rows}


def test_rows_show_each_licence_and_its_version(monkeypatch):
    _engines(monkeypatch, _engine("parakeet", "whisper"))
    rows = streaming_models.entries({EN: True, MULTI: False}, {})
    assert [r.id for r in rows] == [EN, MULTI]
    en, multi = rows
    assert (en.licence_name, en.licence_accepted, en.language_count) == (
        "NVIDIA Open Model License",
        True,
        1,
    )
    assert (multi.licence_id, multi.licence_accepted) == ("openmdw-1.1", False)
    assert multi.language_count == len(NEMOTRON_35_STREAMING_LANGUAGES)
    for row, model in zip(rows, catalog.STREAMING_MODELS, strict=True):
        assert row.licence_acceptance_required
        assert row.licence_version == model.licence_sha256
        assert row.licence_url == model.licence_url


def test_no_engine_offering_streaming_serves_neither(monkeypatch):
    _engines(monkeypatch, _engine("parakeet", "whisper"))
    assert _serving(streaming_models.entries({}, {})) == {EN: False, MULTI: False}


def test_the_english_set_installed_is_the_one_served(monkeypatch):
    _engines(monkeypatch, _engine("nvidia_streaming", "parakeet"))
    assert _serving(streaming_models.entries({}, {})) == {EN: True, MULTI: False}


def test_the_multilingual_set_installed_is_the_one_served(monkeypatch):
    _engines(monkeypatch, _engine("nvidia_streaming", multilingual=True))
    assert _serving(streaming_models.entries({}, {})) == {EN: False, MULTI: True}


def test_a_fleet_can_serve_both(monkeypatch):
    _engines(
        monkeypatch,
        _engine("nvidia_streaming"),
        _engine("nvidia_streaming", multilingual=True),
    )
    assert _serving(streaming_models.entries({}, {})) == {EN: True, MULTI: True}


def test_an_engine_that_cannot_be_asked_reads_as_unknown_not_as_off(monkeypatch):
    def unreachable():
        raise NoFreeSlotError("the engine cannot be asked")

    monkeypatch.setattr(engine_pick, "read_live_capacities", unreachable)
    assert _serving(streaming_models.entries({}, {})) == {EN: None, MULTI: None}


def test_both_sets_installed_are_both_served(monkeypatch):
    """English by default, the multilingual model for the other languages: both rows serve."""
    _engines(
        monkeypatch,
        LiveCapacity(
            "e", 4, ("nvidia_streaming",), streaming_multilingual=True, streaming_english=True
        ),
    )
    assert _serving(streaming_models.entries({}, {})) == {EN: True, MULTI: True}
