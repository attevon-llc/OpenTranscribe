#!/usr/bin/env python3
"""Rule guard: a skipped, ignored or expected-fail test must say why, and an xfail is debt.

A finding is a skip site without a written reason, an unconditional skip, or an xfail. Findings
are counted per test file and recorded in ``scripts/guards/baselines/test_skips.txt``; the
baseline can only shrink, so a new reasonless skip fails the hook. A skip that fires on every
host is a deleted test, and a bug you cannot fix now is a tracked issue, not a silent skip.

The scan parses instead of matching lines, so a comment or a string that mentions ``pytest.skip()``
is not a site and a multi-line call is read whole:

* Python (``ast``): ``pytest.skip``, ``pytest.importorskip``, ``mark.skipif``,
  ``unittest.skipIf``/``skipUnless`` and ``skipTest`` need a non-empty reason (keyword, or the
  positional the API defines); ``mark.skip``, ``unittest.skip``, ``pytest.xfail``, ``mark.xfail``
  and ``expectedFailure`` are findings always.
* Rust: an attribute line ``#[ignore]`` without ``= "reason"``.
* TypeScript and JavaScript (vitest): ``.skip(``, ``.todo(``, ``xit(``, ``xdescribe(`` and
  ``.skipIf(`` without a ``// reason`` comment on the same line.

A test file is any tracked file under a ``tests``, ``__tests__``, ``e2e`` or ``spec`` directory,
a ``test_*`` / ``*_test.*`` file, or a ``*.test.*`` / ``*.spec.*`` file.

Usage::

    check_test_skips.py [--root DIR] [--baseline FILE] [--tighten] [--empty]
    check_test_skips.py --write-baseline --reason TEXT [--force]
    check_test_skips.py --report      # findings per file and per class
    check_test_skips.py --selftest
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl
import _verdict_cache

_HERE = Path(__file__).resolve().parent

TEST_PATH = re.compile(
    r'(^|/)(tests?|__tests__|e2e|spec)/|(^|/)test_[^/]*$|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$'
)
_RUST_IGNORE = re.compile(r'^\s*#\[ignore\b(.*)')
_RUST_REASON = re.compile(r'=\s*"[^"]*\S[^"]*"')
_TS_SITE = re.compile(r'\.(skip|skipIf|todo)\(|\bxit\(|\bxdescribe\(')
_TS_COMMENT = re.compile(r'//\s*\S')
_TS_LINE_COMMENT = re.compile(r'^\s*(//|\*|/\*)')

#: Python call chain suffix -> (class, positional index of the reason or None, always a finding).
_PY_CALLS: dict[str, tuple[str, int | None, bool]] = {
    'pytest.skip': ('skip', 0, False),
    'pytest.importorskip': ('importorskip', 2, False),
    'mark.skipif': ('skipif', None, False),
    'mark.skip': ('unconditional-skip', None, True),
    'unittest.skip': ('unconditional-skip', None, True),
    'unittest.skipIf': ('skipif', 1, False),
    'unittest.skipUnless': ('skipif', 1, False),
    'self.skipTest': ('skip', 0, False),
    'pytest.xfail': ('xfail', None, True),
    'mark.xfail': ('xfail', None, True),
    'unittest.expectedFailure': ('xfail', None, True),
}

#: Every ``_PY_CALLS`` key contains one of these, so a file without them has no site to find.
_PY_TOKENS = ('skip', 'xfail', 'expectedFailure')


def _may_contain_site(text: str) -> bool:
    """False only when the file cannot name any skip call (names are NFKC-normalised by Python)."""
    if not text.isascii():
        text = unicodedata.normalize('NFKC', text)
    return any(token in text for token in _PY_TOKENS)


def _chain(node: ast.expr) -> str:
    """Dotted name of an attribute chain (``pytest.mark.skipif``), or ``''``."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return '.'.join(reversed(parts))


def _py_kind(chain: str) -> str | None:
    """The ``_PY_CALLS`` key a chain ends with, or ``None``."""
    return next((k for k in _PY_CALLS if chain == k or chain.endswith('.' + k)), None)


