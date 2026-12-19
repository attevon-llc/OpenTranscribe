#!/usr/bin/env python3
"""Ratchet guard: every suppression names a rule and says why, in every language.

A bare suppression silences every present and future finding on its line. Three ratchets, all
shrinking, share one scan:

* ``baselines/suppressions.txt`` (kept at zero): a suppression with no rule at all. ``noqa``
  with no code or no written reason, ``type: ignore`` without ``[code]``, ``nosec`` without a bandit
  id, a ``nosec`` whose id is in bandit ``skips`` (``nosec-dead``: bandit never runs it), ``eslint-disable`` without a rule, any ``@ts-ignore`` or ``@ts-nocheck``, ``svelte-ignore``
  without a rule. Key ``kind::path``.
* ``baselines/suppression_reasons.txt``: a suppression that has its rule but no written reason on
  the same line or in a comment on the line above: ``nosec``, ``fmt: skip|off``,
  ``pragma: no cover``, ``eslint-disable``, ``@ts-expect-error``, ``shellcheck disable``,
  ``hadolint ignore``, ``stylelint-disable``, ``markdownlint-disable``, ``gitleaks:allow``,
  ``trivy:ignore`` and ``dockerfile-exempt: <reason>``. A shell, hadolint, stylelint, markdownlint
  or trivy directive with no rule id counts here too. Key ``kind::path``.
* ``limits/suppression_counts.txt``: every suppression of every kind (a ``# mypy: disable-error-code=`` file pragma is the kind ``mypy-pragma``) (also the reasoned ones)
  per ``kind::tree``, plus Rust ``#[expect(`` outside test code. A new suppression fails unless
  ``allowlists/suppressions.txt`` holds ``kind::tree<TAB>extra<TAB>phase-review <reason>``.

A reason is a separator (``--``, `` - ``, ``#``, ``;``) followed by a word, or two plain words after
the rule id. The tail of the directive line and a pure comment on the line above both count.

Scope: tracked files (``git ls-files``). Python is read with ``tokenize`` so string literals are
never matched; every other language is matched on comment syntax, so a string literal that merely
looks like a comment (``'// @ts-ignore'``) is matched too. A file that cannot be read or tokenised
fails the run (exit 2).

With file arguments (the commit-stage hook passes the staged files) the same rules apply to those
files only: the per-file baselines are compared on those paths alone, and the per-tree counts
are compared only when a file holds more suppressions of a kind than at ``HEAD`` (then the whole
tree is counted). Lowered and stale entries elsewhere are the push stage's to report; ``--tighten``
and ``--write-baseline`` need the whole tree.

A fourth ratchet counts every *reasoned* ``# type: ignore[code]`` per ``path::code`` (baseline
``baselines/type_ignore.txt``, shrinking to 0). ``allowlists/type_ignore.txt`` holds only a genuine
stub gap (``stub-gap <upstream issue url>``); ``check_hidden_mypy.py`` measures what the remaining
ignores actually hide.

Usage::

    check_suppressions.py [--root DIR] [--baseline FILE] [--reasons-baseline FILE]
                          [--counts-baseline FILE] [--allowlist FILE] [--type-ignore-baseline FILE]
    check_suppressions.py --tighten
    check_suppressions.py FILE...        # commit stage: only these files (see below)
    check_suppressions.py --empty        # the true counts and every unreasoned site
    check_suppressions.py --write-baseline --reason TEXT [--force] [--only type-ignore|reasons|counts]
"""

from __future__ import annotations

import argparse
import io
import re
import subprocess
import sys
import tokenize
import tomllib
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve().parent
_ALLOW_CLASSES = ('phase-review',)


@dataclass(frozen=True)
class Site:
    """One suppression: ``hard`` = no rule at all, ``reasoned`` = a written reason is present."""

    kind: str
    hard: bool = False
    reasoned: bool = True


# --- reasons ---------------------------------------------------------------------------------

