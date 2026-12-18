"""TextRank over a TF-IDF sentence-similarity matrix. No model load, no LLM, no new deps.

This is the ranking core behind the extractive digest. It uses only ``numpy`` and the
engine's lexical tools (``Text.Stopwords``, ``Text.Stem``: NLTK's stopword lists and Snowball
stemmers, in Rust), so it runs on a CPU worker in an air-gapped deployment with
``LLM_PROVIDER`` empty — which is the whole point of the no-LLM tier
(#403 **D6**).

**Determinism is a correctness property here, not a nicety.** This output feeds Stage 3's
index and therefore every before/after retrieval measurement in the epic; a digest that
varies run to run injects noise into every delta. Three specific things buy it:

- the vocabulary is an explicitly **sorted** list, never ``set`` iteration order
  (``PYTHONHASHSEED`` is unpinned, so string set order differs per worker process);
- power iteration runs to a fixed tolerance with a fixed iteration cap and a uniform
  start vector — no random restart;
- ties are broken by source position, never by ``argsort`` on scores alone.

*Rejected alternatives*, recorded so they are not re-proposed: reading the 384-float
chunk vectors back out of OpenSearch (couples digest generation to index availability
**and** to whichever embedding model is deployed — re-embedding would silently change
every digest), and loading ``sentence-transformers`` client-side (a second copy of the
model to keep in sync, and it breaks offline installs).
"""

from __future__ import annotations

import logging
import re
import unicodedata

import numpy as np

from app.engine_client import text as engine_text

logger = logging.getLogger(__name__)

#: ISO 639-1 → NLTK Snowball stemmer language. Snowball's set overlaps punkt's but is not
#: identical (no Estonian, no Slovene, no Greek, no Czech), so this is its own map rather
#: than a reuse of ``search/sentence_splitter._PUNKT_LANG_MAP``.
_SNOWBALL_LANG_MAP: dict[str, str] = {
    "ar": "arabic",
    "da": "danish",
    "nl": "dutch",
    "en": "english",
    "fi": "finnish",
    "fr": "french",
    "de": "german",
    "hu": "hungarian",
    "it": "italian",
    "no": "norwegian",
    "pt": "portuguese",
    "ro": "romanian",
    "ru": "russian",
    "es": "spanish",
    "sv": "swedish",
}

#: ISO 639-1 → NLTK stopword corpus name.
#:
#: Widened (#453/ML3) from the 17 Snowball+el/tr entries to every OTHER corpus actually
#: present in the engine's embedded lists (``engine/crates/ot-engine-text/src/native/lexical/
#: stopwords/``; do not add an entry without checking the list is really there). None of
#: these 14 have a Snowball stemmer, so :func:`tokenize` leaves their tokens unstemmed —
#: correct, not a bug: stopword removal and stemming are independent capabilities.
#:
#: **Two of the 16 unused corpora are deliberately NOT mapped, with the reason kept
#: here rather than silently omitted:**
#: - ``chinese`` (``zh``) — a no-space script. ``_TOKEN_RE`` above is a whitespace/
#:   punctuation-delimited word tokenizer; over unsegmented CJK text it matches one
#:   token per contiguous run of ideographs (an entire sentence, typically), so a
#:   stopword *corpus* keyed on individual words would filter nothing and imply a
#:   support level that isn't there. Fixing that needs a real CJK segmenter, which is
#:   explicitly deferred (a new model/dependency violates the no-new-models-on-a-laptop
#:   rule) — decline-with-disclosure here rather than pretend. ``chat/recurrence.py``
#:   declines the same set of no-space scripts (``NO_SPACE_LANGUAGES`` — zh, ja, ko,
#:   th, lo, km, my) for the identical reason; neither ``ja`` nor ``ko`` has an NLTK
#:   stopword corpus at all, so only ``zh`` is a live decision here.
#: - ``hinglish`` — NLTK's corpus is code-mixed Hindi/English chat-register stopwords,
#:   not a standalone language's stopword list, and has no ISO 639-1 code of its own.
#:   Mapping it to ``hi`` would assert real Hindi support (WhisperX/UI both treat "hi"
#:   as Hindi) from a corpus that is not that.
_STOPWORD_LANG_MAP: dict[str, str] = dict(
    _SNOWBALL_LANG_MAP,
    el="greek",
    tr="turkish",
    sq="albanian",
    az="azerbaijani",
    eu="basque",
    be="belarusian",
    bn="bengali",
    ca="catalan",
    he="hebrew",
    id="indonesian",
    kk="kazakh",
    ne="nepali",
    sl="slovene",
    tg="tajik",
    ta="tamil",
    uz="uzbek",
)


