"""The engine a live session is bound to is the one nginx can route to.

``/engine/<engine>/v1/live`` is proxied by host name (nginx resolves ``<engine>`` on the compose
network) and the engine checks the token's ``eng`` against its ``live.engine_name``, so the name
must be the engine's host, never ``CapacityResponse.engine_id`` (a per-process uuid).
"""

from __future__ import annotations

import pytest

from app.engine_client._gen import engine_pb2 as pb
from app.services.live import engine_pick
from app.services.live.errors import EngineNotOfferedError
from app.services.live.errors import NoFreeSlotError

pytestmark = pytest.mark.unit


class _Engine:
    def capacity_reply(self) -> pb.CapacityResponse:
        return pb.CapacityResponse(
            engine_id="9b2e6c1e-process-uuid", live_slots_free=1, features=["live.parakeet"]
        )


@pytest.mark.parametrize(
    ("url", "name"),
    [("http://ot-engine:8710", "ot-engine"), ("http://engine-gpu1:8710", "engine-gpu1")],
)
def test_the_session_is_bound_to_the_engines_host_name(monkeypatch, url: str, name: str) -> None:
    monkeypatch.setenv("OT_ENGINE_URL", url)
    monkeypatch.setattr(engine_pick, "get_client", _Engine)
    capacity = engine_pick.read_live_capacity()
    assert capacity.engine_id == name
    assert capacity.offered == ("parakeet",)


class _Counted:
    def __init__(self, **free: int) -> None:
        self.reply = pb.CapacityResponse(
            live_slots_free=sum(free.values()),
            features=[f"live.{kind}" for kind in free],
            live_slots_free_by_kind=free,
        )

    def capacity_reply(self) -> pb.CapacityResponse:
        return self.reply


def _capacity(monkeypatch, **free: int) -> engine_pick.LiveCapacity:
    monkeypatch.setenv("OT_ENGINE_URL", "http://ot-engine:8710")
    monkeypatch.setattr(engine_pick, "get_client", lambda: _Counted(**free))
    return engine_pick.read_live_capacity()


def test_each_kind_is_admitted_on_its_own_free_slots(monkeypatch) -> None:
    """Two Parakeet sessions fill Parakeet; the shared total (1 here) must not offer a third."""
    capacity = _capacity(monkeypatch, parakeet=0, whisper=1)

    assert capacity.free("parakeet") == 0
    with pytest.raises(NoFreeSlotError):
        engine_pick.choose_engine("parakeet", "auto", capacity, "en")
    assert engine_pick.choose_engine("whisper", "auto", capacity, "en") == "whisper"


def test_auto_skips_a_full_kind_even_when_it_is_the_operator_default(monkeypatch) -> None:
    capacity = _capacity(monkeypatch, parakeet=0, whisper=1)

    assert engine_pick.choose_engine("auto", "parakeet", capacity, "en") == "whisper"


def test_every_kind_full_is_no_free_slot_for_auto(monkeypatch) -> None:
    capacity = _capacity(monkeypatch, parakeet=0, whisper=0)

    with pytest.raises(NoFreeSlotError):
        engine_pick.choose_engine("auto", "auto", capacity, "en")


def test_an_engine_without_per_kind_counts_is_admitted_on_the_shared_total(monkeypatch) -> None:
    monkeypatch.setenv("OT_ENGINE_URL", "http://ot-engine:8710")
    monkeypatch.setattr(engine_pick, "get_client", _Engine)

    capacity = engine_pick.read_live_capacity()

    assert capacity.free("parakeet") == 1
    assert engine_pick.choose_engine("parakeet", "auto", capacity, "en") == "parakeet"


def test_a_named_engine_that_cannot_detect_the_language_is_refused_for_auto(monkeypatch) -> None:
    capacity = _capacity(monkeypatch, parakeet=2, whisper=1)

    with pytest.raises(EngineNotOfferedError):
        engine_pick.choose_engine("parakeet", "auto", capacity, "auto")
    assert engine_pick.choose_engine("whisper", "auto", capacity, "auto") == "whisper"


class _MultilingualEngine:
    def capacity_reply(self) -> pb.CapacityResponse:
        return pb.CapacityResponse(
            engine_id="9b2e6c1e-process-uuid",
            live_slots_free=2,
            features=["live.nvidia_streaming", "live.nvidia_streaming.multilingual"],
        )


def test_the_multilingual_streaming_feature_is_read_but_is_not_an_engine_kind(monkeypatch) -> None:
    monkeypatch.setattr(engine_pick, "get_client", _MultilingualEngine)
    capacity = engine_pick.read_live_capacity()
    assert capacity.offered == ("nvidia_streaming",)
    assert capacity.streaming_multilingual is True
    monkeypatch.setattr(engine_pick, "get_client", _Engine)
    assert engine_pick.read_live_capacity().streaming_multilingual is False
