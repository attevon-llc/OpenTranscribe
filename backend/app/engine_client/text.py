"""The backend's calls to the engine's ``Text`` roles: PII, classification, reranking, sentences.

The one Python entry point to the ``Text`` roles redaction, chat and search chunking use; nothing
else builds a ``DetectPiiRequest``, a ``ClassifyRequest``, a ``RerankRequest`` or a
``SentencesRequest``, a ``StemRequest``, a ``StopwordsRequest`` or a ``WordTokensRequest``. The engine runs the models (the Presidio and spaCy
ports of RF-P1/RF-P2, GLiNER of RF-E4, the toxicity classifiers); this module only sends texts
and reads rows back.

* **Two failure kinds, kept apart.** :class:`TextUnavailableError` means the engine could not
  run the role at all: no engine registered, ``AdminService.Capacity`` unreachable or of another
  contract, the role's feature not advertised, the model not in ``loaded_models``, or the
  engine refusing with ``UNKNOWN_FEATURE`` / ``MODEL_NOT_SERVED`` (a restart with other
  roles). Nothing is ever substituted: the caller decides what "could not look" means. Any
  other failure of a call that was sent is the typed ``errors.EngineError`` and propagates.
* **Bounds are the contract's** (``engine.proto``, ``service Text``): at most
  :data:`MAX_TEXTS` texts per call, each at most :data:`MAX_CODE_POINTS` code points
  (:data:`MAX_DOCUMENT_CODE_POINTS` for ``Sentences``, whose input is a whole speaker turn).
  Longer lists are sent in several calls here; a longer text is the caller's to cut, because
  where to cut it is the caller's rule (PII chunks, toxicity truncates).
* **Raw rows.** ``detect_pii`` returns what the analyzer returned, Presidio's entity names
  and all; the app's entity mapping and filters stay with the caller, as they did when
  Presidio ran in this process.
* The call goes over the process's one ``EngineClient`` (``client.get_client``), which checks
  the contract, stamps the features and retries a refused admission (``client._TEXT_RETRY_CONFIG``).
"""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.client import engine_registered
from app.engine_client.client import get_client
from app.engine_client.errors import EngineError
from app.engine_client.errors import EngineFeatureMissingError
from app.engine_client.errors import EnginePreconditionError

#: Texts per call (``engine.proto``: "at most 64 texts ... per call").
MAX_TEXTS: Final = 64
#: Code points per text (``engine.proto``: "each at most 2,000 Unicode code points").
MAX_CODE_POINTS: Final = 2000
#: Code points per text of ``Sentences`` (``engine.proto``: a speaker turn, not a model input).
MAX_DOCUMENT_CODE_POINTS: Final = 1_000_000

#: The admission class type (``engine.proto`` ``Priority``).
Priority = pb.Priority

#: Admission classes: a person waiting, a worker's scan.
INTERACTIVE: Final = pb.PRIORITY_INTERACTIVE
BULK: Final = pb.PRIORITY_BULK

FEATURE_PII: Final = "text.pii"
FEATURE_CLASSIFY: Final = "text.classify"
FEATURE_RERANK: Final = "text.rerank"
FEATURE_SENTENCES: Final = "text.sentences"
FEATURE_LEXICAL: Final = "text.lexical"
#: Words per ``Stem`` call (``engine.proto``: "at most 10,000").
MAX_WORDS: Final = 10_000

#: ``ErrorReason`` names (without prefix) that mean "this engine does not serve that".
_NOT_SERVED_REASONS: Final = frozenset({"UNKNOWN_FEATURE", "MODEL_NOT_SERVED"})


class TextUnavailableError(EnginePreconditionError):
    """The engine cannot run this role or model at all; nothing was examined."""


@dataclass(frozen=True)
class RawSpan:
    """One analyzer row: code point offsets into the text it was found in."""

    entity: str
    start: int
    end: int
    score: float
    recognizer: str


