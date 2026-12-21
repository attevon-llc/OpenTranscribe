"""Shared helpers of the guards that read Python source with ``ast`` (see ``_baseline.py``).

Names are resolved through a module's imports, so ``PIL.ImageDraw.text`` is never mistaken for
``sqlalchemy.text``. Adapted from OpenProcessor ``scripts/codegen/_ast_scan.py`` (9a16b79d2b).
"""

from __future__ import annotations

import ast
import os
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path


def worker_count() -> int:
    """Processes a guard may use: ``OT_AUDIT_WORKERS``, else min(8, cpus); 1 means serial."""
    return int(os.environ.get('OT_AUDIT_WORKERS') or min(8, os.cpu_count() or 1))


def map_files[Item, Result](
    fn: Callable[[Item], Result],
    items: Sequence[Item],
    *,
    initializer: Callable[[], None] | None = None,
) -> list[Result]:
    """``[fn(i) for i in items]``, over a process pool when more than one worker is allowed.

    ``Executor.map`` keeps the input order and raises the first failing item's exception in that
    order, so results and errors are the same serial or parallel. ``fn``, the items and the
    results must pickle; ``fn`` is a module-level function. ``initializer`` runs once in each
    pool worker only; a serial run stays on the caller's process as it is.
    """
    workers = worker_count()
    if workers <= 1 or len(items) < 2:
        return [fn(item) for item in items]
    with ProcessPoolExecutor(max_workers=workers, initializer=initializer) as pool:
        return list(pool.map(fn, items, chunksize=16))


def python_files(root: Path, prefix: str) -> list[str]:
    """Sorted repo-relative paths of every ``*.py`` under ``root/prefix`` (``__pycache__`` pruned)."""
    base = root / prefix
    found: list[str] = []
    for here, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d != '__pycache__']
        # Once per folder: relative_to on every file cost about a second over the tree.
        folder = Path(here).relative_to(root).as_posix()
        folder = '' if folder == '.' else f'{folder}/'
        found.extend(f'{folder}{f}' for f in files if f.endswith('.py'))
    return sorted(found)


def docstring_ids(tree: ast.AST) -> set[int]:
    """``id()`` of every docstring constant in the module."""
    found: set[int] = set()
    for node in [tree, *statements(tree)]:
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                found.add(id(body[0].value))
    return found


def string_text(node: ast.expr) -> str | None:
    """The text of a string constant or an f-string (``{}`` for each formatted value)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return ''.join(
            part.value if isinstance(part, ast.Constant) and isinstance(part.value, str) else '{}'
            for part in node.values
        )
    return None


def walk(tree: ast.AST) -> Iterator[ast.AST]:
    """Every node of ``tree``, parents before children (``ast.walk`` minus its deque/generator cost).

    Context markers (``Load``/``Store``/operators) carry no children and are skipped.
    """
    stack: list[ast.AST] = [tree]
    pop, push = stack.pop, stack.append
    while stack:
        node = pop()
        yield node
        for name in node._fields:
            child = getattr(node, name, None)
            if isinstance(child, list):
                for item in child:
                    if isinstance(item, ast.AST) and item._fields:
                        push(item)
            elif isinstance(child, ast.AST) and child._fields:
                push(child)


def statements(tree: ast.AST) -> list[ast.stmt]:
    """Every statement at any nesting, without descending into expressions (imports are statements)."""
    out: list[ast.stmt] = []
    pending: list[ast.AST] = [tree]
    while pending:
        node = pending.pop()
        for field in ('body', 'orelse', 'finalbody', 'handlers', 'cases'):
            for child in getattr(node, field, ()):
                out.append(child)
                pending.append(child)
    return out


def import_origins(tree: ast.AST, module: str = '', *, is_package: bool = False) -> dict[str, str]:
    """Local name -> dotted origin from the module's imports (also those under ``TYPE_CHECKING``).

    ``module`` is the dotted name of the file itself, to resolve relative imports; for a package
    ``__init__`` (``is_package``) the name is the package itself.
    """
    names: dict[str, str] = {}
    package = module.split('.') if is_package else module.split('.')[:-1] if module else []
    for node in statements(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names[alias.asname or alias.name.split('.')[0]] = (
                    alias.name if alias.asname else alias.name.split('.')[0]
                )
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[: len(package) - node.level + 1] if node.level > 1 else package
                prefix = '.'.join([*base, *([node.module] if node.module else [])])
            else:
                prefix = node.module or ''
            if not prefix:
                continue
            for alias in node.names:
                names[alias.asname or alias.name] = f'{prefix}.{alias.name}'
    return names


def dotted(node: ast.expr, origins: dict[str, str]) -> str | None:
    """The dotted origin of ``name`` or ``name.a.b``, ``None`` for anything else."""
    attrs: list[str] = []
    while isinstance(node, ast.Attribute):
        attrs.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name) or node.id not in origins:
        return None
    return '.'.join([origins[node.id], *reversed(attrs)])


_ORIG_WALK = ast.walk


def memoized_walk(node: ast.AST) -> Iterator[ast.AST]:
    """``ast.walk`` with the result cached on the node (same nodes, same BFS order).

    For a guard whose detectors re-walk the same subtrees, some nested inside a walk. Trees live
    for one file and are never mutated, so the cache is dropped with the tree.
    """
    cached: tuple[ast.AST, ...] | None = node.__dict__.get('_ot_walk')
    if cached is None:
        cached = tuple(_ORIG_WALK(node))
        node.__dict__['_ot_walk'] = cached
    return iter(cached)


def install_memoized_walk() -> None:
    """Replace ``ast.walk`` with :func:`memoized_walk` in this process."""
    vars(ast)['walk'] = memoized_walk
