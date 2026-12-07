"""ASR parity metrics: WER, cpWER, WSER and word-timing error for one engine vs one reference.

Library choices (docs: https://github.com/fgnt/meeteval , pinned 0.4.3 in ``requirements.txt``):

* **WER**: ``meeteval.wer.siso_word_error_rate``, an optimal word-level edit distance with the
  counts (errors, substitutions, deletions, insertions, reference length) that pooling needs.
  ``jiwer`` is not a dependency of this repo and meeteval is already pinned for cpWER, so one
  library defines both rates.
* **cpWER**: the repo's existing ``diarization_scoring.cpwer`` (meeteval's
  ``cp_word_error_rate`` over per-speaker concatenations). Its rate is turned back into an exact
  error count through the integer reference length, which pooling needs.
* **WSER**: the repo's existing ``diarization_scoring.wser`` on the aligned word pairs.
* **Timing**: pairs from ``align.align_words``; statistics from the stdlib (``report``).

Both sides are cropped to the effective scored region first (see ``region.py``).

``wer_whisper`` (optional, ``--normalizer whisper``): the same WER after the Whisper English text
normaliser (``transformers.models.whisper.english_normalizer.EnglishTextNormalizer`` with the
spelling map pinned by the caller) is applied to the whole cropped reference and hypothesis text.
It is the only column to compare with published Whisper numbers (Radford et al. 2023, section 4.1);
the repo's own normalisation stays the default for every gate.

``tcpwer`` (optional, ``--tcpwer-collar S``): the time-constrained cpWER of ``parity/tcpwer.py``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from parity import report, tcpwer
from parity._reuse import diarization_metrics
from parity.align import align_words, timing_deltas
from parity.normalize import Token, tokenize
from parity.region import crop_tokens, effective_region
from parity.schema import Hypothesis, Reference

WITHIN_SECONDS = (0.1, 0.2)


class _DropSortNotice(logging.Filter):
    """meeteval warns once per call that text-only input is not time-sorted; that is intended."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not record.getMessage().startswith('Assuming sort=False')


logging.getLogger('preprocess').addFilter(_DropSortNotice())


@dataclass(slots=True)
class AsrCounts:
    """Raw per-recording counts; pooled across recordings by :func:`summarize`."""

    ref_words: int
    hyp_words: int
    wer_errors: int
    matched: int
    cp_errors: int
    cp_length: int
    wser_errors: int
    wser_scored: int
    insertions: int
    deletions: int
    substitutions: int
    whisper_errors: int = 0
    whisper_ref_words: int = 0
    tcp_errors: int = 0
    tcp_length: int = 0
    start_deltas: list[float] = field(default_factory=list)
    end_deltas: list[float] = field(default_factory=list)
    region: tuple[float, float] = (0.0, 0.0)


def _tokens(
    ref: Reference, hyp: Hypothesis
) -> tuple[list[Token], list[Token], tuple[float, float]]:
    region = effective_region(ref.scored_region, hyp.duration_s)
    ref_tokens = crop_tokens(tokenize((w.w, w.start, w.end, w.speaker) for w in ref.words), region)
    hyp_tokens = crop_tokens(tokenize((w.w, w.start, w.end, w.speaker) for w in hyp.words), region)
    return ref_tokens, hyp_tokens, region


def _wer_edits(ref: list[Token], hyp: list[Token]) -> tuple[int, int, int]:
    """``(insertions, deletions, substitutions)`` of the optimal word alignment (meeteval)."""
    from meeteval.wer import siso_word_error_rate

    result = siso_word_error_rate(' '.join(t.text for t in ref), ' '.join(t.text for t in hyp))
    return int(result.insertions), int(result.deletions), int(result.substitutions)


def _speaker_words(tokens: list[Token]) -> list[dict[str, Any]]:
    return [{'word': t.text, 'speaker': t.speaker} for t in tokens]


def _cp_counts(ref: list[Token], hyp: list[Token]) -> tuple[int, int]:
    """``(errors, reference length)`` for cpWER, with speakers scored the way ``cpwer`` scores."""
    dm = diarization_metrics()
    length = sum(1 for t in ref if t.speaker not in dm.EXCLUDE)
    if length == 0:
        return 0, 0
    rate = dm.cpwer(_speaker_words(ref), _speaker_words(hyp))
    return round(rate * length), length


def _wser_counts(
    ref: list[Token], hyp: list[Token], pairs: list[tuple[int, int]]
) -> tuple[int, int]:
    if not pairs:
        return 0, 0
    parallel_ref = [
        {'speaker': ref[i].speaker, 'start': ref[i].start, 'end': ref[i].end} for i, _ in pairs
    ]
    parallel_hyp = [
        {'speaker': hyp[j].speaker, 'start': hyp[j].start, 'end': hyp[j].end} for _, j in pairs
    ]
    result = diarization_metrics().wser(parallel_ref, parallel_hyp)
    return int(result['n_word_errors']), int(result['n_scored'])


def _whisper_wer_counts(
    ref: Reference, hyp: Hypothesis, region: tuple[float, float], normalise: Callable[[str], str]
) -> tuple[int, int]:
    """``(errors, reference words)`` after normalising the cropped raw texts as whole documents."""
    from meeteval.wer import siso_word_error_rate

    def text(words: Any) -> str:
        raw = [Token(w.w, w.start, w.end, w.speaker) for w in words]
        return normalise(' '.join(t.text for t in crop_tokens(raw, region)))

    ref_text, hyp_text = text(ref.words), text(hyp.words)
    n_ref = len(ref_text.split())
    if n_ref == 0:
        return 0, 0
    result = siso_word_error_rate(ref_text, hyp_text)
    return int(result.errors), n_ref


