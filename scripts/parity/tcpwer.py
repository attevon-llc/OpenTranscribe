"""tcpWER: the time-constrained concatenated minimum-permutation WER (secondary ASR metric).

``meeteval.wer.api.tcpwer`` (meeteval 0.4.3, https://github.com/fgnt/meeteval; von Neumann et al.
2023, "MeetEval") scores per-speaker word streams like cpWER, but a hypothesis word can only match a
reference word whose time lies within ``collar`` seconds. Every word is its own one-word segment, so
the word's own start and end are used (no pseudo word timing). The CHiME-7 DASR collar is 5 s (plan section 4.1).

Words with no time on either side cannot be placed and are dropped from both; speakers in the
repo's exclusion set (overlap, unknown) are dropped as ``cpwer`` drops them.
"""

from __future__ import annotations

from parity._reuse import diarization_metrics
from parity.normalize import Token

SESSION = 'recording'


def _segments(tokens: list[Token], exclude: frozenset) -> list[dict[str, object]]:
    return [
        {
            'session_id': SESSION,
            'speaker': t.speaker,
            'words': t.text,
            'start_time': t.start,
            'end_time': max(t.end, t.start),
        }
        for t in tokens
        if t.speaker not in exclude and t.start is not None and t.end is not None and t.text
    ]


def tcp_counts(ref: list[Token], hyp: list[Token], collar_s: float) -> tuple[int, int]:
    """``(errors, reference length)`` of tcpWER between two word lists with speakers and times."""
    from meeteval.wer.api import tcpwer

    exclude = diarization_metrics().EXCLUDE
    ref_seg, hyp_seg = _segments(ref, exclude), _segments(hyp, exclude)
    if not ref_seg:
        return 0, 0
    result = tcpwer(ref_seg, hyp_seg, collar=collar_s)[SESSION]
    return int(result.errors), int(result.length)
