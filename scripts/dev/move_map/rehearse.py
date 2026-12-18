"""``--rehearse``: apply a work item to a copy of ``HEAD`` and prove the result settles.

For each work item: copy the committed tree with ``git archive HEAD`` into
``.claude/tmp/move-map/ot-redcheck.*`` of the main checkout, ``--rows`` it there, then run
``--check`` and ``--rows`` a second time. Clean means the second run would rewrite nothing and
``--check`` reports no reference the tool itself can rewrite. The copy is deleted afterwards
and this checkout is never written. A work item takes minutes: the tool reads every tracked
file three times.

Not counted against a work item: a ``REVIEW`` line (the tool will not settle it, a person
does) and a reference to a file a DELETE row removed (the work item removes those by hand).
"""

from __future__ import annotations

import contextlib
import io
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

#: (the copy, the arguments after ``--repo COPY``) -> exit code; what it prints is captured.
Tool = Callable[[Path, list[str]], int]
SCRATCH = Path('.claude') / 'tmp' / 'move-map'


def _git(folder: Path, *arguments: str) -> str:
    done = subprocess.run(
        ['git', *arguments], cwd=folder, capture_output=True, text=True, check=True
    )
    return done.stdout


@contextlib.contextmanager
def head_copy(repo: Path) -> Iterator[Path]:
    """A throwaway git tree holding the files of ``HEAD``, all in its index; deleted on exit."""
    common = (repo / _git(repo, 'rev-parse', '--git-common-dir').strip()).resolve()
    scratch = common.parent / SCRATCH
    scratch.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix='ot-redcheck.', dir=scratch))
    try:
        archive = root.with_suffix('.tar')
        _git(repo, 'archive', '--output', str(archive), 'HEAD')
        shutil.unpack_archive(archive, root, filter='data')
        archive.unlink()
        _git(root, 'init', '--quiet')
        _git(root, 'add', '--all', '--force')  # HEAD holds files a .gitignore names
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)
        with contextlib.suppress(OSError):
            scratch.rmdir()  # only when no other rehearsal is using it


def _printed(tool: Tool, root: Path, arguments: list[str]) -> tuple[int, list[str]]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = tool(root, arguments)
    return code, out.getvalue().splitlines()


def one(repo: Path, item: str, tool: Tool) -> list[str]:
    """What is wrong after rehearsing one work item (empty when it settles)."""
    with head_copy(repo) as root:
        code, first = _printed(tool, root, ['--rows', item])
        if code:
            return [f'--rows exits {code}', *first[-20:]]
        _, checked = _printed(tool, root, ['--check'])
        _, second = _printed(tool, root, ['--rows', item, '--dry-run'])
    print(f'{item}: {first[-1].partition(": ")[2]}')
    for line in first:
        if line.startswith(('REVIEW ', 'GLOB ', 'READ BY HAND ')):
            print(f'  {line}')
    leftover = [line for line in checked if '  ->  ' in line and '<deleted>/' not in line]
    leftover += [line for line in checked if line.endswith(': names an old path')]
    again = [line for line in second if line.startswith(('rewrite ', 'move '))]
    return [f'--check: {line}' for line in leftover] + [f'second run: {line}' for line in again]


def run(repo: Path, items: list[str], tool: Tool) -> int:
    """Rehearse each work item; exit 1 when any of them does not settle."""
    failed = False
    for item in items:
        problems = one(repo, item, tool)
        failed = failed or bool(problems)
        print(
            '\n'.join(f'  {line}' for line in problems)
            or f'{item}: settles (check clean, a second run rewrites nothing)'
        )
    return 1 if failed else 0
