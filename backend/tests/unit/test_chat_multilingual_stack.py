"""RAG support is derived from the configured stack, not hardcoded to English (#453).

Two defects, one theme: the chat stack asserted "English only" as a fact about the
software when it is really a fact about **this deployment's configuration**.

1. ``SUPPORTED_RAG_LANGUAGES`` was a hardcoded ``frozenset({"en"})``. An operator who
   had deliberately selected a multilingual embedding model — and whose deployment was
   therefore genuinely serving Spanish — still got "Spanish is unsupported" on every
   single turn. A constant cannot know what was configured.

2. The cross-encoder reranker is ``ms-marco-MiniLM-L-6-v2``, English MS MARCO, and it
   ran over every pool regardless of language. That is not a missed optimisation:
   ``rerank`` **overwrites** ``hit.score`` with the cross-encoder's output, so a
   correct retrieval order over Spanish chunks is replaced by the ordering of a model
   that cannot read them.

⚠️ **Fixing these does not make BM25 multilingual**, and neither test pretends it
does. The ``transcript_chunks`` analyzer is still ``english_stop`` +
``english_snowball``. What is fixed is that the system stops making a claim it cannot
support in either direction — it no longer calls a configured multilingual deployment
unsupported, and it no longer lets an English-only model reorder text it cannot read.

⚠️ **Both fail CLOSED to English.** An unreadable model setting, or a pool whose
languages were never detected, must land on the conservative answer: a warning that
wrongly appears is a nuisance, a warning that wrongly vanishes hides the silent
failure it exists to surface.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import cast

import pytest
from sqlalchemy.orm import Session

from app.services.chat import language as lang_mod
from app.services.chat.language import SUPPORTED_RAG_LANGUAGES
from app.services.chat.language import _classify
from app.services.chat.language import supported_rag_languages
from app.services.search.chunk_retrieval import ChunkHit


class _StubSession:
    """Stands in for a Session. Never queried — the lookup it drives is patched."""


def _session() -> Session:
    """A deliberate test double. ``supported_rag_languages`` only branches on whether
    a session was supplied at all; it never touches it, because the model selection is
    read through ``settings_service``. The cast records that this is a stand-in rather
    than widening the production signature to accept anything."""
    return cast("Session", _StubSession())


def _use_models(monkeypatch: pytest.MonkeyPatch, by_tenant: dict[int | None, str]) -> None:
    """Give each tenant a space whose model has the stated language type (catalog stub)."""
    catalog = {
        f"huggingface/stub/{org}": {"language_type": kind, "languages": ["multilingual"]}
        for org, kind in by_tenant.items()
    }
    monkeypatch.setattr(
        "app.core.embedding_models.OPENSEARCH_EMBEDDING_MODELS", catalog, raising=False
    )

    def _resolve(organization_id: int | None):
        return SimpleNamespace(spec=SimpleNamespace(model=f"stub/{organization_id}"))

    monkeypatch.setattr("app.services.search.space_routing.resolve", _resolve)


def _use_model(monkeypatch: pytest.MonkeyPatch, language_type: str) -> None:
    """Point the personal tenant's space at a model of the given kind."""
    _use_models(monkeypatch, {None: language_type})


# ---------------------------------------------------------------------------
# 1. Support is derived from the active embedding model
# ---------------------------------------------------------------------------
def test_a_multilingual_model_reports_open_support(monkeypatch: pytest.MonkeyPatch) -> None:
    """The defect: a correctly-configured multilingual deployment was told it wasn't."""
    _use_model(monkeypatch, "multilingual")

    assert supported_rag_languages(_session(), None) is lang_mod.ALL_LANGUAGES


def test_an_english_model_still_reports_english_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """The control: the default deployment's behaviour must not move."""
    _use_model(monkeypatch, "english")

    assert supported_rag_languages(_session(), None) == SUPPORTED_RAG_LANGUAGES


def test_an_unresolvable_model_fails_closed_to_english(monkeypatch: pytest.MonkeyPatch) -> None:
    """A broken settings read must not silence the warning.

    Silence would be indistinguishable from "this deployment is multilingual", which
    is the one wrong answer that hides a real failure instead of annoying someone.
    """

    def _boom(organization_id: int | None) -> None:
        raise RuntimeError("space unavailable")

    monkeypatch.setattr("app.services.search.space_routing.resolve", _boom)

    assert supported_rag_languages(_session(), None) == SUPPORTED_RAG_LANGUAGES


