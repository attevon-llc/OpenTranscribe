"""AMI NXT annotations -> ``ot-parity-ref/v1``.

Layout (``ami_public_manual_1.6.2``): ``words/<m>.<A-D>.words.xml``, ``segments/<m>.<A-D>.segments.xml``
and ``corpusResources/meetings.xml``, which maps the NXT channel letter to the participant's
global id (``global_name``, e.g. ``FEE005``). A channel with no mapping falls back to
``<meeting>_<channel>``. Token rules ported from ``build_references.py`` (see ``nxt_words``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from parity._reuse import nxt_module
from parity.nxt_words import (
    SegmentWords,
    Token,
    order_words,
    parse_time,
    read_segments,
    reference_doc,
)


def _token(el: Any) -> Token:
    tok = Token(
        (el.text or '').strip(), parse_time(el.get('starttime')), parse_time(el.get('endtime'))
    )
    if el.get('punc') == 'true':
        tok.glue_left = True
    if el.get('trunc') == 'true' and not tok.text.endswith('-'):
        tok.text += '-'
    return tok


def _segment_info(el: Any) -> tuple[float | None, str | None]:
    return parse_time(el.get('transcriber_start')), None


def build_reference(
    meeting: str, ann_root: Path, *, turns_rttm: str, duration_s: float
) -> dict[str, Any]:
    """Build the word reference for one AMI meeting from the NXT tree at ``ann_root``."""
    channels = nxt_module().read_meeting_channels(ann_root / 'corpusResources' / 'meetings.xml')
    names = channels.get(meeting, {})
    letters = sorted(
        p.name.split('.')[1] for p in (ann_root / 'words').glob(f'{meeting}.*.words.xml')
    )
    if not letters:
        raise FileNotFoundError(f'no AMI words files for {meeting} under {ann_root / "words"}')
    segments: list[SegmentWords] = []
    for letter in letters:
        speaker = names.get(letter, {}).get('global_name') or f'{meeting}_{letter}'
        segments += read_segments(
            ann_root / 'segments' / f'{meeting}.{letter}.segments.xml',
            ann_root / 'words' / f'{meeting}.{letter}.words.xml',
            _token,
            _segment_info,
            speaker,
        )
    return cast(
        dict[str, Any], reference_doc(meeting, 'ami', order_words(segments), turns_rttm, duration_s)
    )
