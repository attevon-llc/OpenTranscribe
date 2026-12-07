"""A fake engine ``Text`` service for the redaction tests: the client surface, no models.

The redaction detectors run in the engine (``Text.DetectPii``, ``Text.Classify``) and so does
search chunking's sentence splitting (``Text.Sentences``); they reach it through ``app.engine_client.text``, which asks the process's ``EngineClient`` for capacity,
served models and the two calls. :class:`FakeTextEngine` answers that same surface, so every
test still exercises the real request building, model checks and reply mapping in
``engine_client.text`` and the real filtering in ``pii_engine`` / ``toxicity``. It is a test
fixture only; production code has no fake path.

The scripted analyzer answers the way the measured detector does for the PII the tests use:
emails, US phone numbers, SSNs, card numbers and a fixed list of names. It reproduces the one
property tests rely on: ``en_core_web_sm`` reports a distinct ``PERSON`` **once per document**
(per text of a call), which is why detection runs once per snippet / summary leaf. A batched
caller loses the later mentions here exactly as it did against the real model.

The scripted splitter cuts after ``.``, ``!``, ``?`` and the CJK and Devanagari terminators, and
keeps the title abbreviations of :data:`ABBREVIATIONS` inside their sentence. It is a stand-in for
the shape of the call, not for punkt: that the real splitter equals NLTK is proven by the Rust
goldens (``engine/crates/ot-engine-text/tests/sentences_goldens.rs``).

That the REAL analyzer finds real entities is proven against the engine itself, by the
integration tests (``tests/integration/test_redaction_engine_live.py``).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path

import pytest

from app.core import redaction_defaults
from app.engine_client import errors
from app.engine_client._gen import engine_pb2 as pb

#: Names the scripted analyzer tags ``PERSON`` (first mention per text only).
KNOWN_NAMES = ("Talia Yarrow", "Jane Doe", "John Smith", "Maria Garcia", "Ana")

PII_REVISION = "ot-pii-1+presidio-analyzer-2.2.366+en_core_web_sm-3.8.0"

_PATTERNS: tuple[tuple[str, re.Pattern[str], float], ...] = (
    ("EMAIL_ADDRESS", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"), 1.0),
    ("US_SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), 0.85),
    ("PHONE_NUMBER", re.compile(r"(?<![\d-])(?:\(\d{3}\)\s?|\d{3}[-. ])\d{3}-\d{4}\b"), 0.75),
    ("CREDIT_CARD", re.compile(r"\b(?:\d{4}[ -]){3}\d{4}\b"), 1.0),
)

Row = tuple[str, int, int, float]

#: Abbreviations the scripted splitter does not cut after.
ABBREVIATIONS = ("Dr.", "Mr.", "Mrs.", "Ms.", "Prof.", "St.")

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|(?<=[。！？…‥।॥])\s*")


def scripted_sentences(text: str) -> list[tuple[int, int]]:
    """Code point ranges of the sentences of ``text`` (see the module docstring)."""
    spans: list[tuple[int, int]] = []
    start = 0
    for match in [*_SENTENCE_END.finditer(text), None]:
        end = len(text) if match is None else match.start()
        if match is not None and text[start:end].endswith(ABBREVIATIONS):
            continue
        if text[start:end].strip():
            spans.append((start, end))
        if match is not None:
            start = match.end()
    return spans


#: The lists the engine embeds (NLTK's corpus files, committed with the engine): the fake serves
#: the real lists, so the callers' tests see the words the real engine returns.
STOPWORD_DIR = (
    Path(__file__).resolve().parents[3]
    / "engine/crates/ot-engine-text/src/native/lexical/stopwords"
)


def real_stopwords(language: str) -> list[str]:
    """NLTK's list of ``language`` as the engine embeds it, in its order (blank lines dropped)."""
    lines = (STOPWORD_DIR / f"{language}.txt").read_text(encoding="utf-8").splitlines()
    return [line for line in lines if line.strip()]


