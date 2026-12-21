"""An engine that answers late must not leave new chunks without vectors (pre-release review F5).

The engine starts serving before it has loaded its models, and the API does not wait for it. The
parity check ran once, 15 s after boot: an engine that could not answer yet was recorded as
REFUSED, every process fell back to the ML Commons pipeline, and where that pipeline was gone
(an upgraded 0.6.x model that 3.10.1 cannot redeploy, or a fresh install) every new chunk was
written text-only, which nothing ever repairs.

The engine here is a fake app provider that cannot answer for its first few health checks. The
parity check, its Redis verdict, the startup path and the write path's ``embedding_mode`` run for
real; only Redis (a fake), the lock and the tenant's space routing are stand-ins.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.services.embeddings import factory
from app.services.embeddings import parity_state
from app.services.embeddings.types import SPACE_TYPE
from app.services.embeddings.types import EmbeddingProviderError
from app.services.embeddings.types import EmbeddingSpec
from app.services.embeddings.types import ProviderHealth
from app.services.engine_roles.backoff import DEFAULT_POLICY
from app.services.engine_roles.roles import EngineRole
from app.services.engine_roles.unavailable import UnavailableReason
from app.services.engine_roles.unavailable import role_unavailable
from tests.unit.support._fake_liveness_redis import install_fake_redis

pytestmark = pytest.mark.unit

MODEL = "sentence-transformers/all-MiniLM-L6-v2"


def _spec(provider: str) -> EmbeddingSpec:
    return EmbeddingSpec(
        model=MODEL,
        revision=None,
        dimension=4,
        window_tokens=128,
        space_type=SPACE_TYPE,
        provider=provider,
    )


class LateEngine:
    """The engine's embedder: it cannot answer until ``ready_after`` health checks have passed."""

    server_side = False

    def __init__(self, ready_after: int) -> None:
        self.spec = _spec("remote")
        self.ready_after = ready_after
        self.health_checks = 0

    @property
    def ready(self) -> bool:
        return self.health_checks > self.ready_after

    def health(self) -> ProviderHealth:
        self.health_checks += 1
        if not self.ready:
            return ProviderHealth(ok=False, detail="unavailable (http_503)")
        return ProviderHealth(ok=True, detail="engine")

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not self.ready:
            raise EmbeddingProviderError("loading", reason="http_503")
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


class NoMlCommonsModel:
    """The ML Commons fallback of an install that has no deployable model."""

    server_side = True
    spec = _spec("opensearch")

    def health(self) -> ProviderHealth:
        return ProviderHealth(ok=False, detail="no model")


@pytest.fixture
def world(monkeypatch):
    install_fake_redis(monkeypatch)
    parity_state.reset_cache()
    engine = LateEngine(ready_after=3)
    sleeps: list[float] = []

    @contextmanager
    def lease(_key, timeout=0):
        yield True

    async def no_wait(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(settings, "OPENSEARCH_NEURAL_SEARCH_ENABLED", True)
    monkeypatch.setattr(settings, "SEARCH_EMBEDDING_PROVIDER", "remote")
    monkeypatch.setattr(factory, "configured_provider", lambda: engine)
    monkeypatch.setattr(factory, "opensearch_provider", lambda: NoMlCommonsModel())
    monkeypatch.setattr("app.services.search.space_health.run_space_checks", list)
    monkeypatch.setattr("app.utils.task_lock.task_lock_manager.acquire_lock", lease)
    monkeypatch.setattr("app.utils.boot_once.run_once_per_boot", lambda _name: True)
    monkeypatch.setattr("app.startup.warmups.NEURAL_BOOTSTRAP_STARTUP_DELAY_SECONDS", 0)
    monkeypatch.setattr("app.startup.warmups.asyncio.sleep", no_wait)
    monkeypatch.setattr(
        "app.services.search.indexing.vectors.resolve",
        lambda _org: SimpleNamespace(family=None, mismatch=None),
    )
    monkeypatch.setattr(
        "app.services.search.indexing_service.is_neural_pipeline_available", lambda: False
    )
    yield SimpleNamespace(engine=engine, sleeps=sleeps)
    parity_state.reset_cache()


def _start_api() -> None:
    from app.startup import warmups

    asyncio.run(warmups._initialize_neural_search())


def test_startup_checks_again_until_the_late_engine_answers(world):
    _start_api()

    assert parity_state.accepted(world.engine.spec) is True
    assert world.engine.health_checks == world.engine.ready_after + 1
    # The first sleep is the fixed startup delay; one backoff sleep follows each unanswered check.
    backoffs = world.sleeps[1:]
    assert len(backoffs) == world.engine.ready_after
    assert all(0 <= s <= DEFAULT_POLICY.cap_s for s in backoffs)


def test_startup_gives_up_on_the_retry_policy_and_leaves_the_verdict_pending(world):
    world.engine.ready_after = 10_000

    _start_api()

    assert world.engine.health_checks == 1 + DEFAULT_POLICY.max_retries
    assert parity_state.settled_verdict(world.engine.spec) is None


def test_a_write_before_the_engine_answers_waits_instead_of_going_text_only(world):
    from app.services.search.indexing_service import TranscriptIndexingService

    with pytest.raises(EmbeddingProviderError) as raised:
        TranscriptIndexingService().embedding_mode(None)

    unavailable = role_unavailable(raised.value, EngineRole.TEXT_EMBED)
    assert unavailable is not None
    assert (unavailable.role, unavailable.reason) == (
        EngineRole.TEXT_EMBED,
        UnavailableReason.NOT_READY,
    )


def test_the_retried_write_settles_the_verdict_and_embeds_with_the_engine(world):
    from app.services.search.indexing_service import TranscriptIndexingService

    service = TranscriptIndexingService()
    for _ in range(world.engine.ready_after):
        with pytest.raises(EmbeddingProviderError):
            service.embedding_mode(None)

    assert service.embedding_mode(None) == (True, MODEL)
    assert parity_state.accepted(world.engine.spec) is True


def test_a_summary_refresh_does_not_wait_and_writes_what_it_can(world):
    from app.services.search.indexing_service import TranscriptIndexingService

    assert TranscriptIndexingService().embedding_mode(None, wait_for_engine=False) == (False, None)


def test_a_refusal_on_the_vectors_is_final_and_not_waited_on(world, monkeypatch):
    from app.services.embeddings.parity import PARITY_REFUSED
    from app.services.embeddings.parity_state import ParityVerdict
    from app.services.search.indexing_service import TranscriptIndexingService

    parity_state.record(
        world.engine.spec, ParityVerdict(PARITY_REFUSED, False, 0.5, "min cosine 0.5")
    )
    world.engine.ready_after = 0

    assert TranscriptIndexingService().embedding_mode(None) == (False, None)
    assert world.engine.health_checks == 0
