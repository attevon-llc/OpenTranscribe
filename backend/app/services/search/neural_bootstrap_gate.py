"""Run the neural bootstrap under its one lock, and keep writes from going text-only meanwhile.

The engine starts serving before it has loaded its models, and the API has no start-order
dependency on it. So the parity check that decides whether the engine may embed for the live
index can run while the engine cannot answer. That is not a verdict on its vectors
(``parity_state.PARITY_UNAVAILABLE``), and two things follow from it:

- The API's startup path checks again on the engine-role retry policy until the engine answers
  or the policy is spent (``app/startup/warmups.py``); the beat self-heal takes over after that.
- A chunk write that would otherwise go without vectors settles the verdict first
  (:func:`settle_app_provider_for_write`). While the engine still cannot answer, the write raises
  an ``EmbeddingProviderError`` that ``engine_roles.unavailable`` reads as "the embedder is not
  ready", so the index task retries on that policy, then waits visibly and is re-driven once the
  engine reports ``text.embed`` ready. Text-only chunks were never repaired by anything: the
  maintenance pass only finds files with NO chunks (pre-release review F5).
"""

from __future__ import annotations

import logging

from app.core.config import settings
from app.core.constants.search import NEURAL_BOOTSTRAP_LOCK_KEY
from app.core.constants.search import NEURAL_BOOTSTRAP_LOCK_TIMEOUT_SECONDS
from app.core.exceptions import SearchIndexError
from app.services.embeddings import parity_state
from app.services.embeddings.types import PROVIDER_OPENSEARCH
from app.services.embeddings.types import EmbeddingProviderError
from app.services.search import neural_bootstrap
from app.services.search.neural_bootstrap import BootstrapResult

logger = logging.getLogger(__name__)


def bootstrap_under_lock() -> BootstrapResult | None:
    """One bootstrap run holding the lock every other caller takes.

    Returns:
        The run's result, or None when another holder (startup, the beat tick, another write)
        is running it now.
    """
    from app.utils.task_lock import task_lock_manager

    with task_lock_manager.acquire_lock(
        NEURAL_BOOTSTRAP_LOCK_KEY, timeout=NEURAL_BOOTSTRAP_LOCK_TIMEOUT_SECONDS
    ) as acquired:
        if not acquired:
            return None
        return neural_bootstrap.ensure_neural_search_bootstrap()


def settle_app_provider_for_write(*, wait_for_engine: bool) -> bool:
    """Before a write goes without vectors: settle a pending parity verdict of the app provider.

    Asked only when the configured app provider is not accepted and the ML Commons fallback
    cannot embed either. A verdict that refused the provider on its vectors is final here (the
    write goes text-only, as before, and the bootstrap status says why).

    Args:
        wait_for_engine: Raise while the verdict stays pending (the chunk path, which retries and
            is re-driven), instead of letting the write go text-only (a summary or digest
            refresh, whose next transcript index rewrites it).

    Returns:
        True when the configured app provider is accepted now: the caller embeds with it.

    Raises:
        EmbeddingProviderError: ``reason`` ``parity_pending``, when ``wait_for_engine`` and the
            engine still cannot answer (or another caller is checking it right now).
    """
    if not settings.OPENSEARCH_NEURAL_SEARCH_ENABLED:
        return False
    if settings.SEARCH_EMBEDDING_PROVIDER == PROVIDER_OPENSEARCH:
        return False
    from app.services.embeddings.factory import configured_provider

    try:
        spec = configured_provider().spec
    except (SearchIndexError, ValueError):
        return False  # misconfigured: the startup check recorded that refusal
    verdict = parity_state.settled_verdict(spec)
    if verdict is None:
        bootstrap_under_lock()
        verdict = parity_state.settled_verdict(spec)
    if verdict is not None:
        return verdict
    if not wait_for_engine:
        return False
    logger.info("Search indexing waits for the embedder's parity check")
    raise EmbeddingProviderError(
        "The search embedder has not passed its parity check yet",
        reason=parity_state.PARITY_PENDING_REASON,
    )