#: Suffixes the stand-in stemmer strips, longest first, per Snowball language.
_SCRIPTED_SUFFIXES = {
    "english": ("ing", "al", "es", "ed", "s"),
    "spanish": ("ando", "amos", "ar", "o", "s"),
    "arabic": ("ات", "ون", "ة"),
}


def scripted_stem(language: str, word: str) -> str:
    """A stand-in stemmer: lowercase, then drop one suffix of the language's short list.

    The real Snowball stems are the engine's Rust goldens' job; this keeps what the callers'
    tests need: a stem is lowercase, shorter than its word, and depends on the language.
    """
    word = word.lower()
    for suffix in _SCRIPTED_SUFFIXES.get(language, ("s",)):
        if word.endswith(suffix) and len(word) > len(suffix) + 2:
            return word[: -len(suffix)]
    return word


_WORD_TOKEN = re.compile(r"n't|'\w+|\w+(?:[.,]\w+)*|[^\w\s]")


def scripted_word_tokens(text: str) -> list[str]:
    """A stand-in tokenizer: words, clitics and single punctuation marks."""
    return _WORD_TOKEN.findall(text)


def scripted_pii(text: str) -> list[Row]:
    """The rows the analyzer returns for ``text`` (see the module docstring)."""
    rows: list[Row] = []
    for entity, pattern, score in _PATTERNS:
        rows.extend((entity, m.start(), m.end(), score) for m in pattern.finditer(text))
    for name in KNOWN_NAMES:
        match = re.search(rf"\b{re.escape(name)}\b", text)
        if match:
            rows.append(("PERSON", match.start(), match.end(), 0.85))
    return sorted(rows, key=lambda r: (r[1], r[2]))


def benign_scores(model_id: str, text: str) -> dict[str, float]:
    """toxic-bert's six labels, all low: a clean segment."""
    labels = ("toxic", "severe_toxic", "obscene", "threat", "insult", "identity_hate")
    return dict.fromkeys(labels, 0.01)


