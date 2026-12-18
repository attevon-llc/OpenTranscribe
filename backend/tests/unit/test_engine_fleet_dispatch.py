"""Routing across several engines: the registry records, the dispatcher's order, and the client.

The registry is a fake Redis; the engines are in-process fake gRPC engines (``_engine_fakes``),
so the client's routing runs over real channels.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from dataclasses import field
from typing import Any
from typing import NoReturn

import grpc
import pytest
import redis

from app.engine_client import affinity
from app.engine_client import client as engine_client
from app.engine_client import dispatch
from app.engine_client import fleet
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.errors import EngineBusyError
from app.engine_client.errors import EngineFeatureMissingError
from app.engine_client.errors import EngineUnavailableError
from tests.unit.support._engine_fakes import FEATURES
from tests.unit.support._engine_fakes import FakeEngine
from tests.unit.support._engine_fakes import serve

pytestmark = pytest.mark.unit


def record(engine_id: str, grpc: str, **over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "version": 2,
        "engine_id": engine_id,
        "address": f"http://{grpc.split(':')[0]}:8710",
        "grpc": grpc,
        "live_name": "ot-engine",
        "family": "cuda-rtx30",
        "profile": "rtx3080ti-12g",
        "config_sha256": "0" * 64,
        "engine_version": "0.8.0",
        "ready": True,
        "draining": False,
        "features": list(FEATURES),
        "loaded_models": ["whisper-large-v3-turbo"],
        "free_audio_seconds": 1000.0,
        "inflight_audio_seconds": 0.0,
        "queue_depth": {"interactive": 0, "bulk": 0, "backfill": 0},
        "live_slots_free": 2,
        "heartbeat_unix_ms": 1,
        "ttl_s": 15,
    }
    data.update(over)
    return data


class FakeRedis:
    """``scan_iter`` and ``mget`` over a dict, counting calls; ``down`` raises like a lost Redis."""

    def __init__(self, records: list[dict[str, Any]] | None = None) -> None:
        self.data: dict[str, bytes | None] = {}
        self.scans = 0
        self.down = False
        for r in records or []:
            self.put(r)

    def put(self, r: dict[str, Any]) -> None:
        self.data[f"engine:{r['engine_id']}"] = json.dumps(r).encode()

    def scan_iter(self, match: str, count: int) -> Iterator[str]:
        if self.down:
            raise redis.ConnectionError("down")
        self.scans += 1
        prefix = match.rstrip("*")
        yield from (k for k in list(self.data) if k.startswith(prefix))

    def mget(self, keys: list[str]) -> list[bytes | None]:
        return [self.data.get(k) for k in keys]


def records_of(*rows: dict[str, Any]) -> list[fleet.EngineRecord]:
    parsed = [fleet.parse_record(json.dumps(r)) for r in rows]
    assert all(p is not None for p in parsed)
    return [p for p in parsed if p is not None]


# --- records -----------------------------------------------------------------------------------


def test_a_record_of_another_version_or_malformed_is_skipped() -> None:
    assert fleet.parse_record(json.dumps(record("a", "a:1", version=1))) is None
    assert fleet.parse_record(b"{not json") is None
    broken = record("a", "a:1")
    del broken["grpc"]
    assert fleet.parse_record(json.dumps(broken)) is None
    assert fleet.parse_record(json.dumps(record("a", "a:1"))) is not None


def test_the_registry_keeps_the_newest_record_per_engine_and_skips_expired_keys() -> None:
    fake = FakeRedis(
        [
            record("old", "ot-engine-b:8711", heartbeat_unix_ms=10),
            record("new", "ot-engine-b:8711", heartbeat_unix_ms=20),
            record("a", "ot-engine:8711"),
        ]
    )
    fake.data["engine:gone"] = None  # expired between SCAN and MGET
    got = fleet.read_registry(fake)
    assert [(r.engine_id, r.grpc) for r in got] == [
        ("a", "ot-engine:8711"),
        ("new", "ot-engine-b:8711"),
    ]


def test_the_registry_is_read_once_per_snapshot_and_a_failure_is_not_cached() -> None:
    fake = FakeRedis([record("a", "a:1")])
    now = [0.0]
    view = fleet.Registry(lambda: fake, clock=lambda: now[0], ttl_s=2.0)
    view.records()
    view.records()
    assert fake.scans == 1
    now[0] = 2.5
    fake.down = True
    with pytest.raises(fleet.RegistryUnavailableError):
        view.records()
    fake.down = False
    assert [r.engine_id for r in view.records()] == ["a"]


# --- order -------------------------------------------------------------------------------------


def test_draining_not_ready_and_capability_mismatches_are_never_candidates() -> None:
    rows = records_of(
        record("draining", "d:1", draining=True, free_audio_seconds=9999.0),
        record("cold", "c:1", ready=False, free_audio_seconds=9999.0),
        record("no-asr", "n:1", features=["admin.capacity", "jobs.diarize"]),
        record("other-model", "o:1", loaded_models=["parakeet-tdt-0.6b-v3"]),
        record("fit", "f:1"),
    )
    got = dispatch.order(rows, features=["jobs.asr"], model="whisper-large-v3-turbo")
    assert [r.engine_id for r in got] == ["fit"]


def test_candidates_are_ordered_by_free_audio_then_queue_then_id() -> None:
    rows = records_of(
        record("c", "c:1", free_audio_seconds=500.0),
        record("b", "b:1", free_audio_seconds=900.0, queue_depth={"bulk": 3}),
        record("a", "a:1", free_audio_seconds=900.0, queue_depth={"bulk": 3}),
        record("z", "z:1", free_audio_seconds=900.0, queue_depth={"bulk": 1}),
    )
    assert [r.engine_id for r in dispatch.order(rows)] == ["z", "a", "b", "c"]


def test_a_refused_engine_goes_last_until_its_retry_delay_passes() -> None:
    fake = FakeRedis(
        [record("a", "a:1", free_audio_seconds=900.0), record("b", "b:1", free_audio_seconds=100.0)]
    )
    now = [0.0]
    d = dispatch.Dispatcher(lambda: fleet.Registry(lambda: fake), clock=lambda: now[0])
    assert d.pick_target() == "a:1"
    d.penalize("a:1", 5.0)
    assert [r.grpc for r in d.candidates()] == ["b:1", "a:1"]
    now[0] = 5.1
    assert d.pick_target() == "a:1"


def test_a_refused_engine_is_still_used_when_it_is_the_only_one() -> None:
    fake = FakeRedis([record("a", "a:1")])
    d = dispatch.Dispatcher(lambda: fleet.Registry(lambda: fake), clock=lambda: 0.0)
    d.penalize("a:1", None)
    assert d.pick_target() == "a:1"


def test_no_candidate_or_an_unreadable_registry_falls_back_to_the_configured_engine() -> None:
    fake = FakeRedis([record("d", "d:1", draining=True)])
    d = dispatch.Dispatcher(lambda: fleet.Registry(lambda: fake))
    assert d.pick_target() is None
    fake.down = True
    d = dispatch.Dispatcher(lambda: fleet.Registry(lambda: fake))
    assert d.pick_target() is None
    with pytest.raises(fleet.RegistryUnavailableError):
        d.all_targets()


# --- the client --------------------------------------------------------------------------------


@dataclass
class Fleet:
    """Fake engines in a fake registry; calling it starts one more and returns its target."""

    redis: FakeRedis
    jobs: dict[str, str]
    servers: list[Any] = field(default_factory=list)

    def __call__(self, engine_id: str, engine: FakeEngine, **over: Any) -> str:
        server, target = serve(engine)
        self.servers.append(server)
        self.redis.put(record(engine_id, target, **over))
        return target


@pytest.fixture
def fleet_of(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Iterator[Fleet]:
    """Starts fake engines, registers them in a fake registry and turns the fleet on."""
    secret = tmp_path / "secret"
    secret.write_text("s3cret-value-0123456789")
    monkeypatch.setenv("OT_ENGINE_INTERNAL_SECRET_FILE", str(secret))
    monkeypatch.setenv("OT_ENGINE_FLEET", "true")
    monkeypatch.setenv("OT_ENGINE_URL", "http://127.0.0.1:1")
    fake = FakeRedis()
    view = fleet.Registry(lambda: fake, ttl_s=0.0)
    monkeypatch.setattr(engine_client, "_dispatcher", dispatch.Dispatcher(lambda: view))
    monkeypatch.setattr(engine_client, "_clients", None)
    jobs: dict[str, str] = {}
    monkeypatch.setattr(
        affinity, "remember", lambda job_id, target: jobs.__setitem__(job_id, target)
    )
    monkeypatch.setattr(affinity, "holder", lambda job_id: jobs.get(job_id))
    started = Fleet(redis=fake, jobs=jobs)
    yield started
    for server in started.servers:
        server.stop(0)
    monkeypatch.setattr(engine_client, "_clients", None)


def test_without_the_fleet_switch_the_registry_is_never_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OT_ENGINE_FLEET", raising=False)
    monkeypatch.setenv("OT_ENGINE_URL", "http://ot-engine:8710")

    def unreachable() -> fleet.Registry:
        raise AssertionError("the single-engine default read the fleet registry")

    monkeypatch.setattr(engine_client, "_dispatcher", dispatch.Dispatcher(unreachable))
    monkeypatch.setattr(engine_client, "_clients", None)
    assert engine_client.get_client().target == "ot-engine:8711"
    monkeypatch.setattr(engine_client, "_clients", None)


def test_get_client_picks_the_engine_with_the_most_free_audio(fleet_of: Fleet) -> None:
    fleet_of("a", FakeEngine(), free_audio_seconds=100.0)
    best = fleet_of("b", FakeEngine(), free_audio_seconds=900.0)
    assert engine_client.get_client().target == best


def test_get_client_falls_back_to_the_configured_engine_when_none_is_registered(
    fleet_of: Fleet,
) -> None:
    assert engine_client.get_client().target == "127.0.0.1:8711"


def test_a_call_an_engine_cannot_serve_goes_to_an_engine_that_can(fleet_of: Fleet) -> None:
    lean = FakeEngine()
    lean.features = [f for f in FEATURES if f != "media.align"]
    full = FakeEngine()
    lean_target = fleet_of("lean", lean, free_audio_seconds=900.0, features=lean.features)
    fleet_of("full", full, free_audio_seconds=100.0)
    first = engine_client.get_client()
    assert first.target == lean_target
    first.align(pb.AlignRequest(text="hello", language="en"), timeout_s=5)
    assert len(full.align_requests) == 1
    assert lean.align_requests == []


def test_no_engine_serving_the_call_sends_nothing(fleet_of: Fleet) -> None:
    lean = FakeEngine()
    lean.features = [f for f in FEATURES if f != "media.align"]
    fleet_of("lean", lean, features=lean.features)
    with pytest.raises(EngineFeatureMissingError):
        engine_client.get_client().align(pb.AlignRequest(text="hello", language="en"), timeout_s=5)
    assert lean.align_requests == []


def test_a_reattach_and_a_cancel_go_to_the_engine_holding_the_job(fleet_of: Fleet) -> None:
    first, second = FakeEngine(), FakeEngine()
    first_target = fleet_of("first", first, free_audio_seconds=900.0)
    fleet_of("second", second, free_audio_seconds=100.0)
    list(engine_client.get_client().submit(pb.SubmitRequest(job_id="j1"), timeout_s=5))
    assert fleet_of.jobs == {"j1": first_target}
    # The first engine fills up: new work goes to the second, the job's calls do not.
    fleet_of.redis.put(record("first", first_target, free_audio_seconds=0.0))
    other = engine_client.get_client()
    assert other.target != first_target
    list(other.submit(pb.SubmitRequest(job_id="j1"), timeout_s=5))
    assert other.cancel("j1") is True
    assert [r.job_id for r in first.requests] == ["j1", "j1"]
    assert first.cancelled == ["j1"]
    assert second.requests == [] and second.cancelled == []


def test_a_job_whose_engine_left_the_registry_runs_where_the_call_is(fleet_of: Fleet) -> None:
    only = FakeEngine()
    fleet_of("only", only)
    fleet_of.jobs["j9"] = "127.0.0.1:2"  # an engine that is no longer registered
    list(engine_client.get_client().submit(pb.SubmitRequest(job_id="j9"), timeout_s=5))
    assert [r.job_id for r in only.requests] == ["j9"]


def test_erasure_reaches_every_engine_draining_included_and_sums_the_counts(
    fleet_of: Fleet,
) -> None:
    a, b = FakeEngine(), FakeEngine()
    fleet_of("a", a)
    fleet_of("b", b, draining=True)
    reply = engine_client.get_client().erase_file_state("file-1")
    assert a.forgotten == ["file-1"] and b.forgotten == ["file-1"]
    assert reply.results_dropped == 2


def test_erasure_fails_when_the_registry_cannot_be_read(fleet_of: Fleet) -> None:
    a = FakeEngine()
    fleet_of("a", a)
    client = engine_client.get_client()
    fleet_of.redis.down = True
    with pytest.raises(EngineUnavailableError):
        client.erase_file_state("file-1")
    assert a.forgotten == []


def test_a_refusal_passes_the_engine_over_for_the_next_call(fleet_of: Fleet) -> None:
    busy = FakeEngine()

    def refuse(request: Any, context: Any) -> NoReturn:
        context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "queue full")
        raise AssertionError("abort returned")

    busy.embed_script = refuse
    busy_target = fleet_of("busy", busy, free_audio_seconds=900.0)
    spare_target = fleet_of("spare", FakeEngine(), free_audio_seconds=100.0)
    first = engine_client.get_client()
    assert first.target == busy_target
    with pytest.raises(EngineBusyError, match="queue full"):
        first.embed(pb.EmbedRequest(), timeout_s=5)
    assert engine_client.get_client().target == spare_target


def test_merge_forget_sums_every_count() -> None:
    merged = fleet.merge_forget(
        [
            pb.ForgetResponse(results_dropped=1, spool_files_removed=2),
            pb.ForgetResponse(results_dropped=3, journal_entries_dropped=4),
        ]
    )
    assert (merged.results_dropped, merged.journal_entries_dropped, merged.spool_files_removed) == (
        4,
        4,
        2,
    )
