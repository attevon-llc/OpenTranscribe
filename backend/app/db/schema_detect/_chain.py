"""Cumulative fingerprints for the schema-detection ladder.

Most revisions only add objects, so each arm is the previous arm's fingerprint plus the new
revision's probes. A chain is written once as ordered steps and every arm is a prefix of it;
a hand-copied conjunction per arm is a place for the copies to drift apart silently.
"""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.db.schema_detect.ladder import Arm
    from app.db.schema_detect.ladder import SchemaFacts

Term = Callable[["SchemaFacts"], bool]
#: One revision of a chain: its stamp and the probe terms it adds to the fingerprint.
Step = tuple[str, tuple[Term, ...]]


def _all(terms: Sequence[Term]) -> Term:
    return lambda f: all(term(f) for term in terms)


def chain_matcher(base: Term, steps: Sequence[Step]) -> Term:
    """The fingerprint of the newest step: *base* plus every step's terms."""
    return _all([base, *(t for _, terms in steps for t in terms)])


def chain_arms(
    base: Term, steps: Sequence[Step], *, exclude_successor: frozenset[str] = frozenset()
) -> tuple[Arm, ...]:
    """Ladder arms for *steps*, newest first.

    An arm of a revision named in *exclude_successor* also requires that the NEXT step's
    terms do not all hold: that revision's objects are all there is to tell it apart from
    its successor, so without the exclusion both arms describe the same database.
    """
    arms: list[Arm] = []
    for i, (revision, _) in enumerate(steps):
        fingerprint = chain_matcher(base, steps[: i + 1])
        if revision in exclude_successor:
            successor = _all(steps[i + 1][1])
            arms.append((_with_exclusion(fingerprint, successor), revision))
        else:
            arms.append((fingerprint, revision))
    return tuple(reversed(arms))


def _with_exclusion(fingerprint: Term, successor: Term) -> Term:
    return lambda f: fingerprint(f) and not successor(f)