@dataclass
class FakeTextEngine:
    """The ``EngineClient`` surface ``engine_client.text`` uses, scripted.

    Attributes:
        analyzer: Rows per text for ``DetectPii``; raising makes the call fail (INTERNAL).
        classifier: Scores per text for ``Classify``; raising makes the call fail (INTERNAL).
        features: What ``AdminService.Capacity`` advertises.
        models: ``loaded_models``.
        unreachable: Capacity fails as an engine that is down does.
        pii_requests / classify_requests: Every call, with its deadline.
    """

    analyzer: Callable[[str], list[Row]] = scripted_pii
    classifier: Callable[[str, str], dict[str, float]] = benign_scores
    features: set[str] = field(
        default_factory=lambda: {
            "text.pii",
            "text.classify",
            "text.sentences",
            "text.lexical",
        }
    )
    models: set[str] = field(
        default_factory=lambda: {
            redaction_defaults.REDACTION_TOXICITY_MODEL_EN,
            redaction_defaults.REDACTION_TOXICITY_MODEL_MULTI,
        }
    )
    unreachable: bool = False
    splitter: Callable[[str], list[tuple[int, int]]] = scripted_sentences
    pii_requests: list[tuple[pb.DetectPiiRequest, float]] = field(default_factory=list)
    classify_requests: list[tuple[pb.ClassifyRequest, float]] = field(default_factory=list)
    sentences_requests: list[tuple[pb.SentencesRequest, float]] = field(default_factory=list)
    stemmer: Callable[[str, str], str] = scripted_stem
    stopword_lists: Callable[[str], list[str]] = real_stopwords
    tokenizer: Callable[[str], list[str]] = scripted_word_tokens
    stem_requests: list[tuple[pb.StemRequest, float]] = field(default_factory=list)
    stopwords_requests: list[tuple[pb.StopwordsRequest, float]] = field(default_factory=list)
    word_tokens_requests: list[tuple[pb.WordTokensRequest, float]] = field(default_factory=list)

    def capacity(self) -> frozenset[str]:
        if self.unreachable:
            raise errors.EngineUnavailableError("connection refused", status="UNAVAILABLE")
        return frozenset(self.features)

    def served_models(self) -> frozenset[str]:
        self.capacity()
        return frozenset(self.models)

    def detect_pii(self, request: pb.DetectPiiRequest, *, timeout_s: float) -> pb.DetectPiiResponse:
        self.pii_requests.append((request, timeout_s))
        try:
            items = [self.analyzer(text) for text in request.texts]
        except Exception as exc:  # the engine answers INTERNAL for a failed analysis
            raise errors.EngineInternalError(str(exc), status="INTERNAL") from exc
        return pb.DetectPiiResponse(
            pii_revision=PII_REVISION,
            items=[
                pb.TextSpans(
                    spans=[
                        pb.TextSpan(start=s, end=e, entity=ent, score=sc, recognizer="fake")
                        for ent, s, e, sc in rows
                    ]
                )
                for rows in items
            ],
        )

    def classify(self, request: pb.ClassifyRequest, *, timeout_s: float) -> pb.ClassifyResponse:
        self.classify_requests.append((request, timeout_s))
        try:
            items = [self.classifier(request.model_id, text) for text in request.texts]
        except Exception as exc:
            raise errors.EngineInternalError(str(exc), status="INTERNAL") from exc
        return pb.ClassifyResponse(
            model_revision="fake", items=[pb.LabelScores(scores=s) for s in items]
        )

    def sentences(self, request: pb.SentencesRequest, *, timeout_s: float) -> pb.SentencesResponse:
        self.sentences_requests.append((request, timeout_s))
        try:
            items = [self.splitter(text) for text in request.texts]
        except Exception as exc:
            raise errors.EngineInternalError(str(exc), status="INTERNAL") from exc
        return pb.SentencesResponse(
            splitter_revision="fake-punkt",
            items=[
                pb.TextSentences(sentences=[pb.CodePointRange(start=a, end=b) for a, b in spans])
                for spans in items
            ],
        )

    def stem(self, request: pb.StemRequest, *, timeout_s: float) -> pb.StemResponse:
        self.stem_requests.append((request, timeout_s))
        return pb.StemResponse(
            lexical_revision="fake-lexical",
            stems=[self.stemmer(request.language, w) for w in request.words],
        )

    def stopwords(self, request: pb.StopwordsRequest, *, timeout_s: float) -> pb.StopwordsResponse:
        self.stopwords_requests.append((request, timeout_s))
        return pb.StopwordsResponse(
            lexical_revision="fake-lexical", words=self.stopword_lists(request.language)
        )

    def word_tokens(
        self, request: pb.WordTokensRequest, *, timeout_s: float
    ) -> pb.WordTokensResponse:
        self.word_tokens_requests.append((request, timeout_s))
        return pb.WordTokensResponse(
            lexical_revision="fake-lexical",
            items=[pb.TextWords(words=self.tokenizer(t)) for t in request.texts],
        )

    @property
    def pii_texts(self) -> list[str]:
        """Every text sent to ``DetectPii``, in order."""
        return [text for request, _ in self.pii_requests for text in request.texts]


def install_fake_text_engine(
    monkeypatch: pytest.MonkeyPatch, engine: FakeTextEngine | None = None
) -> FakeTextEngine:
    """Point ``engine_client.text`` at ``engine`` (a new default one when omitted)."""
    from app.engine_client import text as text_client

    engine = engine or FakeTextEngine()
    monkeypatch.setattr(text_client, "engine_registered", lambda: True)
    monkeypatch.setattr(text_client, "get_client", lambda: engine)
    return engine


def install_no_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """A deployment with no engine registered: every detector call is unavailable."""
    from app.engine_client import text as text_client

    monkeypatch.setattr(text_client, "engine_registered", lambda: False)


@pytest.fixture
def fake_text_engine(monkeypatch: pytest.MonkeyPatch) -> FakeTextEngine:
    """An engine serving PII analysis and both toxicity models, with the scripted analyzer."""
    return install_fake_text_engine(monkeypatch)
