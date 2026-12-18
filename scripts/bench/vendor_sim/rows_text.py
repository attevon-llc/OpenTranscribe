"""Score rows that read hypotheses and timelines: E-6 (transcript assignment), E-5 (fallback), alignment.

Everything here is CPU only and reads ``ot-parity-hyp/v1`` / ``ot-parity-ref/v1`` documents and
``ot-vendor-*`` documents; no bank vector is touched.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from parity import asr_metrics, report
from parity.diar_metrics import resolve_rttm
from parity.schema import Hypothesis, HypWord, Reference
from rttm_io import read_rttm

from vendor_sim import assign, fallback, transcript
from vendor_sim.model import Timeline
from vendor_sim.transcript import OurTurn


def _our_turns(hyp: Hypothesis) -> list[OurTurn]:
    return [OurTurn(t.start, t.end, t.speaker) for t in hyp.turns]


def _word_hypothesis(ref: Reference, hyp: Hypothesis) -> tuple[Reference, Hypothesis]:
    """The reference's timed words as the vendor transcript, speakers assigned to our turns."""
    timed = tuple(w for w in ref.words if w.start is not None and w.end is not None)
    words = [{'word': w.w, 'start': w.start, 'end': w.end} for w in timed]
    speakers = transcript.assign_words(words, _our_turns(hyp))
    out = tuple(
        HypWord(w.w, float(w.start or 0.0), float(w.end or 0.0), s)
        for w, s in zip(timed, speakers, strict=True)
    )
    return replace(ref, words=timed), replace(hyp, words=out)


def _cue_hypothesis(
    ref: Reference, hyp: Hypothesis, cues: Mapping[str, Any]
) -> tuple[Reference, Hypothesis]:
    placed = transcript.cue_words(cues['cues'], _our_turns(hyp))
    out = tuple(HypWord(w['word'], w['start'], w['end'], w['speaker']) for w in placed)
    return ref, replace(hyp, words=out)


def _inventory_counts(
    ref: Reference, mine: Hypothesis, pipeline: Hypothesis
) -> tuple[int, int, int, int]:
    """``(errors, scored)`` of ``mine`` and of ``pipeline`` on the reference words both matched.

    The pipeline's ASR leaves out words a transcript from the meeting platform has (back-channels
    inside overlap are most of them), so its WSER is read on a smaller, easier inventory. Comparing
    like with like means scoring both on the reference words the pipeline's own words matched.
    """
    from parity import _reuse, align, normalize, region

    box = region.effective_region(ref.scored_region, mine.duration_s)

    def tokens(words: Any) -> list[Any]:
        return cast(
            list[Any],
            region.crop_tokens(
                normalize.tokenize((w.w, w.start, w.end, w.speaker) for w in words), box
            ),
        )

    ref_t, mine_t, pipe_t = tokens(ref.words), tokens(mine.words), tokens(pipeline.words)
    theirs = dict(align.align_words(ref_t, pipe_t))
    ours = dict(align.align_words(ref_t, mine_t))
    both = sorted(set(theirs) & set(ours))
    metrics = _reuse.diarization_metrics()

    def wser(hyp_t: list[Any], index: dict[int, int]) -> tuple[int, int]:
        got = metrics.wser(
            [
                {'speaker': ref_t[i].speaker, 'start': ref_t[i].start, 'end': ref_t[i].end}
                for i in both
            ],
            [
                {
                    'speaker': hyp_t[index[i]].speaker,
                    'start': hyp_t[index[i]].start,
                    'end': hyp_t[index[i]].end,
                }
                for i in both
            ],
        )
        return int(got['n_word_errors']), int(got['n_scored'])

    return (*wser(mine_t, ours), *wser(pipe_t, theirs))


