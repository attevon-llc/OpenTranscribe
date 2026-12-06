"""Sentence splitting and word counting shared by the chunker and the digest.

``split_into_sentences`` is public on purpose: the transcript chunker and the LLM chunker must
split identically. The splitting itself runs in the engine (``Text.Sentences``: NLTK's punkt
models, which ``ot-engine-assemble`` ports, and the fallback for scripts punkt cannot read, in
``ot-engine-text``'s ``native/punkt``); this module only sends the text and cuts it by the ranges
that come back. Word counting is plain string work and stays here.
"""

import re

from app.engine_client import text as engine_text

#: Deadline of one ``Text.Sentences`` call. Punkt reads a lecture-length turn in well under a
#: second; this bounds a stuck engine, not the work.
SENTENCES_TIMEOUT_S = 120.0

#: How far back from a window's end a cut looks for whitespace, in code points.
_WINDOW_SLACK = 10_000

# Scripts written WITHOUT spaces between words ("scriptio continua"): CJK
# ideographs, kana, and the Thai/Lao/Khmer/Myanmar families. Deliberately EXCLUDES
# Hangul — Korean is written with spaces, so counting it per-character would make
# Korean chunks several times smaller than every other language's.
_NO_SPACE_SCRIPT = (
    "぀-ヿ"  # hiragana + katakana
    "㐀-䶿"  # CJK ext A
    "一-鿿"  # CJK unified
    "豈-﫿"  # CJK compatibility
    "ｦ-ﾟ"  # halfwidth katakana
    "฀-๿"  # Thai
    "຀-໿"  # Lao
    "က-႟"  # Myanmar
    "ក-៿"  # Khmer
)
_NO_SPACE_CHAR_RE = re.compile(f"[{_NO_SPACE_SCRIPT}]")

#: One "word" for sizing purposes: either a single scriptio-continua character, or
#: a run of anything else that is not whitespace. Chunk budgets are expressed in
#: words, and ``str.split()`` reports a 10,000-character Chinese transcript as
#: **one word** — so every size check passed and the whole transcript became a
#: single chunk (issue #448). Counting each CJK character as a word is slightly
#: conservative (a character is nearer a syllable than a word), which errs toward
#: chunks that fit the embedding model's window rather than ones that overflow it.
_WORD_SPAN_RE = re.compile(f"[{_NO_SPACE_SCRIPT}]|[^\\s{_NO_SPACE_SCRIPT}]+")


def count_words(text: str) -> int:
    """Count words for chunk sizing, correctly for scripts written without spaces.

    Args:
        text: The text to measure.

    Returns:
        Number of word-equivalents. For Latin/Cyrillic/Hangul text this equals
        ``len(text.split())``; for CJK/Thai it counts characters, which
        ``str.split()`` cannot do because there is nothing to split on.
    """
    return len(_WORD_SPAN_RE.findall(text))


def _word_spans(text: str) -> list[tuple[int, int]]:
    """Return ``(start, end)`` offsets of each word-equivalent in *text*.

    Slicing the ORIGINAL string by these offsets preserves its spacing. The
    alternative — ``" ".join(text.split()[i:j])`` — inserts a space between every
    character of a Chinese chunk, corrupting both what the user reads and what
    the embedding model receives.
    """
    return [m.span() for m in _WORD_SPAN_RE.finditer(text)]


def _sentence_joiner(text: str) -> str:
    """The separator to rejoin sentences of *text* with.

    Empty for scriptio continua. The sentences were produced by splitting a
    string that had no spaces in it, so rejoining them with `" "` inserts
    separators the original never had — visible to the reader as
    ``产品。 达娜`` and fed to the embedding model as different text than was
    indexed elsewhere.
    """
    return "" if _NO_SPACE_CHAR_RE.search(text) else " "


def _windows(text: str) -> list[str]:
    """Pieces of *text*, each within the engine's per-text bound.

    A speaker turn is nowhere near the bound (a million code points is about a day of speech),
    so this is one piece in practice. A longer text is cut at the last whitespace within
    ``_WINDOW_SLACK`` code points of the bound, so a cut falls between words; a sentence that
    spans a cut is two sentences.
    """
    limit = engine_text.MAX_DOCUMENT_CODE_POINTS
    pieces: list[str] = []
    start = 0
    while len(text) - start > limit:
        end = start + limit
        cut = max(
            text.rfind(" ", end - _WINDOW_SLACK, end), text.rfind("\n", end - _WINDOW_SLACK, end)
        )
        end = cut + 1 if cut > start else end
        pieces.append(text[start:end])
        start = end
    pieces.append(text[start:])
    return pieces


def split_into_sentences(text: str, language: str | None = "en") -> list[str]:
    """Split text into sentences in the engine (``Text.Sentences``).

    **Public, and it has to be.** The transcript chunker and ``llm_chunking`` split text the same
    way, so the index's chunk boundaries and the summary's section boundaries stay the SAME
    boundaries. ``test_compose_sentence_splitter_mounts`` also derives which workers import this
    name by walking the import graph outward from it, so privatising it silently empties that
    check.

    Args:
        text: Input text to split.
        language: ISO 639-1 language code (e.g. "en", "de", "fr"), or ``None`` when the caller
            genuinely does not know it. Pass ``None``, not a coerced ``"en"``: the engine reads
            the script of a text whose language it was not told (issue #448), and the label
            "en" would send a Chinese transcript to the English model, which returns it as one
            sentence.

    Returns:
        List of sentence strings; empty for blank text.

    Raises:
        TextUnavailableError: No engine serves sentence splitting. Nothing is substituted: a
            second splitter would put chunk boundaries in the index that depend on which one ran.
        EngineError: The call failed.
    """
    if not text or not text.strip():
        return []
    sentences: list[str] = []
    for piece in _windows(text):
        reply = engine_text.sentences(
            [piece], language, priority=engine_text.BULK, timeout_s=SENTENCES_TIMEOUT_S
        )
        sentences.extend(piece[a:b] for a, b in reply.items[0])
    return sentences