@dataclass(frozen=True)
class PiiResult:
    """The rows of each text, in request order, and the analyzer revision that found them."""

    revision: str
    items: list[list[RawSpan]]


@dataclass(frozen=True)
class ClassifyResult:
    """Every label's score for each text, in request order, and the model revision."""

    revision: str
    items: list[dict[str, float]]


def require(feature: str, model_id: str | None = None) -> None:
    """Raise :class:`TextUnavailableError` unless the engine serves ``feature`` (and ``model_id``).

    Args:
        feature: The role's contract feature (``text.pii``, ``text.classify``).
        model_id: A model the call names, checked against ``loaded_models``.

    Raises:
        TextUnavailableError: No engine, an unreachable one, or the role or model not served.
    """
    if not engine_registered():
        raise TextUnavailableError(
            "no engine is registered on this deployment", status="FAILED_PRECONDITION"
        )
    client = get_client()
    try:
        features = client.capacity()
        models = client.served_models() if model_id is not None else frozenset()
    except EngineError as exc:
        raise TextUnavailableError(
            f"the engine could not be reached: {exc}", status=exc.status, reason=exc.reason
        ) from exc
    if feature not in features:
        raise TextUnavailableError(
            f"the engine does not serve {feature}",
            status="FAILED_PRECONDITION",
            reason="UNKNOWN_FEATURE",
        )
    if model_id is not None and model_id not in models:
        raise TextUnavailableError(
            f"the engine does not serve the model {model_id}",
            status="FAILED_PRECONDITION",
            reason="MODEL_NOT_SERVED",
        )


def detect_pii(
    texts: Sequence[str],
    *,
    ner_model_id: str | None,
    priority: Priority,
    timeout_s: float,
) -> PiiResult:
    """Presidio-compatible PII rows for each text (``Text.DetectPii``, English).

    Args:
        texts: At most ``MAX_CODE_POINTS`` code points each; any number of them.
        ner_model_id: The span model added to the recognizers (``use_ner``), or ``None``.
        priority: ``INTERACTIVE`` or ``BULK``.
        timeout_s: The gRPC deadline of each call.

    Returns:
        The rows per text, in order.

    Raises:
        TextUnavailableError: The engine cannot run PII analysis (or that span model).
        EngineError: A call that was sent failed.
    """
    require(FEATURE_PII, ner_model_id)
    revision = ""
    items: list[list[RawSpan]] = []
    for batch in _batches(texts):
        request = pb.DetectPiiRequest(texts=batch, language="en", priority=priority)
        if ner_model_id is not None:
            request.use_ner = True
            request.ner_model_id = ner_model_id
        reply = _call(get_client().detect_pii, request, timeout_s)
        _check_count(len(reply.items), len(batch), "DetectPii")
        revision = reply.pii_revision
        items.extend(
            [
                RawSpan(s.entity, int(s.start), int(s.end), float(s.score), s.recognizer)
                for s in item.spans
            ]
            for item in reply.items
        )
    return PiiResult(revision, items)


def classify(
    model_id: str, texts: Sequence[str], *, priority: Priority, timeout_s: float
) -> ClassifyResult:
    """Every label's score for each text (``Text.Classify``).

    Args:
        model_id: The classifier's Hugging Face repository id.
        texts: At most ``MAX_CODE_POINTS`` code points each; any number of them.
        priority: ``INTERACTIVE`` or ``BULK``.
        timeout_s: The gRPC deadline of each call.

    Returns:
        The label scores per text, in order.

    Raises:
        TextUnavailableError: The engine does not serve classification or that model.
        EngineError: A call that was sent failed.
    """
    require(FEATURE_CLASSIFY, model_id)
    revision = ""
    items: list[dict[str, float]] = []
    for batch in _batches(texts):
        request = pb.ClassifyRequest(model_id=model_id, texts=batch, priority=priority)
        reply = _call(get_client().classify, request, timeout_s)
        _check_count(len(reply.items), len(batch), "Classify")
        revision = reply.model_revision
        items.extend({k: float(v) for k, v in item.scores.items()} for item in reply.items)
    return ClassifyResult(revision, items)


