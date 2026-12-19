"""Rows G-1 to G-6 of the plan (section 2.6) for one head, as aggregate metrics plus details.

A metric that needs the audio model's results is simply absent until ``oracle_gender.py`` has run
on the same speakers (leg SX-L1); ``parity_gate.py`` then exits 2 on that rule, never a pass.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from gender_head import metrics, model
from gender_head.audio_model import AudioSpeaker, clip_arrays
from gender_head.train import Labelled

Pair = tuple[str, str]  # (recording id, reference speaker)
PURITY_MIN = 0.8
SPEECH_MIN_S = 10.0
# Acceptance speakers (in-house fixture, plan section 2.4): never a training or tuning input.
ACCEPTANCE_SEX = {'karpathy:Andrej Karpathy': 'M', 'karpathy:Sarah Guo': 'F'}


@dataclass(frozen=True, slots=True)
class PairResult:
    """The head's score for one reference speaker of one recording."""

    recording: str
    ref_speaker: str
    participant: str
    sex: str
    label: str | None
    p_male: float
    speech_s: float

    @property
    def confidence(self) -> float:
        """Return the probability of the predicted class."""
        return max(self.p_male, 1.0 - self.p_male)

    @property
    def argmax(self) -> str:
        """Return the predicted sex, ``'M'`` or ``'F'``."""
        return 'M' if self.p_male >= 0.5 else 'F'


def score_pairs(
    head: model.GenderHead, lab: Labelled, fingerprint: model.Fingerprint
) -> list[PairResult]:
    """The head's vote for each speaker vector of ``lab`` (one pair per row)."""
    p = head.p_male(lab.x, fingerprint)
    out = []
    for i, row in enumerate(lab.rows):
        speech = float(lab.speech_s[i])
        label = None if speech < head.abstain_below_s else ('M' if p[i] >= 0.5 else 'F')
        out.append(
            PairResult(
                row['recording_id'],
                row['ref_speaker'],
                lab.participant[i],
                str(lab.sex[i]),
                label,
                float(p[i]),
                speech,
            )
        )
    return out


def _metric(value: float | int | None, n: int) -> dict[str, Any]:
    return {'value': value, 'n': n}


def _errors(results: list[PairResult]) -> int:
    return sum(r.label is not None and r.label != r.sex for r in results)


def _audio_for(
    results: list[PairResult], audio: dict[Pair, AudioSpeaker]
) -> list[tuple[PairResult, AudioSpeaker]]:
    return [
        (r, audio[(r.recording, r.ref_speaker)])
        for r in results
        if (r.recording, r.ref_speaker) in audio
    ]


def head_only_metrics(name: str, results: list[PairResult]) -> dict[str, Any]:
    """Metrics of the head alone on one set of speaker-meeting pairs."""
    truth = [r.sex for r in results]
    conf = np.array([r.confidence for r in results])
    right = np.array([r.argmax == r.sex for r in results])
    recall = metrics.recall_by_class(truth, [r.label for r in results])
    out: dict[str, Any] = {
        f'{name}.pairs': _metric(len(results), len(results)),
        f'{name}.head_errors': _metric(_errors(results), len(results)),
        f'{name}.head_abstained': _metric(sum(r.label is None for r in results), len(results)),
        f'{name}.head_ece': _metric(metrics.ece(conf, right), len(results)),
        f'{name}.head_brier': _metric(
            metrics.brier(
                np.array([r.p_male for r in results]), np.array([s == 'M' for s in truth])
            ),
            len(results),
        ),
    }
    for label in ('M', 'F'):
        out[f'{name}.head_recall_{label}'] = _metric(recall[label], truth.count(label))
    return out