def _combining_mark_ranges(limit: int = 0x10000) -> str:
    r"""Return ``\uXXXX-\uYYYY`` regex ranges covering every BMP combining mark.

    That is every codepoint whose Unicode general category is ``Mn`` (nonspacing mark) or
    ``Mc`` (spacing combining mark), collapsed into contiguous runs.

    ``[^\W\d_]`` — the class ``_TOKEN_RE`` used before this fix — is Python's word
    class minus digits and underscore, and a combining mark is not a member: Python
    classifies ``\w`` from the same general-category table this function reads, and
    Mn/Mc are neither letters nor digits. So a base consonant followed by its own
    combining vowel or tone sign (Thai ``ก`` + ``ั``, Devanagari ``क`` + ``ि``) tokenized
    as two separate one-character matches — TextRank then scored fragments of a single
    grapheme as if they were independent words, corrupting both the digest and the
    keyphrase extraction for every language written this way.

    Computed once at import from ``unicodedata`` rather than hand-listing script
    blocks (contrast ``search/sentence_splitter._NO_SPACE_SCRIPT``, which deliberately
    IS a hand-picked script list for a different problem — scriptio-continua word
    counting): a general-category sweep covers every combining script, not only the
    two exercised by this fix's tests. Bounded to the BMP — combining marks in the
    supplementary planes are historic/rare scripts this app has no other support for,
    and scanning the full 0x110000 codepoint space would cost proportionally more at
    every import for no realistic gain.
    """
    ranges: list[tuple[int, int]] = []
    start: int | None = None
    for cp in range(limit):
        is_mark = unicodedata.category(chr(cp)) in ("Mn", "Mc")
        if is_mark and start is None:
            start = cp
        elif not is_mark and start is not None:
            ranges.append((start, cp - 1))
            start = None
    if start is not None:
        ranges.append((start, limit - 1))
    return "".join(f"\\u{a:04x}-\\u{b:04x}" if a != b else f"\\u{a:04x}" for a, b in ranges)


#: A "letter" for tokenizing purposes: a word character (minus digits/underscore) OR
#: a combining mark attached to one — see :func:`_combining_mark_ranges`. Alternation,
#: not a single negated bracket expression: unioning positive mark ranges INTO a
#: negated class (``[^\W\d_ั...]``) would EXCLUDE them instead of including them,
#: since a negated bracket expression matches "none of these", so the two pieces have
#: to be separate alternatives that are then unioned by `|`.
_MARK_RANGES = _combining_mark_ranges()
_LETTER = rf"(?:[^\W\d_]|[{_MARK_RANGES}])"

#: Word characters (letters plus their combining marks) plus intra-word apostrophes;
#: digits kept ("Q3", "2026").
_TOKEN_RE = re.compile(rf"{_LETTER}+(?:'{_LETTER}+)?|\d+(?:[.,]\d+)*", re.UNICODE)

#: Deadline of one lexical call.
_ENGINE_TIMEOUT_S = 30.0
#: Stems already asked for, by ``(Snowball language, word)``: a stem is a pure function of both,
#: and a digest asks for the same few thousand words over and over.
_stem_cache: dict[tuple[str, str], str] = {}
_STEM_CACHE_MAX = 200_000
_stopword_cache: dict[str, frozenset[str]] = {}


def stopwords_for(language: str) -> frozenset[str]:
    """NLTK stopwords for *language* plus (English) transcript filler, English as the default.

    The list comes from the engine (``Text.Stopwords``) and is cached per process. There is no
    substitute list: ``keyphrases.py`` splits *on* stopwords to find candidate boundaries, so an
    empty or partial set silently yields no phrases, and a digest with stopwords left in its
    TF-IDF is worse; a deployment without the engine fails loudly instead.

    Raises:
        TextUnavailableError: The engine does not serve the lexical tools.
    """
    if language in _stopword_cache:
        return _stopword_cache[language]

    from app.services.summaries.text_preprocessing import TRANSCRIPT_FILLER

    corpus_name = _STOPWORD_LANG_MAP.get(language, "english")
    words = set(
        engine_text.stopwords(corpus_name, priority=engine_text.BULK, timeout_s=_ENGINE_TIMEOUT_S)
    )
    if corpus_name == "english":
        words |= set(TRANSCRIPT_FILLER)

    resolved = frozenset(words)
    _stopword_cache[language] = resolved
    return resolved


def _stems(language: str, words: list[str]) -> list[str]:
    """Snowball stems of lowercase *words*, one engine call for those not stemmed before.

    Args:
        language: An ISO 639-1 code in ``_SNOWBALL_LANG_MAP``.
        words: Lowercase words.

    Returns:
        One stem per word, in order.
    """
    snowball = _SNOWBALL_LANG_MAP[language]
    missing = list(dict.fromkeys(w for w in words if (snowball, w) not in _stem_cache))
    if missing:
        if len(_stem_cache) + len(missing) > _STEM_CACHE_MAX:
            _stem_cache.clear()
        stems = engine_text.stems(
            snowball, missing, priority=engine_text.BULK, timeout_s=_ENGINE_TIMEOUT_S
        )
        _stem_cache.update(zip(((snowball, w) for w in missing), stems, strict=True))
    return [_stem_cache[(snowball, w)] for w in words]


