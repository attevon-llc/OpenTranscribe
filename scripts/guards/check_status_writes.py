#!/usr/bin/env python3
"""State-machine ratchet: a row's ``status`` is written by a named transition, not by ``x.status = ...``.

One counter per file (baseline key: the repo-relative path), each of which may only go down:

* a plain assignment ``<expr>.status = ...`` (also annotated, tuple-unpacked and ``for`` targets)
  whose target object is not ``self`` / ``cls`` (an object setting its own field in ``__init__`` is
  not a row transition), and
* ``setattr(<expr>, 'status', ...)``.

The job state machine is ``app/services/jobs/task_status.py`` (task rows: ``update_task_status``,
``settle_task_row``, ``fail_stale_rows``) and ``app/services/files/file_status.py`` (file rows:
``update_media_file_status``, ``set_media_file_status``); a direct write elsewhere skips the run
fence, the quarantine and hold rules and the file-status aggregate (D-004 was one: a handler failed
the run it had just dispatched). Rows of other domains count too: each has its own state-machine
module (watch-source rows, the erasure ledger, takedown links and notifications), or its status
moves in an ``UPDATE`` of its repository module. Only the state-machine modules are allowlisted
(``allowlists/status_writes.txt``, pinned by ``test_guard_status_writes.py``); the baseline is
empty and on the ``ZERO`` list (D-007).

Usage:
    check_status_writes.py [--root DIR] [--baseline FILE] [--tighten]
    check_status_writes.py --write-baseline --reason TEXT [--force]
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _ast_scan
import _baseline

APP_DIR = 'backend/app'
_OWN_OBJECT = frozenset({'self', 'cls'})


def _is_row_status(target: ast.expr) -> bool:
    """``<expr>.status`` where ``<expr>`` is not the object's own ``self`` / ``cls``."""
    if not isinstance(target, ast.Attribute) or target.attr != 'status':
        return False
    return not (isinstance(target.value, ast.Name) and target.value.id in _OWN_OBJECT)


def _targets(node: ast.AST) -> list[ast.expr]:
    if isinstance(node, ast.Assign):
        found = list(node.targets)
    elif (isinstance(node, ast.AnnAssign) and node.value is not None) or isinstance(
        node, ast.For | ast.AsyncFor | ast.comprehension
    ):
        found = [node.target]
    else:
        return []
    flat: list[ast.expr] = []
    while found:
        item = found.pop()
        if isinstance(item, ast.Tuple | ast.List):
            found.extend(item.elts)
        elif isinstance(item, ast.Starred):
            found.append(item.value)
        else:
            flat.append(item)
    return flat


def _is_setattr_status(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == 'setattr'
        and len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == 'status'
        and not (isinstance(node.args[0], ast.Name) and node.args[0].id in _OWN_OBJECT)
    )


def count_writes(source: str, rel: str) -> int:
    """Direct row-status writes in one module's ``source``."""
    tree = ast.parse(source, filename=rel)
    total = 0
    for node in _ast_scan.walk(tree):
        total += sum(1 for t in _targets(node) if _is_row_status(t))
        total += _is_setattr_status(node)
    return total


def scan(root: Path) -> dict[str, int]:
    """Baseline-shaped findings (path -> writes) for every module under ``backend/app``."""
    if not (root / APP_DIR).is_dir():
        msg = f'{root / APP_DIR} is not a directory'
        raise _baseline.ScanError(msg)
    findings: dict[str, int] = {}
    for rel in _ast_scan.python_files(root, APP_DIR):
        try:
            source = (root / rel).read_text(encoding='utf-8')
            # A module without the word cannot hold a write: skip the parse for speed.
            count = count_writes(source, rel) if 'status' in source else 0
        except (SyntaxError, ValueError, UnicodeDecodeError) as exc:
            msg = f'cannot parse {rel}: {exc}'
            raise _baseline.ScanError(msg) from exc
        if count:
            findings[rel] = count
    return findings


def main(argv: list[str] | None = None) -> int:
    """Run the ratchet; exit 0 clean, 1 on a finding, 2 on an unusable scan."""
    code: int = _baseline.run_scan_guard(
        argv,
        doc=__doc__ or '',
        here=Path(__file__).resolve(),
        marker=APP_DIR,
        baseline_name='status_writes.txt',
        allowlist_name='status_writes.txt',
        scan=scan,
        unit='direct status write(s)',
        heading=(
            'A row status written with `x.status = ...` instead of a named transition. Use '
            'update_task_status / settle_task_row / fail_stale_rows (task rows) or '
            'update_media_file_status '
            '(file rows), or add a named transition function for the row type. Never add a '
            'line to baselines/status_writes.txt to hide a new write:'
        ),
        ok_message=lambda f: f'status writes: ok ({len(f)} baselined file(s))',
    )
    return code


if __name__ == '__main__':
    sys.exit(main())
