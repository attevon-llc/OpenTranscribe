"""The engine a live session is bound to is the one nginx can route to.

``/engine/<engine>/v1/live`` is proxied by host name (nginx resolves ``<engine>`` on the compose
network) and the engine checks the token's ``eng`` against its ``live.engine_name``, so the name
must be the engine's host, never ``CapacityResponse.engine_id`` (a per-process uuid).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.fleet import EngineRecord
from app.engine_client.fleet import RegistryUnavailableError
from app.services.live import engine_catalog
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
    (capacity,) = engine_pick.read_live_capacities()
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


def test_streaming_without_room_runs_on_the_offline_whisper_model(monkeypatch) -> None:
    """No room for the streaming model (its slots read 0): captions re-decode on Whisper.

    Whether the operator's default or the user's own choice named streaming, the session runs on
    the offline model the app chose rather than failing or going to Parakeet first.
    """
    capacity = _capacity(monkeypatch, nvidia_streaming=0, parakeet=1, whisper=1)

    assert engine_pick.choose_engine("auto", "nvidia_streaming", capacity, "en") == "whisper"
    assert engine_pick.choose_engine("nvidia_streaming", "auto", capacity, "en") == "whisper"


def test_on_a_parakeet_deployment_streaming_without_room_runs_on_parakeet(monkeypatch) -> None:
    """The chosen offline model is Parakeet: captions re-decode on it, on Whisper when Parakeet
    has no slot or the language is left to be detected (only Whisper detects it)."""
    capacity = _capacity(monkeypatch, nvidia_streaming=0, parakeet=1, whisper=1)
    parakeet_first = ("parakeet", "whisper")

    assert (
        engine_pick.choose_engine("nvidia_streaming", "auto", capacity, "en", parakeet_first)
        == "parakeet"
    )
    assert (
        engine_pick.choose_engine("auto", "nvidia_streaming", capacity, "en", parakeet_first)
        == "parakeet"
    )
    no_parakeet = _capacity(monkeypatch, nvidia_streaming=0, parakeet=0, whisper=1)
    assert (
        engine_pick.choose_engine("nvidia_streaming", "auto", no_parakeet, "en", parakeet_first)
        == "whisper"
    )


def test_streaming_without_room_and_no_whisper_slot_is_no_free_slot(monkeypatch) -> None:
    capacity = _capacity(monkeypatch, nvidia_streaming=0, parakeet=1, whisper=0)

    with pytest.raises(NoFreeSlotError):
        engine_pick.choose_engine("nvidia_streaming", "auto", capacity, "en")
    assert engine_pick.choose_engine("auto", "nvidia_streaming", capacity, "en") == "parakeet"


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


# --- Several engines (one per card): placement reads the fleet registry ---------------------


def _rec(
    name: str, slots: int, kinds: tuple[str, ...] = ("parakeet",), **over: Any
) -> EngineRecord:
    base = EngineRecord(
        engine_id=f"{name}-uuid",
        address=f"http://{name}:8710",
        grpc=f"{name}:8711",
        live_name=name,
        family="cuda-rtx30",
        profile="auto",
        config_sha256="0" * 64,
        ready=True,
        draining=False,
        features=frozenset({"transcribe", *(f"live.{k}" for k in kinds)}),
        loaded_models=frozenset(),
        free_audio_seconds=100.0,
        inflight_audio_seconds=0.0,
        live_slots_free=slots,
    )
    return replace(base, **over)


class _Registry:
    def __init__(self, records=(), *, down: bool = False) -> None:
        self._records = tuple(records)
        self._down = down

    def records(self):
        if self._down:
            raise RegistryUnavailableError("redis down")
        return self._records


@pytest.fixture
def fleet(monkeypatch):
    """Turn the fleet on; ``fleet(records)`` sets what the registry holds."""
    monkeypatch.setenv("OT_ENGINE_FLEET", "true")
    monkeypatch.setenv("OT_ENGINE_URL", "http://ot-engine:8710")

    def set_records(records=(), *, down: bool = False) -> None:
        monkeypatch.setattr(engine_pick, "registry", lambda: _Registry(records, down=down))

    return set_records


def test_a_session_goes_to_the_engine_with_free_live_slots(fleet) -> None:
    fleet([_rec("ot-engine", 0), _rec("ot-engine-b", 2)])
    capacity, kind = engine_pick.place("auto", "auto", "en")
    assert (capacity.engine_id, kind) == ("ot-engine-b", "parakeet")


def test_the_engine_with_the_most_free_slots_wins_then_the_name(fleet) -> None:
    fleet([_rec("ot-engine-c", 1), _rec("ot-engine-b", 3), _rec("ot-engine", 3)])
    assert engine_pick.place("auto", "auto", "en")[0].engine_id == "ot-engine"


def test_a_draining_or_unready_engine_is_never_picked(fleet) -> None:
    fleet(
        [
            _rec("ot-engine", 4, draining=True),
            _rec("ot-engine-b", 4, ready=False),
            _rec("ot-engine-c", 1),
        ]
    )
    assert engine_pick.place("auto", "auto", "en")[0].engine_id == "ot-engine-c"


def test_a_named_kind_goes_to_an_engine_that_offers_it(fleet) -> None:
    fleet([_rec("ot-engine", 4, ("parakeet",)), _rec("ot-engine-b", 1, ("whisper",))])
    capacity, kind = engine_pick.place("whisper", "auto", "en")
    assert (capacity.engine_id, kind) == ("ot-engine-b", "whisper")
    # The token lists what the chosen engine offers, not the fleet's union.
    assert capacity.offered == ("whisper",)


def test_a_kind_offered_only_by_full_engines_is_no_free_slot_not_unoffered(fleet) -> None:
    fleet([_rec("ot-engine", 0, ("whisper",)), _rec("ot-engine-b", 2, ("parakeet",))])
    with pytest.raises(NoFreeSlotError):
        engine_pick.place("whisper", "auto", "en")
    with pytest.raises(EngineNotOfferedError):
        engine_pick.place("nvidia_streaming", "auto", "en")


def test_auto_resolves_among_the_kinds_an_engine_with_a_free_slot_offers(fleet) -> None:
    """The operator's default is full everywhere: ``auto`` takes a kind that has room."""
    fleet([_rec("ot-engine", 0, ("whisper",)), _rec("ot-engine-b", 2, ("parakeet",))])
    capacity, kind = engine_pick.place("auto", "whisper", "en")
    assert (capacity.engine_id, kind) == ("ot-engine-b", "parakeet")