@dataclass(frozen=True)
class RerankResult:
    """One raw logit per passage, in request order, and the model revision."""

    revision: str
    logits: list[float]


def rerank(
    model_id: str,
    query: str,
    passages: Sequence[str],
    *,
    priority: Priority,
    timeout_s: float,
) -> RerankResult:
    """Cross-encoder logits of ``(query, passage)`` pairs (``Text.Rerank``).

    Args:
        model_id: The cross-encoder's Hugging Face repository id.
        query: At most ``MAX_CODE_POINTS`` code points.
        passages: At most ``MAX_CODE_POINTS`` code points each; any number of them, sent
            ``MAX_TEXTS`` per call with the same query.
        priority: ``INTERACTIVE`` or ``BULK``.
        timeout_s: The gRPC deadline of each call.

    Returns:
        The logits, one per passage, in order.

    Raises:
        TextUnavailableError: The engine does not serve reranking or that model.
        EngineError: A call that was sent failed.
    """
    require(FEATURE_RERANK, model_id)
    _batches([query])
    revision = ""
    logits: list[float] = []
    for batch in _batches(passages):
        request = pb.RerankRequest(
            model_id=model_id, query=query, passages=batch, priority=priority
        )
        reply = _call(get_client().rerank, request, timeout_s)
        _check_count(len(reply.logits), len(batch), "Rerank")
        revision = reply.model_revision
        logits.extend(float(v) for v in reply.logits)
    return RerankResult(revision, logits)


@dataclass(frozen=True)
class SentencesResult:
    """The sentences of each text as ``(start, end)`` code point ranges, and the splitter revision."""

    revision: str
    items: list[list[tuple[int, int]]]


def sentences(
    texts: Sequence[str], language: str | None, *, priority: Priority, timeout_s: float
) -> SentencesResult:
    """Sentence ranges of each text (``Text.Sentences``, NLTK's punkt models and their fallback).

    Args:
        texts: At most ``MAX_DOCUMENT_CODE_POINTS`` code points each; any number of them.
        language: ISO 639-1 code of the text, or ``None`` when it is not known (never coerce an
            unknown language to ``"en"``: the engine reads the script of an unlabelled text).
        priority: ``INTERACTIVE`` or ``BULK``.
        timeout_s: The gRPC deadline of each call.

    Returns:
        The ranges per text, in order; a blank text has none.

    Raises:
        TextUnavailableError: The engine does not serve sentence splitting.
        EngineError: A call that was sent failed.
    """
    require(FEATURE_SENTENCES)
    revision = ""
    items: list[list[tuple[int, int]]] = []
    for batch in _batches(texts, MAX_DOCUMENT_CODE_POINTS):
        request = pb.SentencesRequest(texts=batch, language=language or "", priority=priority)
        reply = _call(get_client().sentences, request, timeout_s)
        _check_count(len(reply.items), len(batch), "Sentences")
        revision = reply.splitter_revision
        items.extend([(int(r.start), int(r.end)) for r in item.sentences] for item in reply.items)
    return SentencesResult(revision, items)


@dataclass(frozen=True)
class WordTokensResult:
    """The word tokens of each text, in request order, and the tokenizer revision."""

    revision: str
    items: list[list[str]]


