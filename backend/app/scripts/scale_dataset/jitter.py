"""Clone de-duplication and realism (plan section 7.3): names, sentences, vectors, canaries, time.

A fast-path library is N copies of a small seed. Left identical, every copy would match the same
queries and HNSW would hold thousands of coincident points, so each clone gets its own speaker
names substituted through the text, light sentence jitter, Gaussian noise on its vectors (sigma 0.02,
renormalised), one unique canary phrase, and an upload time on a workday rhythm.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from datetime import datetime
from datetime import timedelta

import numpy as np

from app.scripts.scale_dataset.population import Population
from app.scripts.scale_dataset.population import rng

VECTOR_SIGMA = 0.02
FIRST_NAMES = (
    "Avery",
    "Blair",
    "Cameron",
    "Dakota",
    "Eden",
    "Finley",
    "Gray",
    "Harper",
    "Indigo",
    "Jules",
    "Kendall",
    "Logan",
    "Morgan",
    "Noel",
    "Oakley",
    "Parker",
    "Quinn",
    "Reese",
    "Sawyer",
    "Tatum",
    "Uriel",
    "Vesper",
    "Wren",
    "Xander",
    "Yael",
    "Zion",
    "Ainsley",
    "Briar",
    "Corin",
    "Devon",
)
LAST_NAMES = (
    "Abbott",
    "Barlow",
    "Calloway",
    "Dunmore",
    "Ellery",
    "Fairfax",
    "Garrity",
    "Hollis",
    "Ironside",
    "Jessup",
    "Kestrel",
    "Lockhart",
    "Marlow",
    "Northcott",
    "Ormsby",
    "Pemberton",
    "Radley",
    "Stanhope",
    "Thackeray",
    "Underhill",
    "Vance",
    "Whitlock",
    "Yardley",
    "Zimmer",
)
FILLERS = ("well,", "so,", "right,", "okay,", "honestly,", "actually,")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def entity_map(dataset: str, clone_key: str, names: Iterable[str]) -> dict[str, str]:
    """Seed speaker name to this clone's replacement, distinct within the clone."""
    r = rng(dataset, "names", clone_key)
    used: set[str] = set()
    mapping: dict[str, str] = {}
    for name in sorted(set(names)):
        for _ in range(1000):
            cand = f"{r.choice(FIRST_NAMES)} {r.choice(LAST_NAMES)}"
            if cand not in used:
                break
        else:  # the pool has 720 pairs; a clone never has that many speakers
            raise RuntimeError("name pool exhausted for one clone")
        used.add(cand)
        mapping[name] = cand
    return mapping


def substitute(text: str, mapping: dict[str, str]) -> str:
    """Replace each seed name (whole words, longest first) by its clone replacement."""
    if not mapping or not text:
        return text
    keys = sorted(mapping, key=len, reverse=True)
    pattern = re.compile(r"(?<!\w)(" + "|".join(re.escape(k) for k in keys) + r")(?!\w)")
    return pattern.sub(lambda m: mapping[m.group(1)], text)


def jitter_text(text: str, dataset: str, clone_key: str) -> str:
    """Light, deterministic sentence jitter: now and then a sentence opens with a filler word.

    The draw is keyed by the sentence itself, so a sentence that appears in a transcript segment
    and again inside a search chunk is changed the same way in both.
    """
    out: list[str] = []
    for sentence in _SENTENCE_END.split(text):
        r = rng(dataset, "jitter", clone_key, sentence)
        if sentence and r.random() < 0.12 and not sentence[0].isdigit():
            sentence = f"{r.choice(FILLERS).capitalize()} {sentence[0].lower()}{sentence[1:]}"
        out.append(sentence)
    return " ".join(out)


def clone_text(text: str, dataset: str, clone_key: str, names: dict[str, str]) -> str:
    """Entity substitution followed by sentence jitter."""
    return jitter_text(substitute(text, names), dataset, clone_key)


def canary_phrase(dataset: str, file_uuid: str) -> str:
    """One unique, searchable token per file (alphanumeric, so no analyzer splits or stems it)."""
    digest = hashlib.sha256(f"{dataset}:canary:{file_uuid}".encode()).hexdigest()
    return "cnry" + digest[:12]


def jitter_vector(vector: list[float], dataset: str, doc_key: str) -> list[float]:
    """Add seeded Gaussian noise (sigma 0.02) and renormalise to unit length."""
    seed = int.from_bytes(hashlib.sha256(f"{dataset}:vec:{doc_key}".encode()).digest()[:8], "big")
    v = np.asarray(vector, dtype=np.float64)
    noisy = v + np.random.default_rng(seed).normal(0.0, VECTOR_SIGMA, size=v.shape)
    norm = float(np.linalg.norm(noisy))
    return [float(x) for x in (noisy / norm if norm else noisy)]


def spread_time(pop: Population, dataset: str, n: int, k: int) -> datetime:
    """An upload time inside the dataset window, weekdays 5x as likely as weekend days.

    Hours follow a working-day rhythm (09:00 to 17:59, peaking late morning and mid afternoon).
    """
    r = rng(dataset, "time", n, k)
    while True:
        day = pop.anchor - timedelta(days=1 + r.randrange(pop.window_days))
        if day.weekday() < 5 or r.random() < 0.2:
            break
    hour = r.choices(range(24), weights=_HOUR_WEIGHTS)[0]
    return day.replace(hour=hour, minute=r.randrange(60), second=r.randrange(60), microsecond=0)


_HOUR_WEIGHTS = tuple(
    {9: 6, 10: 9, 11: 9, 12: 4, 13: 5, 14: 8, 15: 8, 16: 6, 17: 3}.get(h, 0.3) for h in range(24)
)
