"""Point search at a different embedding model — completely (issue #437).

**The one implementation of the switch.** It used to be two halves in two
endpoints, and neither half was a switch:

- ``POST /search/models`` (the settings UI) wrote the ``search.embedding_model``
  and ``search.embedding_dimension`` settings and dispatched a reindex, but never
  touched the ML active model or the ingest pipeline. **No vector changed and the
  setting simply lied** — and not inertly: the reindex coordinator honours that
  dimension, and ``recreate_index_for_dimension`` *deletes the chunks index* when
  it disagrees with the mapping.
- ``PUT /search/models/neural/active`` (ops) repointed the pipeline and recreated
  the index but never wrote those settings, so the coordinator then read the
  **old** dimension and recreated the index a second time at the wrong size. A
  dimension-changing switch was broken outright, not merely mixed.

Since #1232 the switch is a rebuild into a new versioned index followed by an
atomic alias swap (``chunk_rebuild.py``): search never sees an empty or mixed index, and
the settings and pipeline move only at the swap (:func:`activate_embedding_model`). The
reindex fan-out below still serves ``POST /search/reindex``, and it reaches **every
owner**, not the caller. See each function's docstring.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.embedding_models import OPENSEARCH_EMBEDDING_MODELS
from app.core.exceptions import SearchIndexError
from app.db.session_utils import end_read_transaction
from app.db.session_utils import session_or_own
from app.services.embeddings.types import PROVIDER_OPENSEARCH
from app.services.embeddings.types import PROVIDER_REMOTE
from app.services.search.reindex_cancel import record_fanout

logger = logging.getLogger(__name__)


class UnknownEmbeddingModelError(SearchIndexError):
    """The requested model is not in ``OPENSEARCH_EMBEDDING_MODELS``."""


class EmbeddingModelNotDeployedError(SearchIndexError):
    """The requested model is not registered *and* deployed in OpenSearch.

    Raised **before anything is persisted**. Recording a selection for a model
    that cannot embed anything is what made the legacy path destructive rather
    than merely wrong: the reindex coordinator honours the new dimension, deletes
    the whole chunks index, and then fails every write because the untouched
    pipeline still emits the previous model's vector width.
    """


class ReindexDispatchError(SearchIndexError):
    """The re-index could not be queued.

    Unlike the two above, this can be raised **after** the settings, the ingest
    pipeline and the index mapping have already been changed — the deployment is
    then genuinely half-switched, and that state exists whether or not anyone is
    told. The only decision left is whether to *report* it, and reporting it is
    not optional: a switch whose reindex never ran leaves new documents embedded
    by the new model and every existing document by the old one, which is
    precisely the mixed vector space #437 exists to prevent. Swallowing this
    would answer ``200`` with "Re-indexing the transcripts of 0 user(s)".

    ``apply_embedding_model_switch`` re-raises it with that switch-specific
    framing; the plain ``POST /search/reindex`` path (#627) reports the generic
    message this module raises, because nothing was switched there.
    """


def dispatch_reindex_for_every_owner(
    triggered_by: int,
    file_uuids_by_owner: dict[int, list[str]] | None = None,
    *,
    db: Session | None = None,
) -> dict[str, Any]:
    """Reindex **every** user's transcripts, not just the caller's.

    ``reindex_transcripts_task`` filters ``MediaFile.user_id == user_id``
    (``tasks/reindex_task.py``), so the "full reindex" both switch endpoints used
    to dispatch covered only the admin who pressed the button. On any multi-user
    deployment that leaves every other user's chunks holding vectors from the
    previous model, permanently and silently, in the same kNN space as the freshly
    embedded ones — and it is not a race or a rare interleaving, it is what the
    documented happy path does. ``reindex_index_ops._check_and_recreate_stale_index``
    already names this hazard for the index-*version* case; this is the same
    hazard on the model axis.

    Concurrent coordinators are safe: they re-embed into the live index with the live
    model and change no index structure (a model or schema change is a rebuild,
    ``chunk_rebuild.py``). ``tasks/search_maintenance_task._dispatch_reindex_tasks``
    already loops one per user with unindexed files.

    **A failed dispatch is not caught per user, and that is deliberate.** The
    obvious shape here is a ``try``/``except`` around each ``.delay()`` so one
    user's failure cannot sink the other twenty. Measured, there is no such
    failure: the only argument that varies between the calls is an ``int``
    (``file_uuids`` is ``None`` for every user), so nothing can fail for user 7
    and succeed for user 8. Every real failure mode — broker unreachable, result
    backend unreachable, queue rejection — is global, and a per-call catch would
    turn "nothing was queued" into a ``200`` reporting *0 users re-indexed*
    against a pipeline that has already been repointed. That is the silent
    divergence this whole issue is about, so it is raised instead.

    (Measured rather than assumed, because the narrower catch is not obvious:
    ``.delay()`` against a dead broker raises a plain ``builtins.RuntimeError`` —
    "Retry limit exceeded while trying to reconnect to the Celery result store
    backend" — with an empty ``__cause__`` chain. It is **not** a
    ``kombu.exceptions.OperationalError`` and **not** an ``OSError``, so catching
    those by name would have caught nothing while looking careful.)

    **A partial scope names its owners explicitly** (#627). ``POST
    /search/reindex`` has two narrower modes — a pending-only sweep and an
    operator-supplied list of file UUIDs — and both were scoped to the calling
    admin by the same defect this function fixes for the whole-corpus case. They
    pass ``file_uuids_by_owner`` so each owner's coordinator receives that
    owner's files, resolved by ``services/search/reindex_scope.py``. There is
    deliberately no second dispatch loop for them: one loop, one failure
    contract, one place that decides the caller goes first.

    ⚠️ **An owner with an empty list is DROPPED, not dispatched.**
    ``reindex_transcripts_task`` treats a falsy ``file_uuids`` as "every file
    this user owns" (``if file_uuids:``), so passing ``[]`` for an owner with
    nothing to do would re-embed their entire account.

    **The dispatch is recorded, because a fan-out has to be cancellable** (#691).
    The ``{owner: task id}`` mapping is returned *and* written to
    ``reindex_fanout:{triggered_by}`` by ``services/search/reindex_cancel.py``.
    Returning it and keeping no record is exactly what left
    ``POST /search/reindex/stop`` able to flag only the calling admin's own
    coordinator while the other owners' ran to completion. Recording it here
    rather than in the endpoint means the model-switch re-embed is stoppable on
    the same terms — one dispatch loop, one cancellation handle.

    Args:
        triggered_by: The admin performing the switch or repair, dispatched
            first so their own progress stream starts immediately.
        file_uuids_by_owner: Optional per-owner file scope. ``None`` (the
            default) means the whole corpus: every owner of a COMPLETED file,
            each re-indexed in full.
        db: The request's session when an endpoint calls this; a worker passes none and the
            owner list is read in a short session of its own.

    Returns:
        Dict with the dispatched task ids keyed by user id, and a user count.

    Raises:
        ReindexDispatchError: no reindex could be queued.
    """
    from app.models.media import FileStatus
    from app.models.media import MediaFile
    from app.tasks.search.reindex_task import reindex_transcripts_task

    payloads: dict[int, list[str] | None]
    if file_uuids_by_owner is None:
        with session_or_own(db) as db_session:
            owner_ids = [
                int(row[0])
                for row in db_session.query(MediaFile.user_id)
                .filter(MediaFile.status == FileStatus.COMPLETED)
                .distinct()
                .all()
            ]
            end_read_transaction(db_session)
        # The caller is dispatched first and unconditionally: the settings UI keys
        # its progress stream on the requesting user, so an admin who owns no files
        # still needs a run to watch. That costs one no-op coordinator.
        payloads = dict.fromkeys(owner_ids)
        payloads[triggered_by] = None
    else:
        payloads = {uid: list(uuids) for uid, uuids in file_uuids_by_owner.items() if uuids}

    ordered = ([triggered_by] if triggered_by in payloads else []) + [
        uid for uid in sorted(payloads) if uid != triggered_by
    ]
    tasks: dict[int, str] = {}
    try:
        for user_id in ordered:
            tasks[user_id] = reindex_transcripts_task.delay(
                user_id=user_id, file_uuids=payloads[user_id]
            ).id
    except Exception as e:
        # The broker/result-backend exception this raises on (see the docstring
        # above) can quote a connection URL with an embedded credential, e.g.
        # redis://:<password>@host:port/db (#891). The progress facts (how many
        # of how many users) are the useful, safe part of the message; the raw
        # exception text is logged, never returned.
        logger.exception("Reindex dispatch failed after %d of %d users", len(tasks), len(ordered))
        raise ReindexDispatchError(
            f"The re-index could not be queued after {len(tasks)} of {len(ordered)} "
            "users. Restore the message broker and re-run it."
        ) from e

    logger.info(f"Dispatched reindex for {len(tasks)} users")
    # Persist what was dispatched so `POST /search/reindex/stop` can cancel the
    # whole run and not just the caller's share of it (#691). Returning the
    # mapping and keeping no record is precisely why that endpoint stayed
    # per-owner through #627.
    record_fanout(triggered_by, tasks)
    return {"reindex_task_ids": tasks, "reindex_users": len(tasks)}


def _app_provider_cannot_embed(model_name: str) -> bool:
    """The #1232 generalisation of the "undeployed model is refused" guard.

    Under ``remote`` the model must be named by some configured server's ``GET /info``;
    ``opensearch`` keeps the ML Commons check.
    """
    if settings.SEARCH_EMBEDDING_PROVIDER != PROVIDER_REMOTE:
        return False
    from app.services.embeddings.factory import build_provider
    from app.services.embeddings.factory import spec_for
    from app.services.embeddings.remote_adapter import RemoteEmbeddingProvider

    provider = build_provider(PROVIDER_REMOTE, spec_for(model_name, PROVIDER_REMOTE))
    if not isinstance(provider, RemoteEmbeddingProvider):
        return True
    return provider.spec.model not in {s.model_id for s in provider.served_models()}


def validate_switch(model_name: str) -> str | None:
    """Refuse a model nothing can embed with, BEFORE anything is persisted or built.

    Returns:
        The ML Commons model id under the ``opensearch`` provider, else ``None``.

    Raises:
        UnknownEmbeddingModelError: ``model_name`` is not in the registry.
        EmbeddingModelNotDeployedError: it is, but the provider cannot embed with it.
    """
    if model_name not in OPENSEARCH_EMBEDDING_MODELS:
        raise UnknownEmbeddingModelError(f"Unknown model: {model_name}")
    if _app_provider_cannot_embed(model_name):
        raise EmbeddingModelNotDeployedError(
            f"{model_name} is not served by the configured embedding provider "
            f"(SEARCH_EMBEDDING_PROVIDER={settings.SEARCH_EMBEDDING_PROVIDER}). Start a server "
            f"for it and add its URL to SEARCH_EMBEDDING_REMOTE_URLS, then switch."
        )
    if settings.SEARCH_EMBEDDING_PROVIDER != PROVIDER_OPENSEARCH:
        # The app provider embeds; ML Commons may keep serving the old model or none.
        return None
    from app.services.search.ml_model_service import get_ml_model_service

    ml_service = get_ml_model_service()
    model_id = ml_service.find_model_by_name(model_name)
    if not model_id or not ml_service.get_model_status(model_id, raise_on_error=True).get(
        "deployed"
    ):
        raise EmbeddingModelNotDeployedError(
            f"{model_name} is not registered and deployed in OpenSearch, so it "
            f"cannot embed anything. Register and deploy it first "
            f"(POST /search/models/neural/{model_name}/register then /deploy), then "
            f"switch. The rebuild embeds the whole corpus with it before search moves over."
        )
    return str(model_id)


def activate_embedding_model(model_name: str, ml_model_id: str | None) -> None:
    """Make ``model_name`` the model new writes and queries use. Called at the swap.

    Order is load-bearing: settings, then the live ingest pipeline (which decides the vectors
    of every ordinary write and names the #437 provenance label), then the caches. The index
    side is the alias swap that follows; this function never touches an index.
    """
    from app.services.embeddings.factory import reset_embedding_provider
    from app.services.search import semantic_clause
    from app.services.search.embedding_provenance import reset_search_provenance_advisory
    from app.services.search.hybrid_search_service import reset_neural_search_state
    from app.services.search.ml_model_service import get_ml_model_service
    from app.services.search.pipelines import ensure_neural_ingest_pipeline
    from app.services.search.pipelines import reset_neural_pipeline_state
    from app.services.search.settings_service import save_search_embedding_model

    save_search_embedding_model(model_name, OPENSEARCH_EMBEDDING_MODELS[model_name]["dimension"])
    if ml_model_id is not None:
        get_ml_model_service().set_active_model_id(ml_model_id)
        reset_neural_pipeline_state()
        ensure_neural_ingest_pipeline(ml_model_id)
    reset_embedding_provider()
    semantic_clause.clear_query_vector_cache()
    reset_neural_search_state()
    reset_search_provenance_advisory()


def apply_embedding_model_switch(model_name: str, triggered_by: int) -> dict[str, Any]:
    """Switch the embedding model by rebuilding into a new index, then swapping (#1232).

    Search keeps answering from the current index, in the current model's space, for the
    whole rebuild; the alias swap moves it over at once (``chunk_rebuild.swap``), and the
    previous index stays for the rollback window. Nothing is recorded or repointed here: the
    settings and the pipeline move at the swap (:func:`activate_embedding_model`), because a
    query embedded by the new model against the old index is the mixed space #437 forbids.

    Args:
        model_name: A key of ``OPENSEARCH_EMBEDDING_MODELS``.
        triggered_by: User id performing the switch.

    Returns:
        What was queued, and the current provenance survey.

    Raises:
        UnknownEmbeddingModelError: ``model_name`` is not in the registry.
        EmbeddingModelNotDeployedError: the provider cannot embed with it.
        RebuildConflictError: a rebuild is already running or inside its rollback window.
        ReindexDispatchError: the rebuild could not be queued. Nothing was changed.
    """
    from app.services.search.chunk_rebuild_run import RebuildConflictError
    from app.services.search.chunk_rebuild_run import active_run_id
    from app.services.search.embedding_provenance import survey_embedding_models
    from app.tasks.search.chunk_rebuild_task import start_chunk_rebuild_task

    ml_model_id = validate_switch(model_name)
    if active_run_id() is not None:
        raise RebuildConflictError(
            "A search index rebuild is in progress or inside its rollback window. "
            "Finish or roll it back first."
        )
    try:
        task_id = start_chunk_rebuild_task.delay(
            model_name=model_name, ml_model_id=ml_model_id, triggered_by=triggered_by
        ).id
    except Exception as e:
        # Same contract as the reindex dispatch above: the broker exception can quote a
        # credential-bearing URL (#891), so it is logged, never returned.
        logger.exception("Could not queue the chunk index rebuild")
        raise ReindexDispatchError(
            "The search index rebuild could not be queued. Restore the message broker and "
            "switch again. Nothing was changed."
        ) from e
    logger.info(f"Queued a chunk index rebuild to {model_name} ({ml_model_id})")
    return {
        "model_name": model_name,
        # The ML Commons id is deliberately NOT called `model_id` here: the older
        # `POST /search/models` contract used that name for the HuggingFace model
        # name, and the two are different strings for the same switch.
        "ml_model_id": ml_model_id,
        "dimension": OPENSEARCH_EMBEDDING_MODELS[model_name]["dimension"],
        "rebuild_task_id": task_id,
        "provenance": provenance_payload(survey_embedding_models()),
    }


def provenance_payload(survey: Any) -> dict[str, Any]:
    """Serialize an :class:`~.embedding_provenance.EmbeddingProvenance` for the wire.

    Args:
        survey: The survey to render.

    Returns:
        A JSON-safe dict. ``message`` is the operator-facing sentence; the rest is
        what a script would branch on.
    """
    return {
        "verdict": survey.verdict,
        "mixed": survey.mixed,
        "comparable": survey.comparable,
        "models": list(survey.known_models),
        "counts": survey.counts,
        "total": survey.total,
        "unattributed": survey.unattributed,
        "no_embedding": survey.no_embedding,
        "message": survey.describe(),
    }
