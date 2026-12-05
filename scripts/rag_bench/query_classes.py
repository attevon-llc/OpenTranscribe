"""Scoring for the non-nDCG query classes of ``--surface search`` (#1076 SQ-E).

``operator`` queries (``speaker:``, ``tag:``, quoted phrases, ``-term``, ``OR``) have an exact
gold file set by construction, so they are scored as set precision and recall and must both
equal 1.0: a missed or extra file is a correctness bug, not a ranking nuance.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping


def set_precision_recall(gold: Collection[str], returned: Collection[str]) -> tuple[float, float]:
    """Precision and recall of the returned file set against the exact gold set."""
    gold_set, returned_set = set(gold), set(returned)
    hits = len(gold_set & returned_set)
    precision = hits / len(returned_set) if returned_set else (1.0 if not gold_set else 0.0)
    recall = hits / len(gold_set) if gold_set else 1.0
    return precision, recall


def operator_violations(
    gold: Mapping[str, Collection[str]], returned: Mapping[str, Collection[str]]
) -> list[str]:
    """Operator queries whose result set is not exactly the gold set."""
    problems = []
    for query_id in sorted(gold):
        precision, recall = set_precision_recall(gold[query_id], returned.get(query_id, ()))
        if precision < 1.0 or recall < 1.0:
            problems.append(
                f'operator/{query_id}: precision {precision:.3f}, recall {recall:.3f} (both must be 1.0)'
            )
    return problems
