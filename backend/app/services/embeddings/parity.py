"""The startup parity check: an app provider must reproduce the live vectors (#1232).

Switching ``opensearch`` -> ``remote`` on an existing index promises no
re-embedding. That holds only when the new provider's vectors match the ML Commons model's,
so the committed probe set (``parity_probe.json``: 64 in-house meeting-shaped texts, 5-400
words, long enough to cross the 128-token window) is embedded by both, and the minimum cosine
must reach :data:`PARITY_MIN_COSINE`. Below it the provider is refused and the deployment stays
on ``opensearch``. With no ML Commons model to compare against (a fresh install that never ran
one) parity is not applicable and the provider builds the index itself.

The reference is a one-off ``_predict`` against the deployed model (plan 2.3's second option),
not an ``mget`` of indexed vectors: the probe texts are not documents in the index.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Sequence
from pathlib import Path

from app.core.exceptions import SearchIndexError

from . import parity_state
from . import telemetry
from .base import EmbeddingProvider
from .parity_state import PARITY_NOT_APPLICABLE
from .parity_state import PARITY_OK
from .parity_state import PARITY_REFUSED
from .parity_state import PARITY_UNAVAILABLE
from .parity_state import ParityVerdict
from .types import EmbeddingProviderError

logger = logging.getLogger(__name__)

__all__ = [
    "PARITY_MIN_COSINE",
    "PARITY_NOT_APPLICABLE",
    "PARITY_OK",
    "PARITY_REFUSED",
    "PARITY_UNAVAILABLE",
    "PROBE_PATH",
    "ParityVerdict",
    "check_parity",
    "load_probe_texts",
    "run_startup_check",
]

#: Acceptance bar from #1232.
PARITY_MIN_COSINE = 0.9999

PROBE_PATH = Path(__file__).with_name("parity_probe.json")


def load_probe_texts() -> list[str]:
    """The committed probe set."""
    texts = json.loads(PROBE_PATH.read_text(encoding="utf-8"))["texts"]
    return [str(t) for t in texts]


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = math.fsum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(math.fsum(x * x for x in a)) * math.sqrt(math.fsum(y * y for y in b))
    return dot / norm if norm else 0.0


def _candidate_failure(exc: EmbeddingProviderError) -> str:
    """``unavailable`` when the failure says the embedder cannot serve yet, else ``refused``.

    The one classification of "not serving" is ``engine_roles.unavailable.role_unavailable``: an
    engine still loading its model (503), unreachable or timing out has not been compared at all,
    and is checked again; any other failure is a verdict.
    """
    from app.services.engine_roles.roles import EngineRole
    from app.services.engine_roles.unavailable import role_unavailable

    if role_unavailable(exc, EngineRole.TEXT_EMBED) is not None:
        return PARITY_UNAVAILABLE
    return PARITY_REFUSED


def check_parity(
    candidate: EmbeddingProvider,
    reference: EmbeddingProvider | None,
    texts: Sequence[str],
    threshold: float = PARITY_MIN_COSINE,
) -> ParityVerdict:
    """Compare ``candidate`` with ``reference`` over ``texts``. Never raises.

    Args:
        candidate: The app provider about to take over.
        reference: The provider whose vectors are in the index, or None when there is none.
        texts: Probe texts.
        threshold: Minimum acceptable cosine over every probe.

    Returns:
        ``ok`` when every probe reaches ``threshold``, ``not_applicable`` with no reference,
        ``unavailable`` when the candidate cannot serve yet (not ready, unreachable, timed out),
        ``refused`` otherwise (including any other failure of either side to embed).
    """
    if reference is None:
        return ParityVerdict(PARITY_NOT_APPLICABLE, True, None, "no reference model deployed")
    if candidate.spec.dimension != reference.spec.dimension:
        return ParityVerdict(
            PARITY_REFUSED,
            False,
            None,
            f"dimension {candidate.spec.dimension} != index dimension {reference.spec.dimension}",
        )
    try:
        got = candidate.embed_documents(texts)
    except EmbeddingProviderError as exc:
        return ParityVerdict(
            _candidate_failure(exc), False, None, f"candidate failed: {exc.reason}"
        )
    try:
        want = reference.embed_documents(texts)
    except EmbeddingProviderError as exc:
        return ParityVerdict(PARITY_REFUSED, False, None, f"reference failed: {exc.reason}")
    if len(got) != len(texts) or len(want) != len(texts):
        return ParityVerdict(PARITY_REFUSED, False, None, "vector count mismatch")
    try:
        min_cosine = min(_cosine(a, b) for a, b in zip(got, want, strict=True))
    except ValueError:
        return ParityVerdict(PARITY_REFUSED, False, None, "vector width mismatch")
    if min_cosine < threshold:
        return ParityVerdict(
            PARITY_REFUSED, False, min_cosine, f"min cosine {min_cosine:.6f} < {threshold}"
        )
    return ParityVerdict(PARITY_OK, True, min_cosine, f"min cosine {min_cosine:.6f}")


def run_startup_check() -> ParityVerdict:
    """Health-check the configured app provider, compare it with the live model, record it.

    Returns:
        The recorded verdict. A provider that cannot even be built (a refused egress URL,
        no URL) is refused here and logged at ERROR.
    """
    from .factory import configured_provider
    from .factory import opensearch_provider

    reference = opensearch_provider()
    try:
        candidate = configured_provider()
    except (SearchIndexError, ValueError) as exc:  # misconfigured: a refusal, not a crash
        logger.error("Embedding provider refused at startup: %s", exc)
        verdict = ParityVerdict(PARITY_REFUSED, False, None, type(exc).__name__)
        telemetry.set_parity(False, None)
        return verdict

    health = candidate.health()
    if not health.ok:
        # Not compared at all: the engine loads its models after it starts serving.
        verdict = ParityVerdict(PARITY_UNAVAILABLE, False, None, f"unhealthy: {health.detail}")
    else:
        has_reference = reference.health().ok
        verdict = check_parity(candidate, reference if has_reference else None, load_probe_texts())

    parity_state.record(candidate.spec, verdict)
    telemetry.set_parity(verdict.ok, verdict.min_cosine)
    if verdict.ok:
        logger.info("Embedding provider %s accepted: %s", candidate.spec.provider, verdict.detail)
    elif verdict.state == PARITY_UNAVAILABLE:
        logger.warning(
            "Embedding provider %s cannot answer yet, parity not checked: %s",
            candidate.spec.provider,
            verdict.detail,
        )
    else:
        logger.error(
            "Embedding provider %s REFUSED, staying on opensearch: %s",
            candidate.spec.provider,
            verdict.detail,
        )
    return verdict
