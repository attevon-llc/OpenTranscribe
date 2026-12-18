"""Every embedding model we OFFER was measured working on a real cluster (#504).

`paraphrase-multilingual-mpnet-base-v2` was listed in the admin UI, in the installer's
menu, in the offline downloader, in the docs and in three Python registries -- and it is
**not an OpenSearch-provided pretrained model at all**. Measured on
``opensearchproject/opensearch:3.4.0`` at versions 1.0.0, 1.0.1 and 1.0.2, every
registration ended:

    REGISTER -> FAILED: "This model is not in the pre-trained model list,
                         please check your parameters."

An admin who picked it got a broken install. It had been offered in **nine** files.

Since v0.8.0 (FD-7) the app downloads and registers no model itself, so the offered list
(``core/embedding_models.OPENSEARCH_EMBEDDING_MODELS``, what the admin UI offers and the
admin register endpoint asks OpenSearch's own registry for) is the one registry left.

⚠️ This checks the list against what was MEASURED, not that OpenSearch provides a model.
Only a real cluster can say that -- ``scripts/guards/verify-embedding-models.py`` registers,
deploys and runs a real prediction. Keep both: this one is free and runs on every commit.
"""

from __future__ import annotations

#: Measured on opensearch 3.4.0, 2026-08-18. A model here is one that registered,
#: deployed AND returned its declared dimension from a real prediction.
VERIFIED_WORKING = {
    "all-MiniLM-L6-v2",
    "all-mpnet-base-v2",
    "all-distilroberta-v1",
    "paraphrase-multilingual-MiniLM-L12-v2",
    "distiluse-base-multilingual-cased-v1",
    "multi-qa-MiniLM-L6-cos-v1",
    "all-MiniLM-L12-v2",
}

#: Measured and rejected. Re-adding any of these needs a fresh measurement, not an
#: assumption — each failed for its own reason (see embedding_models.py for the detail).
VERIFIED_BROKEN = {
    "paraphrase-multilingual-mpnet-base-v2",  # not an OpenSearch-provided model
    "msmarco-distilbert-base-tas-b",  # dot-product; control 0.703 under cosine
    "multi-qa-mpnet-base-dot-v1",  # dot-product; control 0.385
    "paraphrase-MiniLM-L3-v2",  # DEPLOY FAILED
}


def _short(name: str) -> str:
    return name.rsplit("/", 1)[-1]


def _offered() -> set[str]:
    from app.core.embedding_models import OPENSEARCH_EMBEDDING_MODELS

    return {_short(name) for name in OPENSEARCH_EMBEDDING_MODELS}


def test_every_offered_model_is_one_that_was_measured_working() -> None:
    """The defect: the UI offered a model that cannot be registered at all."""
    unverified = sorted(_offered() - VERIFIED_WORKING)
    assert not unverified, (
        "These models are offered to admins but are not in the verified-working set. "
        "Run `python3 scripts/guards/verify-embedding-models.py --url <throwaway>` against a "
        f"real cluster and add them here only if they pass: {unverified}"
    )


def test_the_offered_list_does_not_carry_a_model_measured_as_broken() -> None:
    """A model that fails to register must not be offered (the phantom lived in nine files)."""
    offenders = sorted(_offered() & VERIFIED_BROKEN)
    assert not offenders, f"a model measured as broken is still offered: {offenders}"


def test_the_verified_sets_do_not_overlap() -> None:
    """Guard the guard: a model cannot be both verified working and verified broken."""
    assert not (VERIFIED_WORKING & VERIFIED_BROKEN)


def test_the_offered_list_is_not_empty() -> None:
    """If the registry import returned nothing, the checks above would pass vacuously."""
    assert len(_offered()) >= 4