def test_each_tenant_is_judged_by_its_own_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tenants can use different models (#978): one org's multilingual space must not
    silence, or trigger, the English-only warning of another."""
    _use_models(monkeypatch, {None: "english", 7: "multilingual", 8: "english"})

    assert supported_rag_languages(_session(), 7) is lang_mod.ALL_LANGUAGES
    assert supported_rag_languages(_session(), 8) == SUPPORTED_RAG_LANGUAGES
    assert supported_rag_languages(_session(), None) == SUPPORTED_RAG_LANGUAGES


def test_no_session_means_english(monkeypatch: pytest.MonkeyPatch) -> None:
    """Callers with no session cannot know the configuration; they get the safe answer."""
    _use_model(monkeypatch, "multilingual")

    assert supported_rag_languages(None, None) == SUPPORTED_RAG_LANGUAGES


def test_open_support_makes_no_language_unsupported() -> None:
    """The derivation has to actually reach the classifier, or nothing changes."""
    open_scope = _classify(["es", "ja", "en", None], lang_mod.ALL_LANGUAGES)

    assert open_scope.unsupported == (), (
        f"a multilingual deployment still reported unsupported languages: {open_scope.unsupported}"
    )
    assert open_scope.has_unsupported is False
    assert open_scope.unknown_files == 1, "an undetected language is still its own bucket"


def test_english_only_support_still_flags_the_others() -> None:
    """The control for the above: the warning must survive on an English deployment."""
    closed = _classify(["es", "ja", "en", None], SUPPORTED_RAG_LANGUAGES)

    assert closed.unsupported == ("es", "ja")
    assert closed.supported == ("en",)


# ---------------------------------------------------------------------------
# 2. The English reranker is skipped on non-English pools
# ---------------------------------------------------------------------------
def _hit(language: str, score: float = 1.0):
    return SimpleNamespace(language=language, content="algo sobre el presupuesto", score=score)


def test_a_non_english_pool_keeps_its_retrieval_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """The defect: an English cross-encoder overwrote scores it could not compute.

    The stub model would return a reversing score if it ran, so a passthrough result
    is unambiguous evidence that it did not.
    """
    from app.services.chat import reranker

    monkeypatch.setattr(
        reranker,
        "get_reranker",
        lambda *_a, **_kw: pytest.fail("the English reranker was invoked"),
    )
    hits = [_hit("es"), _hit("es"), _hit("en")]

    assert reranker.rerank("presupuesto", hits) is hits


def test_an_english_pool_is_still_reranked(monkeypatch: pytest.MonkeyPatch) -> None:
    """The control: without it, "always skip" would pass every assertion above."""
    from app.services.chat import reranker

    called: list[int] = []

    class _Model:
        def predict(self, pairs):
            called.append(len(pairs))
            return [0.1, 0.9]

    monkeypatch.setattr(reranker, "get_reranker", lambda *_a, **_kw: _Model())
    hits = [_hit("en"), _hit("en")]

    result = reranker.rerank("budget", hits)

    assert called == [2], "the reranker was skipped on an all-English pool"
    assert [h.score for h in result] == [0.9, 0.1], "the pool was not reordered"


def test_an_all_unknown_pool_is_still_reranked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unknown is not a vote. A library recorded before detection must not lose reranking."""
    from app.services.chat import reranker

    called: list[int] = []

    class _Model:
        def predict(self, pairs):
            called.append(len(pairs))
            return [0.5, 0.4]

    monkeypatch.setattr(reranker, "get_reranker", lambda *_a, **_kw: _Model())

    reranker.rerank("budget", [_hit(""), _hit("")])

    assert called == [2], (
        "an undetected language was counted as non-English, so every pre-detection "
        "library silently lost reranking"
    )


def test_the_share_is_measured_over_voting_hits_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two Spanish and one English among six, four unknown — Spanish is the majority.

    Counting unknowns as English would make this pool look 4-in-6 English and rerank
    it; the decision has to turn on language, not on library age.
    """
    from app.services.chat import reranker

    monkeypatch.setattr(
        reranker,
        "get_reranker",
        lambda *_a, **_kw: pytest.fail("the English reranker was invoked"),
    )
    hits = [_hit("es"), _hit("es"), _hit("en"), _hit(""), _hit(""), _hit("")]

    assert reranker.rerank("presupuesto", hits) is hits


def _chunk_hit(language: str) -> ChunkHit:
    return ChunkHit(
        file_uuid="f",
        file_id=1,
        chunk_index=0,
        content="algo sobre el presupuesto",
        language=language,
    )


def test_language_survives_the_retrieval_cache_round_trip() -> None:
    """#834: ``language`` is document data, not read-time state — it must round-trip."""
    original = _chunk_hit("es")

    restored = ChunkHit.from_cache_dict(original.to_cache_dict())

    assert restored.language == "es"


def test_a_cached_non_english_pool_still_skips_the_english_reranker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bug this closes: a cache hit reset ``language`` to "", which the reranker's
    three-bucket rule reads as UNKNOWN — an all-Spanish pool voted "all unknown" and the
    English cross-encoder ran on text it cannot read, overwriting a correct order.
    """
    from app.services.chat import reranker

    monkeypatch.setattr(
        reranker,
        "get_reranker",
        lambda *_a, **_kw: pytest.fail("the English reranker was invoked"),
    )
    hits = [_chunk_hit("es"), _chunk_hit("es"), _chunk_hit("es")]
    restored = [ChunkHit.from_cache_dict(h.to_cache_dict()) for h in hits]

    assert reranker.rerank("presupuesto", restored) is restored


def test_every_chunkhit_field_is_either_cached_or_documented_as_excluded() -> None:
    """The durable guard: the exclusion list can never silently grow.

    ``CACHE_EXCLUDED_FIELDS`` is asserted non-empty FIRST so this cannot pass
    vacuously against an accidentally-emptied set.
    """
    from app.services.search.chunk_retrieval import CACHE_EXCLUDED_FIELDS

    assert CACHE_EXCLUDED_FIELDS, "the exclusion list must name at least `expanded`"

    minimal = ChunkHit(file_uuid="f", file_id=1, chunk_index=0, content="x")
    cached = set(minimal.to_cache_dict())
    declared = {f.name for f in dataclasses.fields(ChunkHit)}

    assert declared - cached == set(CACHE_EXCLUDED_FIELDS)

    populated = ChunkHit(
        file_uuid="f",
        file_id=7,
        chunk_index=3,
        content="hello world",
        title="a title",
        speaker="Dana",
        start_time=1.5,
        end_time=9.5,
        score=0.75,
        language="es",
        digest_section=2,
    )
    restored = ChunkHit.from_cache_dict(populated.to_cache_dict())
    for field_name in cached:
        assert getattr(restored, field_name) == getattr(populated, field_name), (
            f"field {field_name!r} did not survive the cache round trip"
        )


# ---------------------------------------------------------------------------
# 3. The multilingual reranker arm is a MEASURED, opt-in mechanism (#453/ML1)
#
# `bge-reranker-v2-m3` (Apache-2.0) is a selectable second model behind
# `multilingual_enabled`, which defaults False everywhere nothing has wired the
# setting through yet. These tests are red against the pre-#453/ML1 `reranker.py`,
# whose `rerank()` had no `multilingual_enabled` parameter at all — a TypeError on
# the keyword argument, not a logic failure, which is exactly the point: the arm
# did not exist before this change.
# ---------------------------------------------------------------------------
def test_multilingual_enabled_false_by_default_keeps_the_skip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Calling `rerank()` with no `multilingual_enabled` argument at all — the shape
    every existing caller uses today — must behave exactly as before this arm
    existed: skip, don't guess at a keyword nobody passed."""
    from app.services.chat import reranker

    monkeypatch.setattr(
        reranker,
        "get_reranker",
        lambda *_a, **_kw: pytest.fail("no reranker should run on a Spanish pool by default"),
    )
    hits = [_hit("es"), _hit("es"), _hit("en")]

    assert reranker.rerank("presupuesto", hits) is hits


def test_multilingual_enabled_true_reranks_a_non_english_pool_with_the_multilingual_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The opt-in arm: a Spanish-majority pool is reranked, not skipped, and with
    the MULTILINGUAL model id — never the English MS MARCO one."""
    from app.core import chat_defaults
    from app.services.chat import reranker

    requested_models: list[str] = []

    class _Model:
        def predict(self, pairs):
            return [0.9, 0.1]

    def _get_reranker(model_name):
        requested_models.append(model_name)
        return _Model()

    monkeypatch.setattr(reranker, "get_reranker", _get_reranker)
    hits = [_hit("es"), _hit("es")]

    result = reranker.rerank("presupuesto", hits, multilingual_enabled=True)

    assert requested_models == [chat_defaults.CHAT_RERANKER_MODEL_MULTILINGUAL]
    assert [h.score for h in result] == [0.9, 0.1], "the Spanish pool was not reordered"


def test_multilingual_enabled_true_still_uses_the_english_model_on_an_english_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The opt-in flag only changes what happens for a non-English pool — an
    English-majority pool must keep using the English model either way, not the
    multilingual one, when the setting is on."""
    from app.core import chat_defaults
    from app.services.chat import reranker

    requested_models: list[str] = []

    class _Model:
        def predict(self, pairs):
            return [0.1, 0.9]

    def _get_reranker(model_name):
        requested_models.append(model_name)
        return _Model()

    monkeypatch.setattr(reranker, "get_reranker", _get_reranker)
    hits = [_hit("en"), _hit("en")]

    reranker.rerank("budget", hits, multilingual_enabled=True)

    assert requested_models == [chat_defaults.CHAT_RERANKER_MODEL]


def test_the_language_reaches_the_hit_from_the_index() -> None:
    """The whole skip is inert if ``ChunkHit`` never carries the field.

    ``language`` is a mapped keyword on every chunk document, but it was not among the
    ``_source`` fields requested nor a field on the dataclass — so every hit would
    have reported ``""`` and the skip would never have fired on anything.
    """
    from app.services.search.chunk_retrieval import ChunkHit

    assert "language" in ChunkHit.__dataclass_fields__, (
        "ChunkHit has no language field, so every hit votes 'unknown' and the "
        "non-English skip can never fire"
    )