def _has_reason(node: ast.expr) -> bool:
    """A reason is any expression but an empty or blank string literal."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and bool(node.value.strip())
    return True


def _py_findings(text: str) -> list[tuple[str, int]]:
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        msg = f'cannot parse: {exc}'
        raise bl.ScanError(msg) from exc
    if not _may_contain_site(text):
        return []
    found: list[tuple[str, int]] = []
    # ``ast.walk`` is breadth first, so a call is seen before its ``func`` attribute: one pass
    # is enough to know which attributes are the called ones.
    called: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            called.add(id(node.func))
            kind = _py_kind(_chain(node.func))
            if kind is None:
                continue
            cls, pos, always = _PY_CALLS[kind]
            reasons = [k.value for k in node.keywords if k.arg in ('reason', 'msg')]
            if pos is not None and len(node.args) > pos:
                reasons.append(node.args[pos])
            if always or not any(_has_reason(r) for r in reasons):
                found.append((cls, node.lineno))
        elif isinstance(node, ast.Attribute) and id(node) not in called:
            kind = _py_kind(_chain(node))
            if kind in ('mark.skip', 'mark.skipif', 'mark.xfail', 'unittest.expectedFailure'):
                found.append((_PY_CALLS[kind][0], node.lineno))
    return found


def _rust_findings(text: str) -> list[tuple[str, int]]:
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        m = _RUST_IGNORE.match(line)
        if m and not _RUST_REASON.search(m.group(1)):
            found.append(('ignore', n))
    return found


def _ts_findings(text: str) -> list[tuple[str, int]]:
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        if _TS_LINE_COMMENT.match(line):
            continue
        m = _TS_SITE.search(line)
        if m and not _TS_COMMENT.search(line[m.end() :]):
            found.append((m.group(0).strip('.(') or 'skip', n))
    return found


def classify(rel: str, text: str) -> list[tuple[str, int]]:
    """Findings ``(class, line)`` of one test file; other languages have none."""
    if rel.endswith('.py'):
        return _py_findings(text)
    if rel.endswith('.rs'):
        return _rust_findings(text)
    if re.search(r'\.(ts|tsx|js|jsx|mjs)$', rel):
        return _ts_findings(text)
    return []


def tracked_files(root: Path) -> list[str]:
    """Tracked paths; a failing ``git ls-files`` is a ``ScanError`` (never an empty pass)."""
    out = subprocess.run(
        ['git', '-C', str(root), 'ls-files', '-z'], capture_output=True, check=False
    )
    if out.returncode != 0:
        msg = f'git ls-files failed in {root}: {out.stderr.decode(errors="replace").strip()}'
        raise bl.ScanError(msg)
    return [p for p in out.stdout.decode().split('\0') if p]


def _file_findings(job: tuple[str, str]) -> list[tuple[str, int]]:
    """Findings of one ``(root, relative path)``. Module level, so a pool worker can run it."""
    root, rel = job
    try:
        text = (Path(root) / rel).read_text(encoding='utf-8', errors='replace')
    except OSError as exc:
        msg = f'cannot read {rel}: {exc}'
        raise bl.ScanError(msg) from exc
    try:
        return classify(rel, text)
    except bl.ScanError as exc:
        msg = f'{rel}: {exc}'
        raise bl.ScanError(msg) from exc


def findings_by_file(root: Path) -> dict[str, list[tuple[str, int]]]:
    """Findings per tracked test file. An unreadable or unparsable file raises ``ScanError``."""
    rels = [rel for rel in tracked_files(root) if TEST_PATH.search(rel)]
    all_hits = _verdict_cache.cached_map(
        _file_findings,
        [(str(root), rel) for rel in rels],
        name='test-skips',
        root=root,
        files=[root / rel for rel in rels],
        decode=lambda value: [(str(kind), int(line)) for kind, line in value],
    )
    return {rel: hits for rel, hits in zip(rels, all_hits, strict=True) if hits}


def scan(root: Path) -> dict[str, int]:
    """Findings per tracked test file."""
    return {rel: len(hits) for rel, hits in findings_by_file(root).items()}


def report(root: Path) -> int:
    """Print the findings per class and per file."""
    by_file = findings_by_file(root)
    classes: dict[str, int] = {}
    for hits in by_file.values():
        for cls, _ in hits:
            classes[cls] = classes.get(cls, 0) + 1
    for cls, n in sorted(classes.items()):
        print(f'{cls}\t{n}')
    for rel, hits in sorted(by_file.items()):
        print(f'{rel}\t{len(hits)}')
    print(f'total\t{sum(classes.values())} in {len(by_file)} file(s)')
    return 0


_SELFTEST = (
    (
        't/test_a.py',
        'import pytest\n@pytest.mark.skipif(\n    sys.platform == "x",\n    reason="why",\n)\ndef test(): pass\n',
        0,
    ),
    ('t/test_a.py', 'import pytest\nx = pytest.importorskip("x")\n', 1),
    ('t/test_a.py', 'import pytest\nx = pytest.importorskip("x", reason="optional dep")\n', 0),
    ('t/test_a.py', '# call pytest.skip() here\ns = "pytest.skip()"\n', 0),
    ('t/test_a.py', 'import pytest\ndef test():\n    pytest.skip()\n', 1),
    (
        't/test_a.py',
        'import pytest\n@pytest.mark.xfail(strict=True, reason="bug")\ndef test(): pass\n',
        1,
    ),
    ('t/a.rs', '#[ignore]\nfn t() {}\n', 1),
    ('t/a.rs', '#[ignore = "needs a GPU"]\nfn t() {}\n', 0),
    ('t/a.test.ts', "it.skip('x', () => {});\n", 1),
    ('t/a.test.ts', "it.skip('x', () => {}); // blocked on a fix\n", 0),
)


def selftest() -> int:
    """Run the planted cases; returns 1 on the first wrong answer."""
    for rel, text, want in _SELFTEST:
        got = len(classify(rel, text))
        if got != want:
            print(
                f'selftest FAILED: {rel} {text!r}: {got} finding(s), wanted {want}', file=sys.stderr
            )
            return 1
    print(f'selftest ok: {len(_SELFTEST)} cases')
    return 0


def main(argv: list[str] | None = None) -> int:
    """Command-line entry; returns the process exit code."""
    args = sys.argv[1:] if argv is None else argv
    if '--selftest' in args:
        return selftest()
    if '--report' in args:
        rest = [a for a in args if a != '--report']
        root = (
            Path(rest[rest.index('--root') + 1])
            if '--root' in rest
            else bl.find_root(_HERE, ('scripts/guards/_baseline.py',))
        )
        try:
            return report(root)
        except bl.ScanError as exc:
            print(f'error: {exc}', file=sys.stderr)
            return 2
    return bl.run_scan_guard(
        argv,
        doc=__doc__ or '',
        here=_HERE,
        marker='scripts/guards/_baseline.py',
        baseline_name='test_skips.txt',
        scan=scan,
        unit='finding(s)',
        heading='ERROR: a skipped, ignored or xfail test needs a written reason (findings only fall)',
        ok_message=lambda f: (
            f'test skips: {sum(f.values())} finding(s) in {len(f)} file(s), none over the baseline'
        ),
    )


if __name__ == '__main__':
    sys.exit(main())
