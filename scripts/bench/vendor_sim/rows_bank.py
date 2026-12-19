"""Score rows that read the speaker bank: E-9 (seconds of speech), E-4 (multi-voice), E-1/E-2/E-3.

Every function returns ``(aggregate, detail)``: ``aggregate`` is ``ot-parity-score/v1`` metric
objects, ``detail`` a JSON-able dict for the git-ignored ``benchmark/results``. No vector is computed.
"""

from __future__ import annotations

import itertools
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

import numpy as np
from parity.report import metric
from speaker_bank import attributes
from speaker_bank.catalog import Recording
from speaker_bank.paths import Speaker, VoicePath, check_same_space, load_path
from speaker_bank.space import compare
from speaker_bank.store import Layout

from vendor_sim import matching, multivoice
from vendor_sim.bankio import TurnVector, VendorVector, load_turn_spans, load_turns, load_vendor_key
from vendor_sim.multivoice import Sample

DURATIONS = (2.0, 5.0, 10.0, 20.0, 40.0)
PROBE_MIN_S = 2.0  # the shortest window a probe item may be (items.py)


def _label(seconds: float) -> str:
    return f'{seconds:g}'.replace('.', '_')


def row_e9(
    layout: Layout, turn_key: str, speaker_key: str, recs: Sequence[Recording],
    durations: Sequence[float], draws: int, seed: int,
) -> tuple[dict[str, Any], dict[str, Any]]:  # fmt: skip # hand-wrapped signature
    """E-9: matching accuracy against seconds of speech, re-pooled from the reference turn vectors."""
    turns = load_turns(layout, turn_key, recs)
    enrol = {
        (s.recording, s.participant): s.vector
        for s in load_path(layout, speaker_key, list(recs)).speakers
        if s.participant
    }
    curve = matching.seconds_curve(turns, enrol, durations, draws, seed)
    agg: dict[str, Any] = {}
    for seconds, row in curve.items():
        n = int(row['queries'])
        agg[f'e9.t{_label(seconds)}.top1'] = metric(None if not n else float(row['top1']), n)
        agg[f'e9.t{_label(seconds)}.own_cosine'] = metric(
            None if not n else float(row['own_cosine_mean']), n
        )
        agg[f'e9.t{_label(seconds)}.high_band'] = metric(
            None if not n else float(row['high_band']), n
        )
    smallest = matching.smallest_without_loss(curve)
    agg['e9.min_speech_s'] = metric(smallest, int(curve[max(curve)]['queries']))
    return agg, {
        'durations': list(durations),
        'draws': draws,
        'seed': seed,
        'curve': {str(k): v for k, v in curve.items()},
    }


def _samples(vectors: Sequence[VendorVector], recipe: str) -> list[Sample]:
    probes: dict[tuple[str, str], list[np.ndarray]] = defaultdict(list)
    prints: dict[tuple[str, str], VendorVector] = {}
    for v in vectors:
        if v.kind == 'probe':
            probes[(v.recording, v.participant)].append(v.vector)
        else:
            prints[(v.recording, v.participant)] = v
    out = []
    for (rec, who), voiceprint in sorted(prints.items()):
        found = probes.get((rec, who), [])
        stats = multivoice.probe_stats(np.stack(found)) if found else None
        out.append(
            Sample(rec, f'{recipe}:{who}', voiceprint.n_members > 1, stats, voiceprint.quality)
        )
    return out


