"""The category table the two AST audits (``audit_tests``, ``session_lifetime_audit``) print."""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Sequence
from typing import Protocol


class _Finding(Protocol):
    @property
    def category(self) -> str: ...
    @property
    def path(self) -> str: ...
    @property
    def line(self) -> int: ...
    @property
    def detail(self) -> str: ...


def print_category_table[F: _Finding](
    args: argparse.Namespace,
    findings: list[F],
    unallowed: list[F],
    backlog: list[F],
    accepted: int,
    categories: Sequence[str],
    width: int,
    where: Callable[[F], str],
) -> None:
    """Print the per-category counts and the first findings of each open category.

    Args:
        args: The parsed command line; ``root`` heads the table, ``list`` prints every finding.
        categories: Category names in report order.
        width: Column width of the category name.
        where: The name shown after ``path:line`` (a test name or a scope).
        findings: Every finding.
        unallowed: Findings neither allowlisted nor in the backlog.
        backlog: Findings deferred by the allowlist backlog.
        accepted: Number of findings the allowlist accepts.
    """
    counts = Counter(f.category for f in findings)
    backlog_counts = Counter(f.category for f in backlog)
    print(
        f'\n\033[1m{args.root}\033[0m — {len(findings)} findings: '
        f'{len(unallowed)} open, {len(backlog)} backlog, {accepted} accepted\n'
    )
    for category in categories:
        hits = [f for f in unallowed if f.category == category]
        total = counts.get(category, 0)
        colour = '\033[31m' if hits else '\033[32m'
        deferred = backlog_counts.get(category, 0)
        suffix = f', {deferred} backlog' if deferred else ''
        print(f'  {colour}{category:{width}s}\033[0m {len(hits):4d} open  ({total} total{suffix})')
        if args.list or len(hits) <= 5:
            for f in hits[: (None if args.list else 5)]:
                print(f'      {f.path}:{f.line} {where(f)} — {f.detail}')
        elif hits:
            print(f'      … {len(hits)} findings (--list)')
