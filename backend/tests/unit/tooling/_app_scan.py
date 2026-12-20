"""Shared pieces of the AST guards that scan ``backend/app`` for a forbidden read.

``enclosing_function_names`` maps every AST node to the name of the function around it;
``all_sites`` runs a per-file ``scan(source, relative_path)`` over the whole app tree and
``is_allowed`` matches a ``path::function`` site, or its whole file, against an allowlist.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from collections.abc import Collection
from pathlib import Path

from tests.fixtures.repo_scan import cached_scan

APP_ROOT = Path(__file__).resolve().parents[3] / "app"


def enclosing_function_names(tree: ast.AST) -> dict[int, str]:
    """``id(node) -> name of the innermost function containing it`` (``<module>`` outside one)."""
    names: dict[int, str] = {}

    def visit(node: ast.AST, current: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = current
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                inner = child.name
            names[id(child)] = inner
            visit(child, inner)

    visit(tree, "<module>")
    return names


def is_allowed(site: str, allowed: Collection[str]) -> bool:
    """A ``path::function`` site is allowed by its own entry or by its file's."""
    return site in allowed or site.split("::", 1)[0] in allowed


def all_sites(scan: Callable[[str, str], list[str]]) -> set[str]:
    """Every site ``scan`` reports across the ``app`` tree (once per tree content, repo_scan)."""

    def sweep() -> list[str]:
        sites: set[str] = set()
        for path in sorted(APP_ROOT.rglob("*.py")):
            sites.update(scan(path.read_text(), path.relative_to(APP_ROOT).as_posix()))
        return sorted(sites)

    return set(cached_scan(f"{__name__}.all_sites.{scan.__module__}.{scan.__qualname__}", sweep))