def summarize_e4(
    samples: Sequence[Sample], fpr_cap: float, prefix: str = 'e4'
) -> tuple[dict[str, Any], dict[str, Any]]:
    """ROC of every statistic, the best rule and its cross-validated rates, over ``samples``."""
    agg: dict[str, Any] = {}
    detail: dict[str, Any] = {'n_samples': len(samples), 'roc': {}, 'rules': {}}
    best: tuple[float, float, str] | None = None
    for stat in multivoice.STATS:
        curve = multivoice.roc(samples, stat)
        rule = multivoice.choose_rule(samples, stat, fpr_cap)
        rates = multivoice.evaluate(samples, rule)
        n = int(rates['n_pos'] or 0) + int(rates['n_neg'] or 0)
        agg[f'{prefix}.{stat}.auc'] = metric(curve['auc'] if curve else None, n)
        agg[f'{prefix}.{stat}.tpr'] = metric(
            rates['tpr'] if rule else None, int(rates['n_pos'] or 0)
        )
        agg[f'{prefix}.{stat}.fpr'] = metric(
            rates['fpr'] if rule else None, int(rates['n_neg'] or 0)
        )
        detail['roc'][stat] = curve
        detail['rules'][stat] = {'threshold': rule.threshold if rule else None, **rates}
        if rule and rates['tpr'] is not None:
            rank = (float(rates['tpr']), float(curve['auc']) if curve else 0.0, stat)
            best = max(best, rank) if best else rank
    rule = multivoice.choose_rule(samples, best[2], fpr_cap) if best else None
    if best:
        cv = multivoice.cross_validate(samples, best[2], fpr_cap)
        agg[f'{prefix}.best.tpr'] = metric(cv['tpr'], int(cv['n_pos'] or 0))
        agg[f'{prefix}.best.fpr'] = metric(cv['fpr'], int(cv['n_neg'] or 0))
        detail['best'] = {'stat': best[2], 'cross_validated': cv, **detail['rules'][best[2]]}
    singles = [s for s in samples if not s.multi]
    agg[f'{prefix}.cannot_tell_single'] = metric(
        sum(s.stats is None for s in singles) / len(singles) if singles else None, len(singles)
    )
    detail['misses'] = sorted(
        f'{s.recording}:{s.participant}'
        for s in samples
        if s.multi and rule and not multivoice.flagged(s, rule)
    )
    return agg, detail


def row_e4(
    layout: Layout, keys: dict[str, str], recs: Sequence[Recording], fpr_cap: float
) -> tuple[dict[str, Any], dict[str, Any]]:  # fmt: skip # hand-wrapped signature
    """E-4: ROC of the three spread statistics and of ``quality``, the rule, and its cross-validated rates."""
    samples: list[Sample] = []
    for key_id, recipe in keys.items():
        samples += _samples(load_vendor_key(layout, key_id, recs), recipe)
    return summarize_e4(samples, fpr_cap)


def _spread(items: Sequence[Any], count: int) -> list[Any]:
    """``count`` items evenly spread over ``items`` (all of them when there are fewer)."""
    if len(items) <= count:
        return list(items)
    return [items[i] for i in np.unique(np.linspace(0, len(items) - 1, count).round().astype(int))]


def row_e4_proxy(
    layout: Layout, turn_key: str, recs: Sequence[Recording], fpr_cap: float, probes: int = 12
) -> tuple[dict[str, Any], dict[str, Any]]:  # fmt: skip # hand-wrapped signature
    """E-4 before leg SX-L4: the reference turn vectors of the bank stand in for probe windows.

    A participant's probes are up to ``probes`` of its turns with 2 s or more of clean speech,
    spread evenly over the recording; a shared device is every pair of participants of a recording,
    their turns in time order. These are real embeddings of real turns, not of the windows the
    engine would be given and without the voiceprint ``quality``: they show whether the statistics
    separate one voice from two, and are never the E-4 result.
    """
    people: dict[str, dict[str, list[TurnVector]]] = defaultdict(dict)
    for (recording, participant), turns in load_turn_spans(layout, turn_key, recs).items():
        people[recording][participant] = [t for t in turns if t.speech_s >= PROBE_MIN_S]

    def stats(turns: Sequence[TurnVector]) -> dict[str, float] | None:
        chosen = _spread(sorted(turns, key=lambda t: t.start_s), probes)
        return multivoice.probe_stats(np.stack([t.vector for t in chosen])) if chosen else None

    samples: list[Sample] = []
    for recording, group in sorted(people.items()):
        samples += [
            Sample(recording, who, False, stats(turns)) for who, turns in sorted(group.items())
        ]
        for a, b in itertools.combinations(sorted(group), 2):
            samples.append(Sample(recording, f'{a}+{b}', True, stats([*group[a], *group[b]])))
    return summarize_e4(samples, fpr_cap, prefix='e4proxy')


def _voice_path(
    layout: Layout,
    key_id: str,
    vectors: Sequence[VendorVector],
    recs: Sequence[Recording],
    min_speech_s: float,
) -> VoicePath:
    import json

    ident = json.loads(layout.key_json(key_id).read_text(encoding='utf-8'))['identity']
    keys = {r.recording_id: r.key for r in recs}
    speakers = tuple(
        Speaker(keys[v.recording], v.participant, v.participant, v.speech_s, 1.0, v.vector)
        for v in vectors
        if v.kind == 'voiceprint' and v.n_members == 1 and v.speech_s >= min_speech_s
    )
    return VoicePath(
        f'rust-embed:{key_id[:8]}',
        key_id,
        'stored',
        ident['producer'],
        'speaker',
        ident['embedding_model'],
        speakers,
    )