def audio_comparison(
    name: str, results: list[PairResult], audio: dict[Pair, AudioSpeaker]
) -> dict[str, Any]:
    """G-1 and G-3 on the pairs both models cover: error counts and per-class recall."""
    common = _audio_for(results, audio)
    if not common:
        return {}
    head_res = [r for r, _ in common]
    audio_label = [a.label for _, a in common]
    audio_errors = sum(a.label is not None and a.label != r.sex for r, a in common)
    head_errors = _errors(head_res)
    truth = [r.sex for r in head_res]
    head_recall = metrics.recall_by_class(truth, [r.label for r in head_res])
    audio_recall = metrics.recall_by_class(truth, audio_label)
    gaps: list[float] = []
    for k in ('M', 'F'):
        audio_k, head_k = audio_recall[k], head_recall[k]
        if audio_k is not None and head_k is not None:
            gaps.append(audio_k - head_k)
    n = len(common)
    out: dict[str, Any] = {
        f'{name}.common_pairs': _metric(n, n),
        f'{name}.head_errors_common': _metric(head_errors, n),
        f'{name}.audio_errors': _metric(audio_errors, n),
        f'{name}.errors_minus_audio': _metric(head_errors - audio_errors, n),
        f'{name}.recall_gap_worst': _metric(max(gaps) if gaps else None, n),
    }
    for label in ('M', 'F'):
        out[f'{name}.audio_recall_{label}'] = _metric(audio_recall[label], truth.count(label))
    return out


def pooled_calibration(
    results: list[PairResult], audio: dict[Pair, AudioSpeaker] | None
) -> dict[str, Any]:
    """G-4: ECE of the head's vote over AMI test + ICSI, and of the audio model's on its pairs."""
    conf = np.array([r.confidence for r in results])
    right = np.array([r.argmax == r.sex for r in results])
    out: dict[str, Any] = {'pooled.head_ece': _metric(metrics.ece(conf, right), len(results))}
    if audio:
        common = [
            (r, a) for r, a in _audio_for(results, audio) if a.label and a.confidence is not None
        ]
        if common:
            a_conf = np.array([a.confidence for _, a in common], dtype=np.float64)
            a_right = np.array([a.label == r.sex for r, a in common])
            audio_ece = metrics.ece(a_conf, a_right)
            head_ece = metrics.ece(
                np.array([r.confidence for r, _ in common]),
                np.array([r.argmax == r.sex for r, _ in common]),
            )
            out['pooled.audio_ece'] = _metric(audio_ece, len(common))
            out['pooled.head_ece_common'] = _metric(head_ece, len(common))
            out['pooled.ece_minus_audio'] = _metric(head_ece - audio_ece, len(common))
    return out


