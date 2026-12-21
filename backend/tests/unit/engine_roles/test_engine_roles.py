"""The engine-role self-healing parts that need no database (``app/services/engine_roles``).

Backoff (full jitter, ``Retry-After`` as a floor, a documented ceiling), the classification of
a failure as "the role is not serving", the waiting message's round trip, and the per-role
health parse of the engine's ``/healthz`` body.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer

import pytest

from app.engine_client.errors import engine_error_for
from app.services.embeddings.types import EmbeddingProviderError
from app.services.engine_roles.backoff import RetryPolicy
from app.services.engine_roles.health import parse_role_health
from app.services.engine_roles.roles import EngineRole
from app.services.engine_roles.unavailable import UnavailableReason
from app.services.engine_roles.unavailable import role_unavailable
from app.services.engine_roles.waiting import WaitingState
from app.services.engine_roles.waiting import parse_waiting
from app.services.engine_roles.waiting import task_display_fields
from app.services.engine_roles.waiting import waiting_message

pytestmark = pytest.mark.unit


class TestRetryPolicy:
    def test_full_jitter_stays_under_the_exponential_cap(self):
        policy = RetryPolicy(base_s=10, cap_s=300, max_retries=6, retry_after_max_s=600)
        for retries in range(8):
            ceiling = min(300, 10 * 2**retries)
            samples = [policy.delay(retries) for _ in range(300)]
            assert min(samples) >= 0 and max(samples) <= ceiling
        # Full jitter spreads a crowd: the same attempt does not wait the same time.
        assert len({policy.delay(5) for _ in range(300)}) > 10

    def test_retry_after_is_a_floor_and_is_bounded(self):
        policy = RetryPolicy(base_s=1, cap_s=4, max_retries=6, retry_after_max_s=60)
        assert all(policy.delay(0, 30.0) >= 30 for _ in range(100))
        # A broken header cannot park the task for a day.
        assert all(policy.delay(0, 86_400.0) <= 60 for _ in range(100))
        assert policy.delay(0, 0.4) >= 1  # rounded up, never zero after a stated wait

    def test_budget(self):
        policy = RetryPolicy(base_s=10, cap_s=300, max_retries=6, retry_after_max_s=600)
        assert [policy.can_retry(n) for n in range(8)] == [True] * 6 + [False] * 2

    def test_default_worst_case_before_waiting_is_an_hour(self):
        """The documented ceiling: every delay at its worst, with the largest Retry-After."""
        from app.services.engine_roles.backoff import DEFAULT_POLICY

        worst = sum(
            max(DEFAULT_POLICY.delay(n, 10**6) for _ in range(50))
            for n in range(DEFAULT_POLICY.max_retries)
        )
        assert DEFAULT_POLICY.max_retries == 6
        assert worst == 3600


class TestRoleUnavailable:
    @pytest.mark.parametrize(
        ("reason", "expected"),
        [
            ("http_503", UnavailableReason.NOT_READY),
            ("http_429", UnavailableReason.BUSY),
            ("http_502", UnavailableReason.UNREACHABLE),
            ("connection", UnavailableReason.UNREACHABLE),
            ("timeout", UnavailableReason.TIMEOUT),
            ("model_not_served", UnavailableReason.NOT_SERVED),
        ],
    )
    def test_embedding_failures_that_mean_the_role_is_not_serving(self, reason, expected):
        exc = EmbeddingProviderError("x", reason=reason, retry_after_s=7.0)
        found = role_unavailable(exc, EngineRole.TEXT_EMBED)
        assert found is not None
        assert (found.role, found.reason, found.retry_after_s) == (
            EngineRole.TEXT_EMBED,
            expected,
            7.0,
        )

    @pytest.mark.parametrize("reason", ["bad_response", "tokenizer", "http_400", "http_500"])
    def test_other_embedding_failures_keep_their_own_path(self, reason):
        assert (
            role_unavailable(EmbeddingProviderError("x", reason=reason), EngineRole.TEXT_EMBED)
            is None
        )

    def test_engine_statuses(self):
        role = EngineRole.VOICEPRINT_EMBED
        down = role_unavailable(engine_error_for("UNAVAILABLE"), role)
        busy = role_unavailable(engine_error_for("RESOURCE_EXHAUSTED", retry_after_ms=2500), role)
        late = role_unavailable(engine_error_for("DEADLINE_EXCEEDED"), role)
        assert down is not None and busy is not None and late is not None
        assert down.reason == "not_ready"
        assert (busy.reason, busy.retry_after_s) == ("busy", 2.5)
        assert late.reason == "timeout"
        # The file's fault, or an operator's: never "wait for the engine".
        assert role_unavailable(engine_error_for("INVALID_ARGUMENT"), role) is None
        assert role_unavailable(engine_error_for("FAILED_PRECONDITION"), role) is None
        assert role_unavailable(ValueError("bad"), role) is None


class TestWaitingMessage:
    def test_round_trip(self):
        state = WaitingState(EngineRole.TEXT_EMBED, UnavailableReason.NOT_READY)
        message = waiting_message(state)
        assert message.startswith("Waiting for search embeddings: ")
        assert parse_waiting(message) == state
        assert task_display_fields(message) == {
            "waiting_for": "text.embed",
            "waiting_reason": "not_ready",
            "waiting_display": "Waiting for search embeddings: the engine has not loaded it yet",
        }

    @pytest.mark.parametrize(
        "text",
        [
            None,
            "",
            "Embedding server answered 503",
            "Waiting for search embeddings: x [text.nope/not_ready]",
            "Waiting for search embeddings: x [text.embed/sleepy]",
        ],
    )
    def test_anything_else_is_not_waiting(self, text):
        assert parse_waiting(text) is None
        assert task_display_fields(text) is None


class TestRoleHealth:
    def test_roles_object_wins_over_the_engine_state(self):
        body = {
            "state": "ready",
            "features": ["text.embed", "text.pii"],
            "roles": {
                "text.embed": {"state": "failed", "ready": False, "reason": "load failed: OOM"},
                "pii": "ready",
            },
        }
        health = parse_role_health(body)
        embed = health[EngineRole.TEXT_EMBED]
        assert (embed.ready, embed.state, embed.detail) == (False, "failed", "load failed: OOM")
        assert health[EngineRole.TEXT_PII].ready is True
        assert health[EngineRole.TEXT_RERANK].state == "not_served"

    def test_engine_without_roles_reads_its_features(self):
        body = {"state": "ready", "features": ["text.embed"]}
        health = parse_role_health(body)
        assert health[EngineRole.TEXT_EMBED].ready is True
        assert health[EngineRole.TEXT_PII].ready is False
        starting = parse_role_health({"state": "starting", "features": ["text.embed"]})
        assert starting[EngineRole.TEXT_EMBED].state == "starting"
        assert starting[EngineRole.TEXT_EMBED].ready is False

    def test_no_answer_is_unreachable(self):
        assert {h.state for h in parse_role_health({}).values()} == {"unreachable"}


class _EngineStub(BaseHTTPRequestHandler):
    """``POST /v1/embeddings`` answering 503 with ``Retry-After`` (a model that failed to load)."""

    def do_POST(self):
        self.send_response(503)
        self.send_header("Retry-After", "7")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_args):
        return


def test_remote_adapter_carries_the_engines_retry_after():
    from app.services.embeddings.remote_adapter import RemoteEmbeddingProvider
    from app.services.embeddings.remote_adapter import ServedModel
    from app.services.embeddings.types import EmbeddingSpec

    server = ThreadingHTTPServer(("127.0.0.1", 0), _EngineStub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        spec = EmbeddingSpec("m", None, 3, 128, "cosinesimil", "remote")
        provider = RemoteEmbeddingProvider(spec, [url])
        served = ServedModel(url, "m", None, None, 32)
        with pytest.raises(EmbeddingProviderError) as caught:
            provider._post(served, ["a"], session=provider._queries, read=2.0)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert caught.value.reason == "http_503"
    assert caught.value.retry_after_s == 7
    found = role_unavailable(caught.value, EngineRole.TEXT_EMBED)
    assert found is not None
    assert found.retry_after_s == 7


def _closed_loopback_url() -> str:
    """A loopback URL nothing listens on (bound, then released)."""
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}"


def _embed_failure(urls: list[str]) -> EmbeddingProviderError:
    from app.services.embeddings.remote_adapter import RemoteEmbeddingProvider
    from app.services.embeddings.types import EmbeddingSpec

    spec = EmbeddingSpec(
        "sentence-transformers/all-MiniLM-L6-v2", None, 3, 128, "cosinesimil", "remote"
    )
    with pytest.raises(EmbeddingProviderError) as caught:
        RemoteEmbeddingProvider(spec, urls).embed_documents(["a"])
    return caught.value


def test_an_embedding_server_nobody_can_reach_is_unreachable_not_unserved():
    """D-044: an engine the caller cannot reach (a name that does not resolve on its network,
    a stopped container) was reported as "the engine does not serve it", which points the
    operator at model provisioning instead of at the connection."""
    failure = _embed_failure([_closed_loopback_url()])

    assert failure.reason == "connection"
    found = role_unavailable(failure, EngineRole.TEXT_EMBED)
    assert found is not None
    assert found.reason is UnavailableReason.UNREACHABLE


def test_a_reachable_server_that_serves_another_model_is_not_served():
    from tests.fixtures.fake_embedding_http import FakeEmbeddingServer
    from tests.fixtures.fake_embedding_http import serve_embeddings

    with serve_embeddings(FakeEmbeddingServer("another/model", 3)) as server:
        failure = _embed_failure([_closed_loopback_url(), server.url])

    assert failure.reason == "model_not_served"
    found = role_unavailable(failure, EngineRole.TEXT_EMBED)
    assert found is not None
    assert found.reason is UnavailableReason.NOT_SERVED