def stems(
    language: str, words: Sequence[str], *, priority: Priority, timeout_s: float
) -> list[str]:
    """Snowball stems of ``words`` (``Text.Stem``), each lowercased first.

    Args:
        language: The Snowball language by its English name (``"english"``, ``"german"``...).
        words: Any number of words of at most ``MAX_CODE_POINTS`` code points each; sent
            ``MAX_WORDS`` per call.
        priority: ``INTERACTIVE`` or ``BULK``.
        timeout_s: The gRPC deadline of each call.

    Returns:
        One stem per word, in order.

    Raises:
        TextUnavailableError: The engine does not serve the lexical tools.
        EngineError: A call that was sent failed (an unknown language is ``INVALID_ARGUMENT``).
    """
    require(FEATURE_LEXICAL)
    out: list[str] = []
    for start in range(0, len(words), MAX_WORDS):
        batch = _words_batch(words[start : start + MAX_WORDS])
        request = pb.StemRequest(language=language, words=batch, priority=priority)
        reply = _call(get_client().stem, request, timeout_s)
        _check_count(len(reply.stems), len(batch), "Stem")
        out.extend(reply.stems)
    return out


def stopwords(language: str, *, priority: Priority, timeout_s: float) -> list[str]:
    """NLTK's stopword list of a language (``Text.Stopwords``), in the list's order.

    Args:
        language: The NLTK corpus name (``"english"``, ``"german"``...).
        priority: ``INTERACTIVE`` or ``BULK``.
        timeout_s: The gRPC deadline.

    Returns:
        The words.

    Raises:
        TextUnavailableError: The engine does not serve the lexical tools.
        EngineError: The call failed (a language with no list is ``INVALID_ARGUMENT``).
    """
    require(FEATURE_LEXICAL)
    request = pb.StopwordsRequest(language=language, priority=priority)
    return list(_call(get_client().stopwords, request, timeout_s).words)


def word_tokens(texts: Sequence[str], *, priority: Priority, timeout_s: float) -> WordTokensResult:
    """NLTK's ``word_tokenize`` of English texts (``Text.WordTokens``).

    Args:
        texts: At most ``MAX_DOCUMENT_CODE_POINTS`` code points each; any number of them.
        priority: ``INTERACTIVE`` or ``BULK``.
        timeout_s: The gRPC deadline of each call.

    Returns:
        The tokens per text, in order.

    Raises:
        TextUnavailableError: The engine does not serve the lexical tools.
        EngineError: A call that was sent failed.
    """
    require(FEATURE_LEXICAL)
    revision = ""
    items: list[list[str]] = []
    for batch in _batches(texts, MAX_DOCUMENT_CODE_POINTS):
        request = pb.WordTokensRequest(texts=batch, priority=priority)
        reply = _call(get_client().word_tokens, request, timeout_s)
        _check_count(len(reply.items), len(batch), "WordTokens")
        revision = reply.lexical_revision
        items.extend(list(item.words) for item in reply.items)
    return WordTokensResult(revision, items)


def _words_batch(words: Sequence[str]) -> list[str]:
    for word in words:
        if len(word) > MAX_CODE_POINTS:
            raise ValueError(f"a word of {len(word)} code points exceeds {MAX_CODE_POINTS}")
    return list(words)


def _batches(texts: Sequence[str], limit: int = MAX_CODE_POINTS) -> list[list[str]]:
    for text in texts:
        if len(text) > limit:
            raise ValueError(f"a text of {len(text)} code points exceeds {limit}")
    return [list(texts[i : i + MAX_TEXTS]) for i in range(0, len(texts), MAX_TEXTS)]


def _call[Req, Reply](send: Callable[..., Reply], request: Req, timeout_s: float) -> Reply:
    try:
        return send(request, timeout_s=timeout_s)
    except EnginePreconditionError as exc:
        # Refused for the role or the model, not for the text: as unavailable as before the call.
        if isinstance(exc, EngineFeatureMissingError) or exc.reason in _NOT_SERVED_REASONS:
            raise TextUnavailableError(str(exc), status=exc.status, reason=exc.reason) from exc
        raise


def _check_count(got: int, sent: int, rpc: str) -> None:
    # A reply that does not align 1:1 with the request cannot be attributed to its texts.
    if got != sent:
        raise EngineError(f"{rpc} answered {got} items for {sent} texts", status="INTERNAL")
