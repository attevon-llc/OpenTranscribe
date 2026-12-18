"""The engine's per-file state is a store of the erasure receipt, counted from the engine itself.

``JobsService.Forget`` removes what the engine holds for a file and ``Holdings`` reports it
without removing anything, so the receipt can count before the purge and after it: the difference
is what the engine forgot, and a count above zero afterwards is a residual the receipt reports.
"""

from __future__ import annotations

import pytest

from app.engine_client import client as engine_client
from app.engine_client import errors
from app.engine_client._gen import engine_pb2 as pb
from app.services.erasure_receipt import stores_engine
from app.services.erasure_receipt.inventory import STORES
from app.services.erasure_receipt.types import Captured
from app.services.erasure_receipt.types import ErasureScope

SCOPE = ErasureScope("file", file_ids=(1,))


class _Engine:
    def __init__(self, per_call: pb.HoldingsResponse | None = None) -> None:
        self.asked: list[list[str]] = []
        self.per_call = per_call or pb.HoldingsResponse()

    def held_file_state(self, file_refs):
        self.asked.append(list(file_refs))
        return self.per_call


@pytest.fixture
def engine(monkeypatch):
    fake = _Engine(pb.HoldingsResponse(results_held=2, spool_files_held=1, jobs_running=1))
    monkeypatch.setattr(engine_client, "engine_registered", lambda: True)
    monkeypatch.setattr(engine_client, "get_client", lambda: fake)
    return fake


def test_the_engine_job_cache_is_a_registered_store_the_destroy_clears():
    store = next(s for s in STORES if s.key == "fs.engine_job_cache")
    assert store.disposition == "deleted"
    assert store.scopes == ("user", "org_member", "organization", "file")


def test_what_the_engine_holds_is_counted_across_results_files_and_running_jobs(engine):
    captured = Captured(file_uuids=["a", "b"])
    assert stores_engine.engine_job_cache(SCOPE, captured) == 4
    assert engine.asked == [["a", "b"]]


def test_files_are_asked_in_batches_the_engine_accepts(engine):
    captured = Captured(file_uuids=[f"f{i}" for i in range(2001)])
    assert stores_engine.engine_job_cache(SCOPE, captured) == 12
    assert [len(batch) for batch in engine.asked] == [1000, 1000, 1]


def test_a_deployment_without_an_engine_holds_nothing_and_asks_nobody(monkeypatch):
    def refuse():
        raise AssertionError("no engine is mounted")

    monkeypatch.setattr(engine_client, "engine_registered", lambda: False)
    monkeypatch.setattr(engine_client, "get_client", refuse)
    assert stores_engine.engine_job_cache(SCOPE, Captured(file_uuids=["a"])) == 0


def test_an_engine_that_cannot_be_asked_is_unverified_never_zero(monkeypatch):
    class Down:
        def held_file_state(self, file_refs):
            raise errors.EngineUnavailableError("down", status="UNAVAILABLE")

    monkeypatch.setattr(engine_client, "engine_registered", lambda: True)
    monkeypatch.setattr(engine_client, "get_client", Down)
    with pytest.raises(errors.EngineUnavailableError):
        stores_engine.engine_job_cache(SCOPE, Captured(file_uuids=["a"]))


def test_no_files_means_no_call(engine):
    assert stores_engine.engine_job_cache(SCOPE, Captured()) == 0
    assert engine.asked == []