_NOQA = re.compile(r'(?:^|#)\s*(?:ruff:\s*)?noqa\b(?P<tail>[^\n]*)', re.IGNORECASE)
_NOQA_CODES = re.compile(
    r'\s*:\s*(?P<codes>[A-Z]+[0-9]+(?:[\s,]+[A-Z]+[0-9]+)*)(?P<rest>.*)', re.DOTALL
)
# Other directives that may follow a noqa on the same line; they are not a written reason.
_OTHER_DIRECTIVES = re.compile(
    r'type:\s*ignore(?:\[[^\]]*\])?|nosec\b[^#]*|pragma:[^#]*|pylint:[^#]*|fmt:\s*\w+'
    r'|noqa\b(?:\s*:\s*[A-Z]+[0-9]+(?:[\s,]+[A-Z]+[0-9]+)*)?',
    re.IGNORECASE,
)
_TYPE_IGNORE = re.compile(r'(?:^|#)\s*type:\s*ignore\b(?P<tail>[^\n]*)')
_TYPE_IGNORE_CODE = re.compile(r'\[\s*[\w-]+(?:\s*,\s*[\w-]+)*\s*\]')
_NOSEC = re.compile(r'(?:^|#)\s*nosec\b(?P<tail>[^\n]*)', re.IGNORECASE)
_NOSEC_ID = re.compile(r'\s*:?\s*(?P<id>B\d{3})\b')
_MYPY_PRAGMA = re.compile(r'^#\s*mypy:\s*(?:disable-error-code|ignore-errors)\b')
_SEPARATOR = re.compile(r'(?:\s--\s|\s-\s|\s\u2014\s|#|;)\s*(?P<text>.*)')
_PLAIN_WORD = re.compile(r"^[A-Za-z][a-z']{2,}$")
_DIRECTIVE_WORDS = frozenset(
    ('disable', 'skip', 'off', 'allow', 'ignore', 'cover', 'exempt', 'expect', 'error', 'line')
)
_ANY_DIRECTIVE = re.compile(
    r'noqa|nosec|fmt:|pragma:|shellcheck|hadolint|eslint-|ts-ignore|ts-nocheck|ts-expect-error'
    r'|svelte-ignore|stylelint-|gitleaks:|markdownlint-|trivy:|dockerfile-exempt|type:\s*ignore',
    re.IGNORECASE,
)


# A shebang, an encoding line or another tool's pragma sits above code and holds words ("bin",
# "bash") without explaining anything, so it must never stand in as the reason for the line below.
_NON_PROSE = re.compile(
    r'^(?:#!|-\*-)|-\*-\s*$'
    r'|^(?:#|//|/\*|\*)\s*(?:vim?|coding|mypy|pylint|pyright|pytype|isort|flake8|ruff|yapf|black)\s*[:=]',
    re.IGNORECASE,
)


def _has_reason(text: str) -> bool:
    text = _OTHER_DIRECTIVES.sub(' ', text)
    return re.search(r'[A-Za-z]{3,}', text) is not None


def _reason_in(tail: str) -> bool:
    """A written reason in the text after a directive: after a separator, or two plain words."""
    tail = re.sub(r'\s*(?:-->|\*/).*$', '', _OTHER_DIRECTIVES.sub(' ', tail))
    sep = _SEPARATOR.search(tail)
    if sep and re.search(r'[A-Za-z]{3,}', sep.group('text')):
        return True
    words = [w for w in tail.split() if _PLAIN_WORD.match(w) and w.lower() not in _DIRECTIVE_WORDS]
    return len(words) >= 2


def _comment_above(prev: str) -> bool:
    """True when ``prev`` is a pure prose comment line: words, no directive, no shebang or pragma."""
    text = prev.strip()
    if not text.startswith(('#', '//', '/*', '*', '<!--')) or _ANY_DIRECTIVE.search(text):
        return False
    if _NON_PROSE.search(text):
        return False
    return len(re.findall(r'[A-Za-z]{3,}', text)) >= 2


def _reasoned(tail: str, prev: str) -> bool:
    return _reason_in(tail) or _comment_above(prev)


# --- line kinds (every language except Python's own three) --------------------------------------

_OPEN = r'(?:#|//|/\*|<!--)\s*'
_ID = r'@?[A-Za-z]\w*(?:[-/.@]\w+)*'


@dataclass(frozen=True)
class _Line:
    kind: str
    pattern: re.Pattern[str]
    rule: re.Pattern[str] | None  # what must open the tail; None = no rule needed