def count_recording(
    ref: Reference,
    hyp: Hypothesis,
    whisper_normalizer: Callable[[str], str] | None = None,
    tcp_collar_s: float | None = None,
) -> AsrCounts:
    """Score one recording: crop to the effective region, align, count."""
    ref_tokens, hyp_tokens, region = _tokens(ref, hyp)
    whisper_errors, whisper_ref = (
        _whisper_wer_counts(ref, hyp, region, whisper_normalizer) if whisper_normalizer else (0, 0)
    )
    tcp_errors, tcp_length = (
        tcpwer.tcp_counts(ref_tokens, hyp_tokens, tcp_collar_s) if tcp_collar_s else (0, 0)
    )
    pairs = align_words(ref_tokens, hyp_tokens)
    starts, ends = timing_deltas(ref_tokens, hyp_tokens, pairs)
    cp_errors, cp_length = _cp_counts(ref_tokens, hyp_tokens)
    insertions, deletions, substitutions = _wer_edits(ref_tokens, hyp_tokens)
    wser_errors, wser_scored = _wser_counts(ref_tokens, hyp_tokens, pairs)
    return AsrCounts(
        ref_words=len(ref_tokens),
        hyp_words=len(hyp_tokens),
        wer_errors=insertions + deletions + substitutions,
        matched=len(pairs),
        cp_errors=cp_errors,
        cp_length=cp_length,
        wser_errors=wser_errors,
        wser_scored=wser_scored,
        start_deltas=starts,
        end_deltas=ends,
        region=region,
        insertions=insertions,
        deletions=deletions,
        substitutions=substitutions,
        whisper_errors=whisper_errors,
        whisper_ref_words=whisper_ref,
        tcp_errors=tcp_errors,
        tcp_length=tcp_length,
    )


def _rate(errors: int, total: int) -> float | None:
    return errors / total if total else None


def _within(abs_deltas: list[float], limit: float) -> float | None:
    return sum(1 for d in abs_deltas if d <= limit) / len(abs_deltas) if abs_deltas else None


def _timing(
    name: str, abs_deltas: list[float], coverage: float | None, with_within: bool
) -> dict[str, Any]:
    n = len(abs_deltas)
    out = {
        f'word_{name}_median_abs_s': report.metric(
            report.median(abs_deltas), n, timed_coverage=coverage
        ),
        f'word_{name}_p90_abs_s': report.metric(
            report.percentile(abs_deltas, 90), n, timed_coverage=coverage
        ),
    }
    if with_within:
        for limit in WITHIN_SECONDS:
            key = f'pct_{name}_within_{round(limit * 1000)}ms'
            out[key] = report.metric(_within(abs_deltas, limit), n, timed_coverage=coverage)
    return out


def summarize(
    counts: list[AsrCounts], bias_s: float | None = None
) -> dict[str, dict[str, float | int | None]]:
    """Pool ``counts`` and compute every ASR metric.

    ``bias_s`` is the signed median start offset used for the ``*_bias_corrected`` metrics;
    left ``None`` it is estimated from these counts. Pass the corpus-wide bias when summarizing a
    single recording so per-recording and aggregate corrections share one definition.
    """
    ref_words = sum(c.ref_words for c in counts)
    matched = sum(c.matched for c in counts)
    starts = [d for c in counts for d in c.start_deltas]
    ends = [d for c in counts for d in c.end_deltas]
    start_cov = len(starts) / matched if matched else None
    end_cov = len(ends) / matched if matched else None
    if bias_s is None:
        bias_s = report.median(starts)

    out: dict[str, dict[str, float | int | None]] = {
        'wer': report.metric(_rate(sum(c.wer_errors for c in counts), ref_words), ref_words),
        'cpwer': report.metric(
            _rate(sum(c.cp_errors for c in counts), sum(c.cp_length for c in counts)),
            sum(c.cp_length for c in counts),
        ),
        'wser': report.metric(
            _rate(sum(c.wser_errors for c in counts), sum(c.wser_scored for c in counts)),
            sum(c.wser_scored for c in counts),
        ),
        'word_match_rate': report.metric(_rate(matched, ref_words), ref_words),
    }
    whisper_ref = sum(c.whisper_ref_words for c in counts)
    if whisper_ref:
        out['wer_whisper'] = report.metric(
            _rate(sum(c.whisper_errors for c in counts), whisper_ref), whisper_ref
        )
    tcp_length = sum(c.tcp_length for c in counts)
    if tcp_length:
        out['tcpwer'] = report.metric(
            _rate(sum(c.tcp_errors for c in counts), tcp_length), tcp_length
        )
    # The WER split by kind, each over the reference words, so the three add up to ``wer``.
    for kind in ('insertion', 'deletion', 'substitution'):
        edits = sum(getattr(c, f'{kind}s') for c in counts)
        out[f'{kind}_rate'] = report.metric(_rate(edits, ref_words), ref_words)
    out.update(_timing('start', [abs(d) for d in starts], start_cov, with_within=True))
    out.update(_timing('end', [abs(d) for d in ends], end_cov, with_within=False))
    # Matched words that carry a timing on both sides; the light tier's "every word timed" row.
    out['word_start_timed_coverage'] = report.metric(start_cov, matched)
    out['word_start_bias_s'] = report.metric(bias_s, len(starts), timed_coverage=start_cov)
    corrected = [abs(d - bias_s) for d in starts] if bias_s is not None else []
    out.update(_timing('start_bias_corrected', corrected, start_cov, with_within=True))
    return out
