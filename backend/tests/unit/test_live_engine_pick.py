"""The engine a live session is bound to is the one nginx can route to.

``/engine/<engine>/v1/live`` is proxied by host name (nginx resolves ``<engine>`` on the compose
network) and the engine checks the token's ``eng`` against its ``live.engine_name``, so the name
must be the engine's host, never ``CapacityResponse.engine_id`` (a per-process uuid).
"""

from __future__ import annotations

import pytest

from app.engine_client._gen import engine_pb2 as pb
from app.services.live import engine_pick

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