def _line(kind: str, body: str, rule: str | None) -> _Line:
    return _Line(
        kind,
        re.compile(_OPEN + body + r'(?P<tail>[^\n]*)'),
        re.compile(rule) if rule else None,
    )


_PY_LINES = (
    _line('fmt', r'fmt:\s*(?:skip|off)\b', None),
    _line('pragma-no-cover', r'pragma:\s*no\s+cover\b', None),
    _line('gitleaks-allow', r'gitleaks:allow\b', None),
)
_SHELL = _line('shellcheck-disable', r'shellcheck\s+disable\b', r'\s*=\s*SC\d+')
_HADOLINT = _line('hadolint-ignore', r'hadolint\s+ignore\b', r'\s*=\s*(?:DL|SC)\d+')
_TRIVY = _line('trivy-ignore', r'trivy:ignore\b', r':\S+')
_EXEMPT = _line('dockerfile-exempt', r'dockerfile-exempt\b', r'\s*:')
_STYLELINT = _line('stylelint-disable', r'stylelint-disable(?:-next-line|-line)?\b', rf'\s+{_ID}')
_MARKDOWNLINT = _line(
    'markdownlint-disable', r'markdownlint-disable(?:-next-line|-line|-file)?\b', rf'\s+{_ID}'
)
_GITLEAKS = _PY_LINES[2]
_ESLINT = _line('eslint-disable', r'eslint-disable(?:-next-line|-line)?\b', rf'\s+{_ID}')
_TS_EXPECT = _line('ts-expect-error', r'@ts-expect-error\b', None)
_TS_IGNORE = re.compile(r'(?://|/\*)\s*@ts-ignore\b')
_TS_NOCHECK = re.compile(r'(?://|/\*)\s*@ts-nocheck\b')
_SVELTE_IGNORE = re.compile(rf'{_OPEN}svelte-ignore\b(?P<tail>[^\n]*)')
_RULE_NAME = re.compile(r'\s+[@\w][\w/@.-]*')
_RUST_EXPECT = re.compile(r'^\s*#!?\[expect\(')

_WEB_ROOTS = ('frontend/src/', 'docs-site/')
_WEB_SUFFIXES = ('.ts', '.tsx', '.js', '.mjs', '.cjs', '.svelte')
_STYLE_SUFFIXES = ('.css', '.scss', '.svelte', '.html')
_TEXT_SUFFIXES = (
    '.sh',
    '.bash',
    '.yml',
    '.yaml',
    '.toml',
    '.cfg',
    '.ini',
    '.conf',
    '.tpl',
    '.txt',
    '.rs',
    '.sql',
    '.md',
    '.mdx',
    *_WEB_SUFFIXES,
    *_STYLE_SUFFIXES,
)  # fmt: skip -- hand-aligned table


def _is_dockerfile(rel: str) -> bool:
    name = rel.rsplit('/', 1)[-1]
    return name.startswith('Dockerfile') or name.endswith('.Dockerfile')


def _line_kinds(rel: str) -> list[_Line]:
    kinds: list[_Line] = []
    if rel.endswith(('.sh', '.bash')):
        kinds.append(_SHELL)
    if _is_dockerfile(rel):
        kinds += [_HADOLINT, _EXEMPT, _TRIVY]
    elif rel.endswith(('.yml', '.yaml', '.tpl')):
        kinds.append(_TRIVY)
    if rel.endswith(_STYLE_SUFFIXES):
        kinds.append(_STYLELINT)
    if rel.endswith(('.md', '.mdx')):
        kinds.append(_MARKDOWNLINT)
    elif rel.endswith(_TEXT_SUFFIXES) or _is_dockerfile(rel):
        kinds.append(_GITLEAKS)
    if rel.endswith(_WEB_SUFFIXES) and rel.startswith(_WEB_ROOTS):
        kinds += [_ESLINT, _TS_EXPECT]
    return kinds


def _line_site(spec: _Line, tail: str, prev: str) -> Site:
    ruled = spec.rule is None or spec.rule.match(tail) is not None
    return Site(spec.kind, reasoned=ruled and _reasoned(tail, prev))


# --- Python comments -------------------------------------------------------------------------


