"""What the embedding-space admin screens show (#978 SM-E): served models, spaces, language mix.

Thin API handlers call this (``api/endpoints/search_spaces.py``, ``org_admin_search_model.py``).
Reads only, plus the allow-list write. Nothing here is a live benchmark: the numbers that frame
a model choice are the committed baselines of ``core/search_model_baselines.py``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from collections.abc import Mapping

from opensearchpy.exceptions import OpenSearchException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.embedding_models import OPENSEARCH_EMBEDDING_MODELS
from app.schemas.search_spaces import LanguageCount
from app.schemas.search_spaces import LanguageMix
from app.schemas.search_spaces import ModelBaseline
from app.schemas.search_spaces import SearchSpacesOverview
from app.schemas.search_spaces import ServedSlot
from app.schemas.search_spaces import SpaceStat
from app.services.embeddings import registry
from app.services.embeddings.space import identity_from_meta
from app.services.search import chunk_index_topology as topology
from app.services.search import space_overview_queries
from app.services.search import space_queries
from app.services.search.search_model_baselines import ENGLISH_BASELINE
from app.services.search.search_model_baselines import MULTILINGUAL_BASELINE
from app.services.search.search_model_baselines import SUGGEST_NON_ENGLISH_PERCENT
from app.services.search.search_model_baselines import Baseline
from app.services.search.space_admin import MoveRefusedError
from app.services.search.space_admin import space_ref
from app.services.search.space_routing import target_family

logger = logging.getLogger(__name__)

SPACES_SHOWN = 50

#: ``(family) -> (documents, bytes)`` of the family's read alias; ``None`` when unreadable.
StatsReader = Callable[[str | None], tuple[int, int] | None]


def cluster_stats(family: str | None) -> tuple[int, int] | None:
    """Documents and store bytes behind one family's read alias (one bounded ``_stats`` call)."""
    from app.services.opensearch_service import client as os_client

    client = os_client.opensearch_client
    if client is None:
        return None
    try:
        total = client.indices.stats(index=topology.read_alias(family), metric="docs,store")[
            "_all"
        ]["total"]
        return int(total["docs"]["count"]), int(total["store"]["size_in_bytes"])
    except (OpenSearchException, KeyError, TypeError):
        logger.warning("Could not read the size of chunk family %s", family, exc_info=True)
        return None


def _catalog_key(model: str) -> str | None:
    key = f"huggingface/{model}"
    return key if key in OPENSEARCH_EMBEDDING_MODELS else None


def _mb(info: Mapping[str, object], key: str) -> int | None:
    """A measured catalog size in MB (the keys M-SM0 adds); ``None`` until it is measured."""
    value = info.get(key)
    return value if isinstance(value, int) else None


def _slots(
    served: registry.ServedRegistry,
    tenants_by_fingerprint: dict[str, int],
    keys: dict[str, list[str]],
) -> list[ServedSlot]:
    slots = []
    for entry in served.spaces:
        identity = entry.space_identity
        fingerprint = identity.fingerprint()
        info: Mapping[str, object] = (
            OPENSEARCH_EMBEDDING_MODELS.get(f"huggingface/{identity.model}") or {}
        )
        slots.append(
            ServedSlot(
                model=identity.model,
                catalog_name=_catalog_key(identity.model),
                fingerprint=fingerprint,
                dimension=identity.dimension,
                window_tokens=identity.window_tokens,
                dtype_class=identity.dtype_class,
                replicas=len(entry.urls),
                tenants=tenants_by_fingerprint.get(fingerprint, 0),
                space_keys=keys.get(fingerprint, []),
                ram_mb_cpu=_mb(info, "ram_mb_cpu"),
                vram_mb_fp32=_mb(info, "vram_mb_fp32"),
                vram_mb_fp16=_mb(info, "vram_mb_fp16"),
            )
        )
    return slots