def bucket_comparison(
    head: model.GenderHead,
    turns: Labelled,
    audio: dict[Pair, AudioSpeaker],
    fingerprint: model.Fingerprint,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """G-6: accuracy by speech seconds, head turn vectors against audio clips of the same speakers."""
    pairs = {(row['recording_id'], row['ref_speaker']) for row in turns.rows} & audio.keys()
    keep = np.array(
        [(r['recording_id'], r['ref_speaker']) in pairs for r in turns.rows], dtype=bool
    )
    sub = turns.select(keep)
    if not len(sub):
        return {}, {}
    right = (head.p_male(sub.x, fingerprint) >= 0.5) == sub.is_male
    head_rows = metrics.accuracy_by_bucket(sub.speech_s, right)
    a_sec, a_ok = clip_arrays([audio[p] for p in sorted(pairs)])
    audio_rows = metrics.accuracy_by_bucket(a_sec, a_ok)
    worse_edges = [
        h['hi_s']
        for h, a in zip(head_rows, audio_rows, strict=True)
        if h['accuracy'] is not None and a['accuracy'] is not None and h['accuracy'] < a['accuracy']
    ]
    # The head abstains below the upper edge of the highest bucket where it is worse.
    abstain = max((e if e is not None else math.inf for e in worse_edges), default=0.0)
    unprotected = [e for e in worse_edges if e is None or e > head.abstain_below_s]
    detail = {'head': head_rows, 'audio': audio_rows, 'abstain_below_s_suggested': abstain}
    agg = {'g6.worse_buckets_without_abstain': _metric(len(unprotected), len(head_rows))}
    return agg, detail


def turn_vote_agreement(
    head: model.GenderHead,
    turns: Labelled,
    results: list[PairResult],
) -> dict[str, Any]:
    """The alternative vote (speech-weighted mean of per-turn logits) against the speaker vector's."""
    z = head.logit(turns.x)
    sums: dict[Pair, list[float]] = {}
    for i, row in enumerate(turns.rows):
        acc = sums.setdefault((row['recording_id'], row['ref_speaker']), [0.0, 0.0])
        acc[0] += float(z[i]) * float(turns.speech_s[i])
        acc[1] += float(turns.speech_s[i])
    agree = total = 0
    for r in results:
        pooled = sums.get((r.recording, r.ref_speaker))
        if pooled is None or pooled[1] <= 0:
            continue
        alt = 'M' if head.p_male_from_logit(np.array(pooled[0] / pooled[1])) >= 0.5 else 'F'
        total += 1
        agree += alt == r.argmax
    return {'turn_vote.agree_with_speaker_vote': _metric(agree, total)} if total else {}


def operating_point(
    head: model.GenderHead,
    lab: Labelled,
    audio: dict[Pair, AudioSpeaker] | None,
    fingerprint: model.Fingerprint,
) -> dict[str, Any]:
    """G-2: the head on a system producer's centroids, purity >= 0.8 and >= 10 s of speech."""
    keep = np.array(
        [
            (r.get('map_purity') or 0.0) >= PURITY_MIN and float(r['speech_s']) >= SPEECH_MIN_S
            for r in lab.rows
        ],
        dtype=bool,
    )
    sub = lab.select(keep)
    if not len(sub):
        return {}
    results = score_pairs(head, sub, fingerprint)
    out = {
        'g2.speakers': _metric(len(results), len(results)),
        'g2.head_errors': _metric(_errors(results), len(results)),
    }
    if audio:
        common = _audio_for(results, audio)
        if common:
            ae = sum(a.label is not None and a.label != r.sex for r, a in common)
            he = _errors([r for r, _ in common])
            out['g2.errors_minus_audio'] = _metric(he - ae, len(common))
    return out


def baseline3(
    head: model.GenderHead,
    lab: Labelled,
    v070_labels: dict[tuple[str, str], str],
    fingerprint: model.Fingerprint,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """G-5: the head against the labels v0.7.0 gave the b3 system speakers.

    ``v070_labels`` maps ``(recording, system speaker)`` to ``M``/``F``. The row is the number of
    speakers v0.7.0 labelled correctly on which the head gives another label (the bar is 0); every
    other difference is listed with its speech seconds and purity.
    """
    p = head.p_male(lab.x, fingerprint)
    details: list[dict[str, Any]] = []
    right = changed = 0
    for i, row in enumerate(lab.rows):
        key = (row['recording_id'], row['sys_speaker'])
        old = v070_labels.get(key)
        sex = str(lab.sex[i])
        new = 'M' if p[i] >= 0.5 else 'F'
        old_right = old == sex
        right += old_right
        differs = old is not None and old != new
        changed += old_right and differs
        details.append(
            {
                'recording': row['recording_id'],
                'system_speaker': row['sys_speaker'],
                'participant': lab.participant[i],
                'truth': sex,
                'v070': old,
                'head': new,
                'head_p_male': float(p[i]),
                'speech_s': float(lab.speech_s[i]),
                'purity': row.get('map_purity'),
                'v070_correct': old_right,
                'differs': differs,
            }
        )
    agg = {
        'g5.v070_correct': _metric(right, len(details)),
        'g5.disagreements_on_v070_correct': _metric(changed, right),
    }
    return agg, details