def _python_comment_sites(
    comment: str, prev: str, dead_ids: frozenset[str] = frozenset()
) -> list[Site]:
    sites: list[Site] = []
    if _MYPY_PRAGMA.match(comment):
        sites.append(Site('mypy-pragma'))
    noqa = _NOQA.search(comment)
    if noqa:
        codes = _NOQA_CODES.match(noqa.group('tail'))
        bad = codes is None or not _has_reason(codes.group('rest'))
        sites.append(Site('noqa', hard=bad))
    ignore = _TYPE_IGNORE.search(comment)
    if ignore:
        sites.append(
            Site('type-ignore', hard=not _TYPE_IGNORE_CODE.match(ignore.group('tail').lstrip()))
        )
    nosec = _NOSEC.search(comment)
    if nosec:
        tail = nosec.group('tail')
        ided = _NOSEC_ID.match(tail)
        rest = tail[ided.end() :] if ided else tail
        sites.append(Site('nosec', hard=not ided, reasoned=_reasoned(rest, prev)))
        if ided and ided.group('id') in dead_ids:
            # bandit never runs a skipped test, so the comment suppresses nothing.
            sites.append(Site('nosec-dead', hard=True))
    for spec in _PY_LINES:
        match = spec.pattern.search(comment)
        if match:
            sites.append(_line_site(spec, match.group('tail'), prev))
    return sites


def python_sites(source: str, rel: str, dead_ids: frozenset[str] = frozenset()) -> list[Site]:
    """Every suppression in Python ``source``; strings are never matched.

    ``dead_ids`` are the bandit ids in ``skips``: a ``# nosec`` naming one is reported dead.
    """
    lines = source.splitlines()
    sites: list[Site] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.COMMENT:
                row = tok.start[0]
                prev = lines[row - 2] if row >= 2 and tok.line.strip().startswith('#') else ''
                sites += _python_comment_sites(tok.string, prev, dead_ids)
    except (tokenize.TokenError, SyntaxError) as exc:
        msg = f'cannot tokenise {rel}: {exc}'
        raise bl.ScanError(msg) from exc
    return sites


def type_ignore_codes(source: str, rel: str) -> dict[str, int]:
    """Count of ``# type: ignore[code]`` comments per error code in Python ``source``."""
    counts: dict[str, int] = {}
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type != tokenize.COMMENT:
                continue
            match = _TYPE_IGNORE.search(tok.string)
            code = _TYPE_IGNORE_CODE.match(match.group('tail').lstrip()) if match else None
            if code is None:
                continue
            for name in code.group(0).strip('[] ').split(','):
                counts[name.strip()] = counts.get(name.strip(), 0) + 1
    except (tokenize.TokenError, SyntaxError) as exc:
        msg = f'cannot tokenise {rel}: {exc}'
        raise bl.ScanError(msg) from exc
    return counts


# --- every other language ----------------------------------------------------------------------

# `ot-test-support` is a dev-dependency-only crate: all of it is test code.
_TEST_PARTS = ('tests', 'benches', 'ot-test-support')


def _rust_is_test_path(rel: str) -> bool:
    name = rel.rsplit('/', 1)[-1]
    return any(f'/{p}/' in f'/{rel}' for p in _TEST_PARTS) or name in ('tests.rs', 'test.rs')


def _rust_sites(source: str, rel: str) -> list[Site]:
    """``#[expect(`` outside test code: from the first ``#[cfg(test)]`` on counts as test code."""
    if _rust_is_test_path(rel):
        return []
    sites: list[Site] = []
    for line in source.splitlines():
        if line.strip().startswith('#[cfg(test)]'):
            break
        if _RUST_EXPECT.match(line):
            sites.append(Site('rust-expect'))
    return sites


