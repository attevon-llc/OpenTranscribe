"""Corpus-neutral NXT word reading for AMI and ICSI references.

Both corpora store one ``<meeting>.<channel>.words.xml`` per channel plus a segments file whose
``<nite:child href="...#id(a)..id(b)">`` ranges say which words belong to which segment. This
module walks those ranges, drops punctuation, re-joins clitics and hyphenated words, and returns
one globally time-ordered word list.

The XML parsing is delegated to ``app.scripts.corpus_injection.nxt.parse_nxt`` (the repo's one
trusted stdlib-parser site). The token and segment rules are ported from
``/mnt/nas/datasets/speech/tools/build_references.py`` (outside any git repo; attribution kept
here), which produced the reference RTTMs and transcripts, so the word lists and those references
describe the same speech.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from parity._reuse import nxt_module

NITE_ID = '{http://nite.sourceforge.net/}id'
_HREF_ID = re.compile(r'id\(([^)]*)\)')


@dataclass(slots=True)
class Token:
    """One ``<w>`` element: surface text, optional times and how it glues to its neighbours."""

    text: str
    start: float | None
    end: float | None
    glue_left: bool = False
    glue_right: bool = False


@dataclass(slots=True)
class SegmentWords:
    """Words of one NXT segment with its speaker and start time."""

    speaker: str
    start: float | None
    words: list[dict[str, Any]]


TokenFactory = Callable[[Any], Token]


def parse_time(value: str | None) -> float | None:
    """NXT times are decimal seconds; ICSI leaves them empty on untimed sounds and words."""
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def read_tokens(
    words_path: Path, make_token: TokenFactory
) -> tuple[list[str], dict[str, Token | None]]:
    """Element ids in file order, and id -> Token (``None`` for non-``<w>`` elements)."""
    root = nxt_module().parse_nxt(words_path)
    order: list[str] = []
    tokens: dict[str, Token | None] = {}
    for el in root:
        nid = el.get(NITE_ID)
        if nid is None:
            continue
        order.append(nid)
        tokens[nid] = make_token(el) if el.tag.split('}')[-1] == 'w' else None
    return order, tokens


def _has_word_chars(text: str) -> bool:
    return any(ch.isalnum() for ch in text)


def join_tokens(tokens: list[Token]) -> list[dict[str, Any]]:
    """Collapse a segment's tokens into words ``{w, start, end}``.

    Punctuation-only tokens are dropped; a clitic (``'re``) re-attaches to the word before it, and
    a hyphen that glues on both sides makes the next word attach as well (``Yes - sir``).
    """
    out: list[dict[str, Any]] = []
    join_next = False
    for tok in tokens:
        if not _has_word_chars(tok.text):
            join_next = join_next or (tok.glue_left and tok.glue_right)
            continue
        attach = out and (tok.glue_left or join_next)
        if attach:
            prev = out[-1]
            joiner = '-' if join_next and not tok.glue_left else ''
            prev['w'] += joiner + tok.text
            if prev['start'] is None:
                prev['start'] = tok.start
            if tok.end is not None:
                prev['end'] = tok.end
        else:
            out.append({'w': tok.text, 'start': tok.start, 'end': tok.end})
        join_next = False
    return out


def read_segments(
    segments_path: Path,
    words_path: Path,
    make_token: TokenFactory,
    segment_info: Callable[[Any], tuple[float | None, str | None]],
    default_speaker: str,
) -> list[SegmentWords]:
    """Words per segment, following each segment's ``href`` id ranges into the words file.

    ``segment_info(element)`` returns ``(segment_start, speaker_override)``. Words not covered by
    any segment are not part of the reference (the reference transcripts skip them too).
    """
    order, tokens = read_tokens(words_path, make_token)
    index = {nid: i for i, nid in enumerate(order)}
    out: list[SegmentWords] = []
    for el in nxt_module().parse_nxt(segments_path):
        if el.tag.split('}')[-1] != 'segment':
            continue
        start, speaker = segment_info(el)
        seg_tokens: list[Token] = []
        for child in el:
            href = child.get('href') or ''
            ids = _HREF_ID.findall(href) if href.startswith(words_path.name) else []
            if not ids:
                continue
            for i in range(index[ids[0]], index[ids[-1]] + 1):
                tok = tokens[order[i]]
                if tok is not None:
                    seg_tokens.append(tok)
        words = join_tokens(seg_tokens)
        if words:
            out.append(SegmentWords(speaker or default_speaker, start, words))
    return out


def order_words(segments: list[SegmentWords]) -> list[dict[str, Any]]:
    """One list across all speakers, ordered by word start.

    An untimed word takes the start of the word before it in its segment (the segment start if
    it is first), and ties keep segment-then-word order, so ``um`` stays next to its neighbours.
    """
    keyed: list[tuple[float, int, dict[str, Any]]] = []
    seq = 0
    for seg in sorted(segments, key=lambda s: (s.start is None, s.start or 0.0, s.speaker)):
        carry = seg.start if seg.start is not None else 0.0
        for word in seg.words:
            key = word['start'] if word['start'] is not None else carry
            carry = key
            keyed.append((key, seq, {**word, 'speaker': seg.speaker}))
            seq += 1
    keyed.sort(key=lambda item: (item[0], item[1]))
    return [word for _, _, word in keyed]


def reference_doc(
    recording_id: str,
    corpus: str,
    words: list[dict[str, Any]],
    turns_rttm: str,
    duration_s: float,
) -> dict[str, Any]:
    """Assemble an ``ot-parity-ref/v1`` document; the scored region is the audio extent.

    A word whose end precedes its start is corrupt annotation (one word in the whole AMI+ICSI
    set, ``EN2006a`` 2162.31 -> 2160.39); its end is dropped to ``null`` so the start still scores.
    """
    for w in words:
        if w['start'] is not None and w['end'] is not None and w['end'] < w['start']:
            w['end'] = None
    return {
        'schema': 'ot-parity-ref/v1',
        'recording_id': recording_id,
        'corpus': corpus,
        'words': [
            {'w': w['w'], 'start': w['start'], 'end': w['end'], 'speaker': w['speaker']}
            for w in words
        ],
        'turns_rttm': turns_rttm,
        'scored_region': [0.0, duration_s],
    }