def tokenize(text: str, language: str = "en", *, stem: bool = True) -> list[str]:
    """Lowercase, stopword-filtered, optionally stemmed content tokens.

    Args:
        text: Raw sentence text.
        language: ISO 639-1 code.
        stem: Apply the Snowball stemmer. Off for keyphrase surface forms, on for
            similarity scoring, where "budget"/"budgets" must be the same feature.

    Returns:
        Tokens in source order. Order is preserved (not deduplicated) because term
        frequency is what TF-IDF weights.
    """
    stops = stopwords_for(language)
    tokens = [t.lower() for t in _TOKEN_RE.findall(text)]
    tokens = [t for t in tokens if len(t) > 1 and t not in stops]
    if not stem:
        return tokens
    if language not in _SNOWBALL_LANG_MAP:
        return tokens
    return _stems(language, tokens)


def tfidf_matrix(documents: list[list[str]]) -> np.ndarray:
    """L2-normalised TF-IDF matrix, one row per document.

    Args:
        documents: Tokenised documents (here: sentences).

    Returns:
        ``(n_documents, n_vocab)`` float64 array. Empty documents give all-zero rows,
        which the similarity step handles as "similar to nothing".
    """
    if not documents:
        return np.zeros((0, 0), dtype=np.float64)

    # sorted(), not set iteration: PYTHONHASHSEED is unpinned in the workers, so set
    # order for strings differs per process and the column layout — and therefore the
    # floating-point sums — would differ run to run.
    vocabulary = sorted({token for doc in documents for token in doc})
    if not vocabulary:
        return np.zeros((len(documents), 0), dtype=np.float64)
    index = {token: i for i, token in enumerate(vocabulary)}

    counts = np.zeros((len(documents), len(vocabulary)), dtype=np.float64)
    for row, doc in enumerate(documents):
        for token in doc:
            counts[row, index[token]] += 1.0

    n_docs = len(documents)
    document_frequency = np.count_nonzero(counts, axis=0)
    # Smoothed IDF, the scikit-learn spelling, so a term present in every sentence keeps
    # a small non-zero weight instead of annihilating the row.
    idf = np.log((1.0 + n_docs) / (1.0 + document_frequency)) + 1.0

    tfidf = counts * idf
    norms = np.linalg.norm(tfidf, axis=1, keepdims=True)
    np.divide(tfidf, norms, out=tfidf, where=norms > 0)
    return np.asarray(tfidf, dtype=np.float64)


def similarity_matrix(tfidf: np.ndarray) -> np.ndarray:
    """Cosine similarity between rows, self-similarity zeroed.

    Rows are already L2-normalised, so the dot product *is* the cosine. Negative values
    are impossible (TF-IDF is non-negative), so no clipping is needed.
    """
    if tfidf.size == 0:
        return np.zeros((tfidf.shape[0], tfidf.shape[0]), dtype=np.float64)
    similarity = np.asarray(tfidf @ tfidf.T, dtype=np.float64)
    np.fill_diagonal(similarity, 0.0)
    return similarity


def textrank(
    similarity: np.ndarray,
    *,
    damping: float = 0.85,
    max_iterations: int = 200,
    tolerance: float = 1e-10,
) -> np.ndarray:
    """PageRank over a sentence-similarity graph.

    Args:
        similarity: Square non-negative matrix with a zero diagonal.
        damping: Standard PageRank damping factor.
        max_iterations: Hard cap; convergence is typically <50 iterations.
        tolerance: L1 change below which iteration stops.

    Returns:
        A rank vector summing to 1. A sentence disconnected from every other (all-zero
        row — e.g. one made entirely of stopwords) keeps the uniform teleport mass
        rather than dropping to zero, so it can still be selected when it is all there is.
    """
    n = similarity.shape[0]
    if n == 0:
        return np.zeros(0, dtype=np.float64)
    if n == 1:
        return np.ones(1, dtype=np.float64)

    row_sums = similarity.sum(axis=1, keepdims=True)
    transition = np.divide(similarity, row_sums, out=np.zeros_like(similarity), where=row_sums > 0)
    # Dangling rows redistribute uniformly, the textbook fix; without it their mass
    # leaks out of the system and the ranks stop summing to 1.
    dangling = row_sums.ravel() == 0.0
    if dangling.any():
        transition[dangling, :] = 1.0 / n

    rank = np.full(n, 1.0 / n, dtype=np.float64)
    teleport = (1.0 - damping) / n
    for _ in range(max_iterations):
        updated = teleport + damping * (transition.T @ rank)
        if np.abs(updated - rank).sum() < tolerance:
            rank = updated
            break
        rank = updated

    total = rank.sum()
    return rank / total if total > 0 else np.full(n, 1.0 / n, dtype=np.float64)


def rank_sentences(sentences: list[str], language: str = "en") -> np.ndarray:
    """Convenience: tokenise, build TF-IDF, and TextRank in one call."""
    return textrank(similarity_matrix(tfidf_matrix([tokenize(s, language) for s in sentences])))