def line_sites(source: str, rel: str) -> list[Site]:
    """Every suppression in a non-Python file, matched on comment syntax."""
    if rel.endswith('.rs'):
        return _rust_sites(source, rel)
    sites: list[Site] = []
    web = rel.endswith(_WEB_SUFFIXES) and rel.startswith(_WEB_ROOTS)
    kinds = _line_kinds(rel)
    lines = source.splitlines()
    for i, line in enumerate(lines):
        prev = lines[i - 1] if i else ''
        for spec in kinds:
            match = spec.pattern.search(line)
            if match is None:
                continue
            tail = match.group('tail')
            site = _line_site(spec, tail, prev)
            if spec is _ESLINT:
                site = Site(spec.kind, hard=_RULE_NAME.match(tail) is None, reasoned=site.reasoned)
            sites.append(site)
        if web:
            sites += [Site('ts-ignore', hard=True) for _ in _TS_IGNORE.finditer(line)]
            sites += [Site('ts-nocheck', hard=True) for _ in _TS_NOCHECK.finditer(line)]
            ignore = _SVELTE_IGNORE.search(line) if rel.endswith('.svelte') else None
            if ignore:
                sites.append(
                    Site('svelte-ignore', hard=_RULE_NAME.match(ignore.group('tail')) is None)
                )
    return sites


# --- tree walk ---------------------------------------------------------------------------------


def list_files(root: Path) -> list[str]:
    """Tracked repo-relative paths (``git ls-files``); a failing git is a ``ScanError``."""
    try:
        proc = subprocess.run(
            ['git', '-C', str(root), 'ls-files', '-z'],
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        msg = f'git ls-files failed in {root}: {exc}'
        raise bl.ScanError(msg) from exc
    return [p for p in proc.stdout.decode('utf-8').split('\0') if p]


_TREES = (
    ('backend/app/', 'backend/app'),
    ('backend/tests/', 'backend/tests'),
    ('backend/', 'backend/other'),
    ('scripts/', 'scripts'),
    ('frontend/', 'frontend'),
    ('docs-site/', 'docs-site'),
    ('engine/crates/', 'engine/crates'),
    ('engine/xtask/', 'engine/crates'),
    ('engine/', 'engine/other'),
    ('docs/', 'docs'),
    ('tools/', 'tools'),
)


def tree_of(rel: str) -> str:
    """The tree a path belongs to, for the per-tree counts."""
    return next((tree for prefix, tree in _TREES if rel.startswith(prefix)), 'repo')


def _in_scope(rel: str) -> str | None:
    if rel.endswith('.py'):
        return 'py'
    if rel.endswith(_WEB_SUFFIXES) and not rel.startswith(_WEB_ROOTS):
        return None  # fixtures elsewhere (a .ts transport stream) are not source
    if rel.endswith(_TEXT_SUFFIXES) or _is_dockerfile(rel):
        return 'line'
    return None


@dataclass(frozen=True)
class Scan:
    """What one pass finds: ``hard`` and ``reasons`` per ``kind::path``, ``counts`` per ``kind::tree``."""

    hard: dict[str, int]
    reasons: dict[str, int]
    counts: dict[str, int]


def _sites(rel: str, source: str, dead_ids: frozenset[str] = frozenset()) -> list[Site]:
    """Every suppression site of ``rel``'s ``source``; none for a file kind the guard skips."""
    scope = _in_scope(rel)
    if scope is None:
        return []
    return python_sites(source, rel, dead_ids) if scope == 'py' else line_sites(source, rel)


def bandit_skips(root: Path) -> frozenset[str]:
    """The bandit test ids in ``[tool.bandit] skips`` of the root ``pyproject.toml``."""
    path = root / 'pyproject.toml'
    if not path.is_file():
        return frozenset()
    try:
        config = tomllib.loads(path.read_text(encoding='utf-8'))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        msg = f'cannot read bandit skips from {root}/pyproject.toml: {exc}'
        raise bl.ScanError(msg) from exc
    return frozenset(config.get('tool', {}).get('bandit', {}).get('skips', []))


def _read(root: Path, rel: str) -> str:
    try:
        return (root / rel).read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError) as exc:
        msg = f'cannot read {rel}: {exc}'
        raise bl.ScanError(msg) from exc