def row_e1(
    layout: Layout, vendor_key: str, baseline: str, recs: Sequence[Recording], min_speech_s: float
) -> tuple[dict[str, Any], dict[str, Any]]:  # fmt: skip # hand-wrapped signature
    """E-1: cosine of each vendor-turn voiceprint to the full diarization's centroid of the same participant."""
    vendor = _voice_path(
        layout, vendor_key, load_vendor_key(layout, vendor_key, recs), recs, min_speech_s
    )
    base = load_path(layout, baseline, list(recs))
    check_same_space(vendor, base)
    result = compare(vendor, base, min_speech_s=min_speech_s, pair='participant')
    return {f'e1.{k}': v for k, v in result.items()}, {'vendor': vendor.name, 'baseline': base.name}


def row_e2(
    layout: Layout, vendor_key: str, baseline: str, enrol_key: str, recs: Sequence[Recording], min_speech_s: float
) -> tuple[dict[str, Any], dict[str, Any]]:  # fmt: skip # hand-wrapped signature
    """E-2: enrol from the other meetings, query a held-out one with vendor-turn and with baseline vectors."""
    vendor = _voice_path(
        layout, vendor_key, load_vendor_key(layout, vendor_key, recs), recs, min_speech_s
    )
    base = {
        (s.recording, s.participant): s
        for s in load_path(layout, baseline, list(recs)).speakers
        if s.participant
    }
    enrol = {
        (s.recording, s.participant): s.vector
        for s in load_path(layout, enrol_key, list(recs)).speakers
        if s.participant
    }
    queries = vendor_ok = base_ok = band_changes = 0
    rows = []
    for s in vendor.speakers:
        if not s.participant:
            continue
        theirs = base.get((s.recording, s.participant))
        enrolled = matching.profiles(enrol, s.recording)
        if theirs is None or s.participant not in enrolled or theirs.speech_s < min_speech_s:
            continue
        a, b = matching.top1(enrolled, s.vector), matching.top1(enrolled, theirs.vector)
        assert a is not None and b is not None
        queries += 1
        vendor_ok += a.participant == s.participant
        base_ok += b.participant == s.participant
        band_changes += a.participant == b.participant and a.band != b.band
        rows.append(
            {
                'recording': s.recording,
                'participant': s.participant,
                'vendor': [a.participant, a.band, round(a.cosine, 4)],
                'baseline': [b.participant, b.band, round(b.cosine, 4)],
            }
        )
    agg = {
        'e2.queries': metric(queries, queries),
        'e2.vendor_correct': metric(vendor_ok, queries),
        'e2.baseline_correct': metric(base_ok, queries),
        'e2.baseline_minus_vendor': metric(base_ok - vendor_ok if queries else None, queries),
        'e2.band_changes': metric(band_changes if queries else None, queries),
    }
    return agg, {'rows': rows}


def row_e3(
    layout: Layout, vendor_key: str, head_path: Any, recs: Sequence[Recording], min_speech_s: float, bank: Any
) -> tuple[dict[str, Any], dict[str, Any]]:  # fmt: skip # hand-wrapped signature
    """E-3: the gender head on vendor-turn vectors against the sex labels, for participants of 10 s or more."""
    from gender_head import data, model

    head = model.load_head(head_path)
    fingerprint = data.fingerprint_of(data.key_document(bank, vendor_key, 'rust-embed', 'speaker'))
    path = _voice_path(
        layout, vendor_key, load_vendor_key(layout, vendor_key, recs), recs, min_speech_s
    )
    sex: dict[str, str] = {}
    for dataset in sorted({r.dataset for r in recs}):
        sex.update(attributes.load(layout, dataset))
    errors = n = 0
    rows = []
    for s in path.speakers:
        truth = sex.get(s.participant or '')
        if truth is None:
            continue
        label, confidence = head.classify(s.vector, fingerprint, s.speech_s)
        n += 1
        errors += label != truth
        rows.append(
            {
                'recording': s.recording,
                'participant': s.participant,
                'truth': truth,
                'label': label,
                'confidence': round(confidence, 4),
            }
        )
    return {
        'e3.errors': metric(errors if n else None, n),
        'e3.accuracy': metric(1 - errors / n if n else None, n),
    }, {'rows': rows}
