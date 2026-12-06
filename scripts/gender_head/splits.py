"""Speaker-level splits: a participant is on exactly one side, never split by turn.

A participant who speaks in meetings of more than one split goes to the evaluation side (test
before dev) and keeps only the pairs in that side's own meetings; their pairs in other splits are
dropped, so no voice that trains the head is ever scored (plan section 2.4).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

SIDES = ('train', 'dev', 'test')
_EVAL_FIRST = ('test', 'dev')


class SplitError(ValueError):
    """A participant sits on two sides of the split."""


@dataclass(frozen=True, slots=True)
class Split:
    """``sides`` maps participant id to its side; ``multi_split`` lists who was moved to evaluation."""

    sides: dict[str, str]
    multi_split: tuple[str, ...] = ()
    dropped_pairs: int = 0
    unassigned: tuple[str, ...] = field(default=())

    def side_of_pair(self, participant_id: str, meeting_split: str) -> str | None:
        """The side a (participant, meeting) pair belongs to, or ``None`` when it is dropped."""
        side = self.sides.get(participant_id)
        return side if side is not None and side == meeting_split else None


def build_split(pairs: Iterable[tuple[str, str]]) -> Split:
    """Assign participants from ``(participant_id, meeting_split)`` pairs.

    A meeting split outside ``train``/``dev``/``test`` (AMI has one ``unassigned`` meeting) is
    ignored; a participant who only speaks there is listed as unassigned.
    """
    seen: dict[str, set[str]] = {}
    all_pairs: list[tuple[str, str]] = []
    for pid, split in pairs:
        all_pairs.append((pid, split))
        seen.setdefault(pid, set())
        if split in SIDES:
            seen[pid].add(split)
    sides: dict[str, str] = {}
    multi: list[str] = []
    unassigned: list[str] = []
    for pid, splits in sorted(seen.items()):
        if not splits:
            unassigned.append(pid)
            continue
        side = next((s for s in _EVAL_FIRST if s in splits), 'train')
        sides[pid] = side
        if len(splits) > 1:
            multi.append(pid)
    dropped = sum(1 for pid, split in all_pairs if sides.get(pid) != split)
    return Split(sides, tuple(multi), dropped, tuple(unassigned))


def check_disjoint(row_sides: Iterable[tuple[str, str]]) -> None:
    """Raise when a participant has rows on two sides; called on what is about to be fitted."""
    seen: dict[str, str] = {}
    for pid, side in row_sides:
        if seen.setdefault(pid, side) != side:
            raise SplitError(f'{pid} has rows on both {seen[pid]!r} and {side!r}')
