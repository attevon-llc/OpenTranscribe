"""Seeded population model: how many files, comments, tags and collections each user holds.

Plan section 6. Every draw comes from ``rng(dataset, ...)``, a generator keyed by the dataset id and
the entity it describes, so the result for user ``n`` never depends on any other user or on the
order they are visited in. Two builds of one dataset id are identical; a different id gives a
different library.
"""

from __future__ import annotations

import hashlib
import math
import random
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from functools import lru_cache
from itertools import accumulate
from pathlib import Path
from typing import Any

import yaml

POPULATION_FILE = Path(__file__).with_name("population.yaml")


def rng(dataset: str, *parts: object) -> random.Random:
    """A generator keyed by the dataset id and the entity ``parts`` (stable across processes)."""
    digest = hashlib.sha256(":".join((dataset, *map(str, parts))).encode()).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))  # noqa: S311 - seeded, reproducible draws  # nosec B311 - seeded, reproducible draws


def poisson(r: random.Random, mean: float) -> int:
    """Knuth's Poisson draw; exact and cheap for the small means used here."""
    limit, k, p = math.exp(-mean), 0, 1.0
    while True:
        p *= r.random()
        if p <= limit:
            return k
        k += 1


def geometric(r: random.Random, mean: float) -> int:
    """A geometric draw on 1, 2, ... with the given mean."""
    return 1 + int(math.log(1.0 - r.random()) / math.log(1.0 - 1.0 / mean))


@dataclass(frozen=True)
class Tier:
    """A named data-scale tier: registered users and the peak bots that log in."""

    name: str
    users: int
    active_bots: int


@dataclass(frozen=True)
class FilePlan:
    """What one file carries besides its transcript."""

    comments: int
    edits: int
    tags: tuple[int, ...]  # indexes into the vocabulary, distinct


@dataclass(frozen=True)
class UserPlan:
    """What one user holds."""

    index: int
    files: int
    collections: int
    shared_collections: int
    conversations: int


@dataclass(frozen=True)
class Population:
    """The distributions of plan section 6, loaded from ``population.yaml``."""

    files_median: float
    files_mean: float
    files_cap: int
    comments_none: float
    comments_mean: float
    edits_none: float
    edits_mean: float
    tags_max: int
    zipf: float
    collections_mean: float
    collections_shared: float
    chat_none: float
    chat_conversations_mean: float
    chat_messages_mean: float
    window_days: int
    anchor: datetime
    tiers: dict[str, Tier]
    vocabulary: tuple[str, ...]
    _zipf_cum: tuple[float, ...] = field(default=(), repr=False, compare=False)

    @classmethod
    def from_mapping(cls, raw: dict[str, Any]) -> Population:
        """Build from the parsed YAML mapping."""
        vocab = tuple(raw["vocabulary"])
        weights = [
            1.0 / (rank ** raw["tags"]["zipf_exponent"]) for rank in range(1, len(vocab) + 1)
        ]
        return cls(
            files_median=raw["files_per_user"]["median"],
            files_mean=raw["files_per_user"]["mean"],
            files_cap=raw["files_per_user"]["cap"],
            comments_none=raw["comments"]["share_without"],
            comments_mean=raw["comments"]["poisson_mean"],
            edits_none=raw["edits"]["share_without"],
            edits_mean=raw["edits"]["geometric_mean"],
            tags_max=raw["tags"]["max_per_file"],
            zipf=raw["tags"]["zipf_exponent"],
            collections_mean=raw["collections"]["poisson_mean"],
            collections_shared=raw["collections"]["share_shared"],
            chat_none=raw["chat"]["share_without"],
            chat_conversations_mean=raw["chat"]["conversations_poisson_mean"],
            chat_messages_mean=raw["chat"]["messages_mean"],
            window_days=raw["window_days"],
            anchor=datetime.fromisoformat(raw["anchor"]),
            tiers={k: Tier(k, v["users"], v["active_bots"]) for k, v in raw["tiers"].items()},
            vocabulary=vocab,
            _zipf_cum=tuple(accumulate(weights)),
        )

    @classmethod
    @lru_cache(maxsize=1)
    def load(cls) -> Population:
        """The shipped population."""
        return cls.from_mapping(yaml.safe_load(POPULATION_FILE.read_text(encoding="utf-8")))

    def plan_user(self, dataset: str, n: int) -> UserPlan:
        """Files, collections and chat volume of user ``n`` (1-based)."""
        r = rng(dataset, "user", n)
        sigma = math.sqrt(2.0 * math.log(self.files_mean / self.files_median))
        files = max(
            1, min(self.files_cap, round(r.lognormvariate(math.log(self.files_median), sigma)))
        )
        collections = poisson(r, self.collections_mean)
        shared = sum(r.random() < self.collections_shared for _ in range(collections))
        chat = 0 if r.random() < self.chat_none else poisson(r, self.chat_conversations_mean)
        return UserPlan(n, files, collections, shared, chat)

    def plan_file(self, dataset: str, n: int, k: int) -> FilePlan:
        """Comments, edits and tags of the ``k``-th file of user ``n``."""
        r = rng(dataset, "file", n, k)
        comments = 0 if r.random() < self.comments_none else poisson(r, self.comments_mean)
        edits = 0 if r.random() < self.edits_none else geometric(r, self.edits_mean)
        wanted = min(r.randint(0, self.tags_max), len(self.vocabulary))
        chosen: list[int] = []
        while len(chosen) < wanted:
            pick = r.choices(range(len(self.vocabulary)), cum_weights=self._zipf_cum)[0]
            if pick not in chosen:
                chosen.append(pick)
        return FilePlan(comments, edits, tuple(sorted(chosen)))

    def tier(self, name: str) -> Tier:
        """A tier by name; raises ``KeyError`` listing the known names."""
        if name not in self.tiers:
            raise KeyError(f"unknown tier {name!r}; known: {sorted(self.tiers)}")
        return self.tiers[name]


def plan_totals(pop: Population, dataset: str, users: int) -> dict[str, int]:
    """Exact row counts the fast path will write for ``users`` users (the ``plan`` output)."""
    totals = dict.fromkeys(
        (
            "users",
            "files",
            "comments",
            "edits",
            "file_tags",
            "collections",
            "shared_collections",
            "conversations",
            "chat_messages",
        ),
        0,
    )
    totals["users"] = users
    for n in range(1, users + 1):
        up = pop.plan_user(dataset, n)
        totals["files"] += up.files
        totals["collections"] += up.collections
        totals["shared_collections"] += up.shared_collections
        totals["conversations"] += up.conversations
        totals["chat_messages"] += up.conversations * round(pop.chat_messages_mean)
        for k in range(1, up.files + 1):
            fp = pop.plan_file(dataset, n, k)
            totals["comments"] += fp.comments
            totals["edits"] += fp.edits
            totals["file_tags"] += len(fp.tags)
    return totals
