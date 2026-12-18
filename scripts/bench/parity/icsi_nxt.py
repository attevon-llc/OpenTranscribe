"""ICSI NXT annotations -> ``ot-parity-ref/v1``.

Layout (``ICSI_plus_NXT/ICSIplus``): ``Words/<m>.<A-F...>.words.xml`` and
``Segments/<m>.<channel>.segs.xml``. A channel can carry more than one participant, so the global
participant id (``mn017``) comes from each segment's ``participant`` attribute; the channel letter
is only the fallback. Word class ``c=`` drives the glue rules (ported from ``build_references.py``).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

from parity.nxt_words import (
    SegmentWords,
    Token,
    order_words,
    parse_time,
    read_segments,
    reference_doc,
)

_CLITIC = re.compile(r"'(re|m|ll|ve|d|s|t)", re.IGNORECASE)
_GLUE_LEFT_CLASSES = {'CM', '.', 'APOSS', 'RQUOTE'}


def _token(el: Any) -> Token:
    text = (el.text or '').strip()
    tok = Token(text, parse_time(el.get('starttime')), parse_time(el.get('endtime')))
    cls = el.get('c')
    if cls in _GLUE_LEFT_CLASSES or (cls == 'W' and _CLITIC.fullmatch(text)):
        tok.glue_left = True
    if cls == 'SYM' and text == '-':
        tok.glue_left = True
    if cls == 'HYPH':
        tok.glue_left = tok.glue_right = True
    if cls == 'LQUOTE':
        tok.glue_right = True
    if cls == 'TRUNCW' and not text.endswith('-'):
        tok.text += '-'
    return tok


def _segment_info(el: Any) -> tuple[float | None, str | None]:
    return parse_time(el.get('starttime')), el.get('participant')


def build_reference(
    meeting: str, ann_root: Path, *, turns_rttm: str, duration_s: float
) -> dict[str, Any]:
    """Build the word reference for one ICSI meeting from the NXT tree at ``ann_root``."""
    channels = sorted(
        p.name.split('.')[1] for p in (ann_root / 'Words').glob(f'{meeting}.*.words.xml')
    )
    if not channels:
        raise FileNotFoundError(f'no ICSI words files for {meeting} under {ann_root / "Words"}')
    segments: list[SegmentWords] = []
    for channel in channels:
        segments += read_segments(
            ann_root / 'Segments' / f'{meeting}.{channel}.segs.xml',
            ann_root / 'Words' / f'{meeting}.{channel}.words.xml',
            _token,
            _segment_info,
            f'{meeting}_{channel}',
        )
    return cast(
        dict[str, Any],
        reference_doc(meeting, 'icsi', order_words(segments), turns_rttm, duration_s),
    )
