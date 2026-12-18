"""Destroying a file asks the engine to forget it; a failure is PARTIAL in the erasure receipt."""

from __future__ import annotations

import grpc
import pytest

from app.engine_client import client as engine_client
from app.engine_client._gen import engine_pb2 as pb
from app.services.files import file_cleanup_service as cleanup
from tests.unit.support._engine_fakes import FakeEngine
from tests.unit.support._engine_fakes import serve

pytestmark = pytest.mark.unit

FILE_UUID = "c9b1d3e2-1111-2222-3333-444455556666"
PLAN = {
    "file_uuid": FILE_UUID,
    "file_id": 7,
    "filename": "a.mp3",
    "storage_path": "user_1/a.mp3",
    "thumbnail_path": None,
    "playback_path": None,
}


@pytest.fixture
def other_stores(monkeypatch):
    """The stores that are not the engine confirm everything gone."""
    monkeypatch.setattr(cleanup, "delete_file_storage_artifacts", lambda *_a, **_k: True)
    monkeypatch.setattr(cleanup, "_cleanup_opensearch_for_file", lambda *_a, **_k: [])
    monkeypatch.setattr(cleanup, "_clear_reindex_coordination_keys", lambda *_a, **_k: None)


@pytest.fixture
def engine(monkeypatch):
    fake = FakeEngine()
    server, target = serve(fake)
    client = engine_client.EngineClient(target, headers=dict)
    monkeypatch.setenv("OT_ENGINE_INTERNAL_SECRET_FILE", "/run/secrets/x")
    monkeypatch.setattr(engine_client, "get_client", lambda: client)
    yield fake
    client.close()
    server.stop(0)


def test_the_purge_asks_the_engine_to_forget_the_file_once(other_stores, engine):
    assert cleanup._purge_external_copies(PLAN) == []
    assert engine.forgotten == [FILE_UUID]


def test_what_the_engine_forgot_is_logged_for_the_receipt_trail(other_stores, engine, caplog):
    import logging

    engine.forget_reply = pb.ForgetResponse(
        results_dropped=3, journal_entries_dropped=1, spool_files_removed=2
    )
    with caplog.at_level(logging.INFO, logger=cleanup.logger.name):
        assert cleanup._purge_external_copies(PLAN) == []
    assert f"purge {FILE_UUID}: the engine forgot 3 results, 1 journal entries, 2 spool files" in (
        caplog.text
    )


def test_a_failed_forget_is_a_residual_error_the_receipt_reports_as_partial(other_stores, engine):
    engine.forget_error = grpc.StatusCode.UNAVAILABLE
    residual = cleanup._purge_external_copies(PLAN)
    assert [r["stage"] for r in residual] == ["engine_job_cache"]
    assert residual[0]["file_uuid"] == FILE_UUID
    assert "EngineUnavailableError" in residual[0]["error"]  # the failure's class, never its text
    assert "engine down" not in residual[0]["error"]  # the engine's own text stays in the log


def test_a_deployment_without_an_engine_is_not_asked(other_stores, engine, monkeypatch):
    monkeypatch.delenv("OT_ENGINE_INTERNAL_SECRET_FILE")
    assert cleanup._purge_external_copies(PLAN) == []
    assert engine.forgotten == []
