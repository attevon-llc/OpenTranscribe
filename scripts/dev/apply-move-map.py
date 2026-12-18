#!/usr/bin/env python3
"""Apply rows of the move ledger and keep every reference to a moved file true.

The ledger is every ``docs/design/repo-hardening/inventory/move-map*.tsv`` read as one table
(layout standard L5). Run from the repository root with the backend venv (it needs LibCST):

    PY=backend/venv/bin/python
    $PY scripts/dev/apply-move-map.py --rows ROOT-2                  # move, then rewrite references
    $PY scripts/dev/apply-move-map.py --rows FE-2 --under frontend/src/lib/   # one folder per commit
    $PY scripts/dev/apply-move-map.py --rows BE-6 --dry-run          # print, change nothing
    $PY scripts/dev/apply-move-map.py --check                        # leftover references
    $PY scripts/dev/apply-move-map.py --coverage backend/app         # one row per tracked path
    $PY scripts/dev/apply-move-map.py --self-paths --rows ROOT-3     # own-location lines to read
    $PY scripts/dev/apply-move-map.py --rehearse --rows BE-6         # try it on a copy of HEAD

``--rows WORK_ITEM``
    ``git mv`` each row of the work item that is not applied yet, then rewrite, in every
    tracked file, the references to the old paths of all its rows, applied ones included. So
    it is safe to run twice, and running it again after a merge fixes references the merge
    brought in. A moving Python file's ``parents[N]`` and ``.parent`` chains after ``__file__``
    are shifted in the same step. DELETE rows are printed, not removed. Nothing is staged
    except the moves: read ``git diff``, then ``git add``.
    ``--into PREFIX`` narrows the rows to those whose NEW path starts with PREFIX (loose files
    that go to different folders, one destination per commit).
    ``--under PREFIX`` narrows the rows to those whose OLD path starts with PREFIX; a row that
    moves a file from elsewhere INTO the prefix is not taken.
    Guard baselines (``scripts/guards/baselines/*.txt``) are rewritten like any other file, so
    a baseline keyed by path then names the new paths; run the guard's ``--tighten`` after the
    move so the baseline is re-sorted and re-counted before the commit.
    A ``REVIEW path:line`` line is a reference the tool saw and would not settle (two files it
    could be, a shell variable the file does not set): fix it by hand, or mark it ``keep``.
``--check``
    Exit 1 and one line per leftover reference to the old path of an APPLIED row (old path
    gone, new path tracked). Rows not applied yet are ignored.
``--coverage TREE``
    Exit 1 when a tracked path under TREE has no row, or a row names a path that is gone.
``--self-paths [--rows WORK_ITEM]``
    List the lines of moving files that find other files from the file's own location.
``--rehearse [--rows WORK_ITEM]``
    Apply the work item (every one with a row left to move, when none is named) to a
    ``git archive`` copy of HEAD under ``.claude/tmp/move-map/``, then ``--check`` it and apply
    it again there. Exit 1 when ``--check`` still finds something the tool can rewrite or the
    second run is not empty. This checkout is not written; the copy is deleted. Minutes per
    work item. Run it after changing this tool and before a lane applies a work item.

Keeping an old path on purpose: write ``move-map: keep`` on the line, in a comment of the
file's kind (``# move-map: keep``, ``{/*move-map: keep*/}`` in an MDX page, ``// move-map: keep``). The
line is then never rewritten and never reported by ``--check``. In Python the comment ends a
simple statement and covers all of it. No file uses the marker yet.

Exit codes: 0 done or clean, 1 findings (``--check``, ``--coverage``), 2 the ledger breaks a
rule or a row is in a state the tool will not guess about (both paths tracked, or neither).

Reference forms rewritten: ``move_map/text.py`` and ``refs.py`` (text), ``shell_refs.py``,
``script_refs.py``, ``python_refs.py`` (syntax tree), ``self_paths.py``; reported only:
``move_map/globs.py``. Never rewritten: ``docs/design/repo-hardening/``, ``CHANGELOG.md``, the parity ledgers, the
vendored legal documents (``backend/app/legal/documents/``, pinned by sha256), and this tool
and its tests (their example paths).
"""

from __future__ import annotations

import sys

from move_map.cli import main

if __name__ == '__main__':
    sys.exit(main(None, __doc__ or ''))