def scan_all(root: Path, files: list[str] | None = None) -> Scan:
    """Scan every in-scope tracked file once."""
    if files is None:
        files = list_files(root)
    dead_ids = bandit_skips(root)
    hard: dict[str, int] = {}
    reasons: dict[str, int] = {}
    counts: dict[str, int] = {}

    def bump(table: dict[str, int], key: str) -> None:
        table[key] = table.get(key, 0) + 1

    for rel in sorted(files):
        if _in_scope(rel) is None:
            continue
        for site in _sites(rel, _read(root, rel), dead_ids):
            bump(counts, f'{site.kind}::{tree_of(rel)}')
            if site.hard:
                bump(hard, f'{site.kind}::{rel}')
            elif not site.reasoned:
                bump(reasons, f'{site.kind}::{rel}')
    return Scan(hard, reasons, counts)


def scan(root: Path, files: list[str] | None = None) -> dict[str, int]:
    """Map ``kind::path`` -> rule-less count for every in-scope tracked file."""
    return scan_all(root, files).hard


def scan_type_ignores(root: Path, files: list[str] | None = None) -> dict[str, int]:
    """Map ``path::code`` -> number of reasoned ``type: ignore[code]`` comments."""
    findings: dict[str, int] = {}
    for rel in sorted(files if files is not None else list_files(root)):
        if not rel.endswith('.py'):
            continue
        try:
            source = (root / rel).read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError) as exc:
            msg = f'cannot read {rel}: {exc}'
            raise bl.ScanError(msg) from exc
        for code, n in type_ignore_codes(source, rel).items():
            findings[f'{rel}::{code}'] = n
    return findings


def _at_head(root: Path, rel: str) -> str:
    """``rel`` as committed at ``HEAD``; empty for a new file or a tree with no ``HEAD``."""
    proc = subprocess.run(
        ['git', '-C', str(root), 'show', f'HEAD:{rel}'], capture_output=True, check=False
    )
    return proc.stdout.decode('utf-8', 'replace') if proc.returncode == 0 else ''


