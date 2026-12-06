"""Speaker matching as the app does it, for rows E-2 (vendor-turn vectors) and E-9 (seconds of speech).

A profile is the unit mean of a participant's stored vectors from the meetings other than the one
queried; a query is matched to the profile with the highest cosine (top-1) and read in the app's
bands (``speaker_bank.space.band``). E-9 re-pools the reference turn vectors of the bank (no model
run) to a given number of seconds of the participant's clean speech: the turns are drawn in a seeded
random order until their speech reaches the target, then pooled as the bank pools a speaker
(``clean_speech_weighted_mean_of_unit_turn_vectors_then_l2``).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from speaker_bank.space import band

Key = tuple[str, str]  # (recording id, participant id)


@dataclass(frozen=True, slots=True)
class Match:
    """The participant a vector matched, with its cosine and confidence band."""

    participant: str
    cosine: float
    band: str


def unit_mean(vectors: np.ndarray, weights: np.ndarray | None = None) -> np.ndarray:
    """The (weighted) mean of unit rows, re-normalised."""
    mean = np.average(np.asarray(vectors, dtype=np.float64), axis=0, weights=weights)
    return np.asarray(mean / np.linalg.norm(mean))


def profiles(vectors: Mapping[Key, np.ndarray], held: str) -> dict[str, np.ndarray]:
    """One profile per participant from every recording but ``held``."""
    groups: dict[str, list[np.ndarray]] = defaultdict(list)
    for (recording, participant), vector in sorted(vectors.items()):
        if recording != held:
            groups[participant].append(vector)
    return {p: unit_mean(np.stack(v)) for p, v in groups.items()}


def top1(enrolled: Mapping[str, np.ndarray], query: np.ndarray) -> Match | None:
    """The best profile for ``query`` (ties: the smaller id), or ``None`` with nobody enrolled."""
    if not enrolled:
        return None
    best = max(sorted(enrolled), key=lambda p: float(query @ enrolled[p]))
    cosine = float(query @ enrolled[best])
    return Match(best, cosine, band(cosine))


def repool(
    vectors: np.ndarray, speech_s: Sequence[float], seconds: float, rng: np.random.Generator
) -> tuple[np.ndarray, float] | None:
    """A voiceprint from about ``seconds`` of speech: ``(vector, speech actually used)``.

    ``None`` when all the participant's turns together hold less than ``seconds``.
    """
    weights = np.asarray(speech_s, dtype=np.float64)
    if weights.sum() < seconds:
        return None
    order = rng.permutation(len(weights))
    cumulative = np.cumsum(weights[order])
    take = order[: int(np.searchsorted(cumulative, seconds)) + 1]
    return unit_mean(np.asarray(vectors)[take], weights[take]), float(weights[take].sum())


def seconds_curve(
    turns: Mapping[Key, tuple[np.ndarray, Sequence[float]]],
    enrolled_from: Mapping[Key, np.ndarray],
    durations: Sequence[float],
    draws: int,
    seed: int,
) -> dict[float, dict[str, float | int]]:
    """E-9: top-1 accuracy and own-profile cosine against seconds of speech used.

    Queries are the (recording, participant) pairs with at least ``max(durations)`` seconds of
    clean speech and a profile from another recording; each is drawn ``draws`` times per duration.
    """
    longest = max(durations)
    result: dict[float, dict[str, float | int]] = {}
    for seconds in durations:
        correct = total = high = 0
        cosines: list[float] = []
        used: list[float] = []
        for index, ((recording, participant), (vectors, speech)) in enumerate(
            sorted(turns.items())
        ):
            enrolled = profiles(enrolled_from, recording)
            if participant not in enrolled or sum(speech) < longest:
                continue
            for draw in range(draws):
                rng = np.random.default_rng((seed, int(seconds * 1000), index, draw))
                pooled = repool(vectors, speech, seconds, rng)
                assert pooled is not None  # sum(speech) >= longest >= seconds
                vector, spent = pooled
                match = top1(enrolled, vector)
                assert match is not None
                total += 1
                correct += match.participant == participant
                high += match.band == 'HIGH'
                cosines.append(float(vector @ enrolled[participant]))
                used.append(spent)
        result[seconds] = {
            'queries': total,
            'top1': correct / total if total else float('nan'),
            'high_band': high / total if total else float('nan'),
            'own_cosine_mean': float(np.mean(cosines)) if cosines else float('nan'),
            'speech_used_mean_s': float(np.mean(used)) if used else float('nan'),
        }
    return result


def smallest_without_loss(curve: Mapping[float, Mapping[str, float | int]]) -> float | None:
    """The fewest seconds whose top-1 accuracy is at least the longest duration's."""
    reference = curve[max(curve)]['top1']
    for seconds in sorted(curve):
        if curve[seconds]['queries'] and curve[seconds]['top1'] >= reference:
            return seconds
    return None
