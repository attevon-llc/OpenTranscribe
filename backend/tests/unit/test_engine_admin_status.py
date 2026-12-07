"""``AdminService.Capacity`` through a real gRPC channel to an in-process fake engine; ``check_capacity`` decides."""

from __future__ import annotations

from concurrent import futures

import grpc
import pytest

from app.engine_client import admin_status
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client._gen import engine_pb2_grpc
from app.engine_client.http_auth import AUTH_FILE_ENV

pytestmark = pytest.mark.unit


class _Admin(engine_pb2_grpc.AdminServiceServicer):
    def __init__(self, major: int, expect_secret: str | None) -> None:
        self.major = major
        self.expect = expect_secret
        self.seen: list[str | None] = []

    def Capacity(self, request, context):  # noqa: N802 - the generated servicer's name
        meta = dict(context.invocation_metadata())
        self.seen.append(meta.get("authorization"))
        if self.expect and meta.get("authorization") != f"Bearer {self.expect}":
            context.abort(grpc.StatusCode.UNAUTHENTICATED, "no")
        return pb.CapacityResponse(
            contract_version=pb.ContractVersion(major=self.major, minor=0),
            features=["admin.capacity", "jobs.diarize"],
            free_audio_seconds=1234.5,
            queue_depth={"interactive": 2},
            loaded_models=["speakrs-community1"],
        )


def _serve(servicer):
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    engine_pb2_grpc.add_AdminServiceServicer_to_server(servicer, server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    return server, port


@pytest.fixture
def monkey_port(monkeypatch):
    def use(port: int) -> str:
        monkeypatch.setenv(admin_status.GRPC_PORT_ENV, str(port))
        return "http://127.0.0.1:8710"

    return use


def test_the_target_is_the_http_host_on_the_grpc_port(monkeypatch):
    monkeypatch.delenv(admin_status.GRPC_PORT_ENV, raising=False)
    assert admin_status.grpc_target("http://ot-engine:8710") == "ot-engine:8711"


def test_a_matching_major_reports_features_and_capacity_with_the_secret_as_metadata(
    tmp_path, monkeypatch, monkey_port
):
    secret = tmp_path / "s"
    secret.write_text("abc123\n", encoding="utf-8")
    monkeypatch.setenv(AUTH_FILE_ENV, str(secret))
    servicer = _Admin(major=1, expect_secret="abc123")
    server, port = _serve(servicer)
    try:
        out = admin_status.engine_capacity(monkey_port(port))
    finally:
        server.stop(0)
    assert out["contract_ok"] is True
    assert out["features"] == ["admin.capacity", "jobs.diarize"]
    assert out["queue_depth"] == {"interactive": 2}
    assert servicer.seen == ["Bearer abc123"]


def test_another_contract_major_is_reported_as_a_reason_not_raised(monkeypatch, monkey_port):
    monkeypatch.delenv(AUTH_FILE_ENV, raising=False)
    server, port = _serve(_Admin(major=2, expect_secret=None))
    try:
        out = admin_status.engine_capacity(monkey_port(port))
    finally:
        server.stop(0)
    assert out["contract_ok"] is False
    assert "contract 2.0" in out["error"]


def test_an_unreachable_engine_or_a_refused_secret_is_a_reason(monkeypatch, monkey_port):
    monkeypatch.delenv(AUTH_FILE_ENV, raising=False)
    server, port = _serve(_Admin(major=1, expect_secret="needed"))
    try:
        refused = admin_status.engine_capacity(monkey_port(port))
    finally:
        server.stop(0)
    assert refused == {
        "contract_ok": False,
        "error": "AdminService.Capacity failed: UNAUTHENTICATED",
    }
    down = admin_status.engine_capacity(monkey_port(port))
    assert down["contract_ok"] is False and "UNAVAILABLE" in down["error"]