def overview(
    db: Session, served: registry.ServedRegistry, stats: StatsReader = cluster_stats
) -> SearchSpacesOverview:
    """Served models with their users, every recent space with health and size, the allow-list."""
    spaces = space_overview_queries.recent_spaces(db, SPACES_SHOWN)
    tenants = space_overview_queries.tenant_counts(db)
    tenants_by_fingerprint: dict[str, int] = {}
    keys: dict[str, list[str]] = {}
    rows: list[SpaceStat] = []
    for space in spaces:
        identity = identity_from_meta({"embedding": space.spec})
        check = registry.check_space(space.space_key, identity, served)
        count = tenants.get(space.id, 0)
        if identity is not None:
            for slot in served.serving(identity):
                fingerprint = slot.space_identity.fingerprint()
                tenants_by_fingerprint[fingerprint] = (
                    tenants_by_fingerprint.get(fingerprint, 0) + count
                )
                keys.setdefault(fingerprint, []).append(space.space_key)
        measured = (
            stats(target_family(None, space.space_key, space.spec))
            if space.state in ("live", "building", "retiring")
            else None
        )
        rows.append(
            SpaceStat(
                space=space_ref(space),
                health=check.reason,
                tenants=count,
                doc_count=measured[0] if measured else None,
                size_bytes=measured[1] if measured else None,
            )
        )
    personal = space_queries.tenant_space(db, None)
    return SearchSpacesOverview(
        personal_space_uuid=personal.space_uuid if personal else None,
        provider=settings.SEARCH_EMBEDDING_PROVIDER,
        max_spaces=settings.SEARCH_EMBEDDING_MAX_SPACES,
        slots=_slots(served, tenants_by_fingerprint, keys),
        spaces=rows,
        catalog_models=list(OPENSEARCH_EMBEDDING_MODELS),
        allowed_models=space_queries.allowed_models(db),
    )


def set_allow_list(db: Session, models: list[str]) -> list[str]:
    """Store the models organization admins may pick (the caller commits).

    Raises:
        MoveRefusedError: ``unknown_model`` when a name is not in the catalog.
    """
    if any(name not in OPENSEARCH_EMBEDDING_MODELS for name in models):
        raise MoveRefusedError("unknown_model")
    space_queries.set_allowed_models(db, models)
    return sorted(set(models))


def _baseline(b: Baseline) -> ModelBaseline:
    return ModelBaseline(
        model_name=b.model_name, benchmark=b.benchmark, metric=b.metric, value=b.value
    )


def _is_english(language: str | None) -> bool:
    return (language or "").lower().split("-")[0] == "en"


def summarize_mix(counts: list[tuple[str | None, int]], multilingual: bool) -> LanguageMix:
    """Turn ``(language, files)`` rows into the card's numbers. Pure.

    The share is of the files whose language is known: an undetected file says nothing about
    which model suits it. A multilingual current model never gets the suggestion.
    """
    known = [(language, files) for language, files in counts if language]
    known_files = sum(files for _, files in known)
    non_english = sum(files for language, files in known if not _is_english(language))
    percent = round(100.0 * non_english / known_files, 1) if known_files else None
    return LanguageMix(
        total_files=sum(files for _, files in counts),
        known_files=known_files,
        non_english_files=non_english,
        non_english_percent=percent,
        languages=[LanguageCount(language=lang, files=files) for lang, files in counts],
        suggest_multilingual=(
            percent is not None and percent >= SUGGEST_NON_ENGLISH_PERCENT and not multilingual
        ),
        current_model_multilingual=multilingual,
        english_baseline=_baseline(ENGLISH_BASELINE),
        multilingual_baseline=_baseline(MULTILINGUAL_BASELINE),
    )


def language_mix(db: Session, organization_id: int | None) -> LanguageMix:
    """The tenant's language mix beside the committed English and multilingual scores."""
    current = space_queries.tenant_space(db, organization_id)
    model = f"huggingface/{current.spec.get('model', '')}" if current else ""
    info = OPENSEARCH_EMBEDDING_MODELS.get(model)
    multilingual = bool(info and info["language_type"] == "multilingual")
    return summarize_mix(space_queries.language_mix(db, organization_id), multilingual)