def row_e6(
    pairs: Mapping[str, tuple[Reference, Hypothesis]], mode: str, cues_dir: Path | None,
    pipeline: Mapping[str, Hypothesis] | None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:  # fmt: skip # hand-wrapped signature
    """E-6: WSER and cpWER of the vendor transcript assigned to our turns (WER is 0 by construction).

    With ``pipeline`` (our own pipeline's hypotheses of the same recordings) also the like-for-like
    comparison: ``inventory_wser`` is ours on the reference words the pipeline matched and
    ``pipeline_wser`` the pipeline's on the same words.
    """
    counts = {}
    mine: dict[str, Hypothesis] = {}
    for rid, (ref, hyp) in pairs.items():
        if mode == 'cue':
            assert cues_dir is not None
            doc = json.loads((cues_dir / f'{rid}.cues.json').read_text(encoding='utf-8'))
            ref_used, mine[rid] = _cue_hypothesis(ref, hyp, doc)
        else:
            ref_used, mine[rid] = _word_hypothesis(ref, hyp)
        counts[rid] = asr_metrics.count_recording(ref_used, mine[rid])
    agg = asr_metrics.summarize(list(counts.values()))
    if pipeline is not None:
        ours_err = ours_n = theirs_err = theirs_n = 0
        for rid, (ref, _) in pairs.items():
            a, b, c, d = _inventory_counts(ref, mine[rid], pipeline[rid])
            ours_err, ours_n, theirs_err, theirs_n = (
                ours_err + a,
                ours_n + b,
                theirs_err + c,
                theirs_n + d,
            )
        ours_rate = ours_err / ours_n if ours_n else None
        theirs_rate = theirs_err / theirs_n if theirs_n else None
        agg['inventory_wser'] = report.metric(ours_rate, ours_n)
        agg['pipeline_wser'] = report.metric(theirs_rate, theirs_n)
        agg['inventory_wser_minus_pipeline'] = report.metric(
            None if ours_rate is None or theirs_rate is None else ours_rate - theirs_rate, ours_n
        )
    return (
        agg,
        {rid: asr_metrics.summarize([c]) for rid, c in counts.items()},
        {rid: c.region for rid, c in counts.items()},
    )


def row_e5(
    timelines: Mapping[str, Timeline], pairs: Mapping[str, tuple[Reference, Hypothesis]], rttm_root: Path
) -> dict[str, Any]:  # fmt: skip # hand-wrapped signature
    """E-5: hybrid DER minus full-diarization DER inside the flagged participants' region."""
    hybrid_sum: dict[str, float] = {}
    full_sum: dict[str, float] = {}
    for timeline in timelines.values():
        ref, hyp = pairs[timeline.recording_id]
        flagged, region = fallback.flagged_region(timeline)
        if not flagged:
            continue
        reference = read_rttm(resolve_rttm(ref.turns_rttm, [rttm_root]))
        ours = [(t.speaker, t.start, t.end) for t in hyp.turns]
        for total, turns in ((hybrid_sum, fallback.hybrid_turns(timeline, ours)), (full_sum, ours)):
            for key, value in fallback.region_components(reference, turns, region).items():
                total[key] = total.get(key, 0.0) + value
    hybrid, full = (
        fallback.der(hybrid_sum) if hybrid_sum else None,
        fallback.der(full_sum) if full_sum else None,
    )
    n = int(full_sum.get('total', 0.0))
    return {
        'e5.hybrid_der': report.metric(hybrid, n),
        'e5.full_der': report.metric(full, n),
        'e5.der_delta': report.metric(None if hybrid is None or full is None else hybrid - full, n),
    }


def row_align(timeline: Timeline, hyp: Hypothesis) -> dict[str, Any]:
    """The vendor-to-our speaker mapping and the clock offset of one timeline against our turns."""
    ours: dict[str, list[tuple[float, float]]] = {}
    for t in hyp.turns:
        ours.setdefault(t.speaker, []).append((t.start, t.end))
    vendor = {p.id: list(p.turns) for p in timeline.participants}
    every_vendor = [s for spans in vendor.values() for s in spans]
    every_ours = [s for spans in ours.values() for s in spans]
    return {
        'mapping': assign.assign(vendor, ours),
        'offset': assign.estimate_offset(every_vendor, every_ours),
    }