def test_every_engine_full_is_no_free_slot(fleet) -> None:
    fleet([_rec("ot-engine", 0), _rec("ot-engine-b", 0)])
    with pytest.raises(NoFreeSlotError):
        engine_pick.place("auto", "auto", "en")


@pytest.mark.parametrize("down", [True, False])
def test_an_unreadable_or_empty_registry_asks_the_one_engine(fleet, monkeypatch, down) -> None:
    fleet((), down=down)
    monkeypatch.setattr(engine_pick, "get_client", _Engine)
    capacity, kind = engine_pick.place("auto", "auto", "en")
    assert (capacity.engine_id, kind) == ("ot-engine", "parakeet")


def test_the_catalog_counts_free_slots_per_kind_over_the_fleet(fleet) -> None:
    fleet(
        [
            _rec("ot-engine", 2, ("parakeet", "whisper")),
            _rec("ot-engine-b", 3, ("parakeet",)),
            _rec("ot-engine-c", 5, ("whisper",), draining=True),
        ]
    )
    free = {row.engine: row.capacity_free for row in engine_catalog.list_engines()}
    assert free == {"nvidia_streaming": 0, "parakeet": 5, "whisper": 2}


def test_a_token_is_reissued_only_while_the_sessions_engine_is_usable(fleet) -> None:
    fleet([_rec("ot-engine", 0), _rec("ot-engine-b", 1, draining=True)])
    assert engine_pick.capacity_of("ot-engine") is not None
    assert engine_pick.capacity_of("ot-engine-b") is None


def test_without_the_fleet_switch_the_registry_is_never_read(monkeypatch) -> None:
    monkeypatch.delenv("OT_ENGINE_FLEET", raising=False)
    monkeypatch.setenv("OT_ENGINE_URL", "http://ot-engine:8710")
    monkeypatch.setattr(engine_pick, "registry", lambda: pytest.fail("registry read"))
    monkeypatch.setattr(engine_pick, "get_client", _Engine)
    assert engine_pick.place("auto", "auto", "en")[0].engine_id == "ot-engine"


def test_a_fleet_engine_is_placed_on_its_free_slots_of_the_kind(fleet) -> None:
    """An engine whose Parakeet slots are full is not picked for Parakeet by its shared total."""
    fleet(
        [
            _rec(
                "ot-engine",
                3,
                ("parakeet", "whisper"),
                live_slots_free_by_kind={"parakeet": 0, "whisper": 3},
            ),
            _rec("ot-engine-b", 1, ("parakeet",), live_slots_free_by_kind={"parakeet": 1}),
        ]
    )
    capacity, kind = engine_pick.place("parakeet", "auto", "en")
    assert (capacity.engine_id, kind) == ("ot-engine-b", "parakeet")
    free = {row.engine: row.capacity_free for row in engine_catalog.list_engines()}
    assert free == {"nvidia_streaming": 0, "parakeet": 1, "whisper": 3}


def test_a_fleet_places_an_auto_language_session_only_on_a_kind_that_detects_it(fleet) -> None:
    fleet([_rec("ot-engine", 4, ("parakeet",)), _rec("ot-engine-b", 1, ("whisper",))])
    with pytest.raises(EngineNotOfferedError):
        engine_pick.place("parakeet", "auto", "auto")
    capacity, kind = engine_pick.place("whisper", "auto", "auto")
    assert (capacity.engine_id, kind) == ("ot-engine-b", "whisper")


def test_the_selector_lists_the_multilingual_set_only_when_every_streaming_engine_serves_it(
    fleet,
) -> None:
    multi = frozenset({"live.nvidia_streaming", "live.nvidia_streaming.multilingual"})
    english = frozenset({"live.nvidia_streaming"})
    fleet([_rec("ot-engine", 1, features=multi), _rec("ot-engine-b", 1, features=english)])
    rows = {row.engine: row for row in engine_catalog.list_engines()}
    assert rows["nvidia_streaming"].languages == ["en"]
    fleet([_rec("ot-engine", 1, features=multi), _rec("ot-engine-b", 1, features=multi)])
    rows = {row.engine: row for row in engine_catalog.list_engines()}
    assert "de" in rows["nvidia_streaming"].languages


class _BothSetsEngine:
    def capacity_reply(self) -> pb.CapacityResponse:
        return pb.CapacityResponse(
            engine_id="9b2e6c1e-process-uuid",
            live_slots_free=2,
            features=[
                "live.nvidia_streaming",
                "live.nvidia_streaming.multilingual",
                "live.nvidia_streaming.english",
            ],
        )


def test_an_engine_serving_both_streaming_sets_says_so(monkeypatch) -> None:
    monkeypatch.setenv("OT_ENGINE_URL", "http://ot-engine:8710")
    monkeypatch.setattr(engine_pick, "get_client", _BothSetsEngine)

    capacity = engine_pick.read_live_capacity()

    assert (capacity.streaming_english, capacity.streaming_multilingual) == (True, True)