def _kind_counts(sites: list[Site]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for site in sites:
        counts[site.kind] = counts.get(site.kind, 0) + 1
    return counts


def counts_grew(root: Path, files: list[str]) -> bool:
    """True when a file holds more suppressions of some kind than at ``HEAD`` (the tree count rose)."""
    dead_ids = bandit_skips(root)
    for rel in files:
        if _in_scope(rel) is None:
            continue
        before = _kind_counts(_sites(rel, _at_head(root, rel), dead_ids))
        now = _kind_counts(_sites(rel, _read(root, rel), dead_ids))
        if any(n > before.get(kind, 0) for kind, n in now.items()):
            return True
    return False


def _only_paths(
    table: dict[str, bl.Entry], paths: set[str], *, path_first: bool
) -> dict[str, bl.Entry]:
    """The rows of ``paths``; keys are ``kind::path`` or, with ``path_first``, ``path::code``."""
    if path_first:
        return {k: v for k, v in table.items() if k.rsplit('::', 1)[0] in paths}
    return {k: v for k, v in table.items() if k.split('::', 1)[1] in paths}


def count_errors(
    counts: dict[str, int], baseline: dict[str, bl.Entry], allowed: dict[str, bl.Entry]
) -> list[str]:
    """Compare the per-tree counts; an allowlist entry raises a key's cap by its value."""
    adjusted: dict[str, int] = {}
    errors: list[str] = []
    for key, value in counts.items():
        extra = allowed[key].value if key in allowed else 0
        if value < extra:
            errors.append(f'{key}: {value} is below the allowlist {extra}; edit the allowlist')
        if value > extra:
            adjusted[key] = value - extra
    errors += [
        f'{key}: stale allowlist entry, no suppression left (delete the line by hand)'
        for key in sorted(allowed)
        if key not in counts
    ]
    return errors + bl.compare(
        adjusted, baseline, unit='suppressions (new ones need a phase-review allowlist entry)'
    )


def main(argv: list[str] | None = None) -> int:
    """Check lint-suppression comments against the baseline; return non-zero on new ones."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument(
        '--root', type=Path, default=None, help='repository root (default: found from this file)'
    )
    parser.add_argument('--baseline', type=Path, default=None, help='rule-less baseline file')
    parser.add_argument('--reasons-baseline', type=Path, default=None)
    parser.add_argument('--counts-baseline', type=Path, default=None)
    parser.add_argument('--allowlist', type=Path, default=None)
    parser.add_argument('--tighten', action='store_true', help='lower values / drop stale entries')
    parser.add_argument('--type-ignore-baseline', type=Path, default=None)
    parser.add_argument('--type-ignore-allowlist', type=Path, default=None)
    parser.add_argument(
        '--only',
        choices=('type-ignore', 'reasons', 'counts'),
        help='with --write-baseline: write just this baseline',
    )
    parser.add_argument('files', nargs='*', help='check only these repo-relative files')
    bl.add_baseline_args(parser)
    args = bl.parse_guard_args(parser, argv)
    if args.files and (args.tighten or args.write_baseline):
        print('error: --tighten and --write-baseline take the whole tree', file=sys.stderr)
        return 2
    try:
        root = args.root or bl.find_root(_HERE, ('backend/app',))
        guards = root / 'scripts' / 'guards'
        paths = {
            'hard': args.baseline or guards / 'baselines' / 'suppressions.txt',
            'reasons': args.reasons_baseline or guards / 'baselines' / 'suppression_reasons.txt',
            'counts': args.counts_baseline or guards / 'limits' / 'suppression_counts.txt',
            'type-ignore': args.type_ignore_baseline or guards / 'baselines' / 'type_ignore.txt',
        }
        ti_allow = bl.load_allowlist(
            args.type_ignore_allowlist or guards / 'allowlists' / 'type_ignore.txt'
        )
        allowed = bl.load_allowlist(
            args.allowlist or guards / 'allowlists' / 'suppressions.txt', _ALLOW_CLASSES
        )
        subset = sorted(set(args.files)) if args.files else None
        found = scan_all(root, subset)
        current = {
            'hard': found.hard,
            'reasons': found.reasons,
            'counts': found.counts,
            'type-ignore': scan_type_ignores(root, subset),
        }
        skip_counts = subset is not None
        if subset is not None and counts_grew(root, subset):
            current['counts'] = scan_all(root).counts
            skip_counts = False
        if args.write_baseline:
            for name, path in paths.items():
                if args.only in (None, name):
                    code: int = bl.run_write_baseline(args, path, current[name])
                    if code:
                        return code
            return 0
        baselines = {name: bl.load_baseline(args, path) for name, path in paths.items()}
        if subset is not None:
            only = set(subset)
            for name in ('hard', 'reasons'):
                baselines[name] = _only_paths(baselines[name], only, path_first=False)
            baselines['type-ignore'] = _only_paths(baselines['type-ignore'], only, path_first=True)
            ti_allow = _only_paths(ti_allow, only, path_first=True)
    except (bl.ScanError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    if args.tighten:
        for name, path in paths.items():
            changed = bl.tighten(path, current[name], baselines[name]) if path.exists() else 0
            print(f'tightened {changed} baseline lines in {path}')
        baselines = {name: bl.load_baseline(args, path) for name, path in paths.items()}
    errors = [
        f'[rule] {e}'
        for e in bl.compare(current['hard'], baselines['hard'], unit='suppressions with no rule')
    ]
    errors += [
        f'[reason] {e}'
        for e in bl.compare(
            current['reasons'], baselines['reasons'], unit='suppressions with no written reason'
        )
    ]
    if not skip_counts:
        errors += [
            f'[count] {e}' for e in count_errors(current['counts'], baselines['counts'], allowed)
        ]
    errors += [
        f'[type-ignore] {e}'
        for e in bl.compare(
            current['type-ignore'],
            baselines['type-ignore'],
            unit='type: ignore',
            allowlist=ti_allow,
        )
    ]
    if errors:
        print(
            'every suppression needs a rule and a written reason, and the counts only fall '
            '(fix the code instead; a stub gap goes in allowlists/type_ignore.txt):',
            file=sys.stderr,
        )
        for line in errors:
            print(f'  {line}', file=sys.stderr)
        return 1
    print(
        f'suppressions: {sum(current["hard"].values())} without a rule, '
        f'{sum(current["reasons"].values())} without a reason in {len(current["reasons"])} entries, '
        f'{sum(current["counts"].values())} in all; '
        f'type: ignore {sum(current["type-ignore"].values())}; all within the baselines'
    )
    return 0


if __name__ == '__main__':
    sys.exit(main())
