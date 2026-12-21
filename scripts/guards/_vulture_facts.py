"""Vulture's two ``guard-vulture`` scans from per-file facts cached by content (``_verdict_cache``).

Vulture scans one file at a time and only joins names at the end: what a file defines and uses
depends on that file alone, whether a name is dead depends on all of them. So the facts are cached
per file and the join runs on every commit, with vulture's own ``get_unused_code`` and report
lines. ``scripts/dev/lane-check.sh``, the push gates and CI run the plain ``vulture`` command, and
``test_guard_verdict_cache.py`` holds the two to the same findings.

This relies on attributes of the pinned vulture's ``Vulture`` class, so its source is part of the
cache stamp and anything unexpected is a miss.
"""

from __future__ import annotations

import io
import pkgutil
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _ast_scan
import _baseline
import _verdict_cache

if TYPE_CHECKING:
    from vulture.core import Vulture

NAME = 'vulture'
_COLLECTIONS = (
    'defined_attrs',
    'defined_classes',
    'defined_funcs',
    'defined_imports',
    'defined_methods',
    'defined_props',
    'defined_vars',
    'unreachable_code',
)
#: (collection, name, first line, last line, message, confidence)
Item = tuple[str, str, int, int, str, int]
#: repo-relative path, absolute path, source bytes, decorators vulture ignores
Job = tuple[str, str, bytes, list[str]]


def scan_file(job: Job) -> dict[str, list] | None:
    """What one file defines and uses; None when vulture cannot read or parse it."""
    from vulture.core import Vulture

    _, path, data, ignore_decorators = job
    scanner = Vulture(ignore_decorators=ignore_decorators)
    try:
        encoding = tokenize.detect_encoding(io.BytesIO(data).readline)[0]
        source = io.TextIOWrapper(io.BytesIO(data), encoding, newline=None).read()
    except (SyntaxError, UnicodeDecodeError):
        return None
    scanner.scan(source, filename=path)
    if int(scanner.exit_code) != 0:
        return None
    return {
        'items': [
            [
                collection,
                item.name,
                item.first_lineno,
                item.last_lineno,
                item.message,
                item.confidence,
            ]
            for collection in _COLLECTIONS
            for item in getattr(scanner, collection)
        ],
        'used': sorted(scanner.used_names),
    }


def _merge(target: Vulture, relative: str, facts: object) -> bool:
    """Add one file's facts to ``target``; False (nothing added) when they are not well formed."""
    from vulture.core import Item as VultureItem

    if not isinstance(facts, dict):
        return False
    rows, used = facts.get('items'), facts.get('used')
    if not isinstance(rows, list) or not isinstance(used, list):
        return False
    # One Path per file: vulture hashes it for every item, and a Path computes its hash once.
    filename = Path(relative)
    try:
        items = [
            (collection, VultureItem(name, typ, filename, first, last, message, confidence))
            for collection, name, first, last, message, confidence in rows
            for typ in [getattr(target, collection).typ]
            if isinstance(name, str) and isinstance(first, int) and isinstance(last, int)
        ]
        if len(items) != len(rows) or not all(isinstance(n, str) for n in used):
            return False
    except (TypeError, ValueError, AttributeError):
        return False
    for collection, item in items:
        getattr(target, collection).append(item)
    target.used_names.update(used)
    return True


def _report(scanner: Vulture, min_confidence: int) -> str:
    """The lines ``vulture`` would print, builtin whitelists of the imported modules included."""
    for name in sorted({item.name for item in scanner.defined_imports}):
        relative = Path('whitelists') / f'{name}_whitelist.py'
        try:
            data = pkgutil.get_data('vulture', str(relative))
        except OSError:
            continue
        if data is not None:
            scanner.scan(data.decode('utf-8'), filename=relative)
    lines = [item.get_report() for item in scanner.get_unused_code(min_confidence=min_confidence)]
    return ''.join(f'{line}\n' for line in lines)


def usable(root: Path) -> bool:
    """False when vulture would read settings this module does not apply."""
    pyproject = root / 'pyproject.toml'
    return not pyproject.is_file() or 'tool.vulture' not in pyproject.read_text(encoding='utf-8')


@dataclass(frozen=True)
class Scope:
    """The guard's vulture settings: the same scope and flags its ``vulture`` command gets."""

    targets: tuple[str, ...]
    exclude: tuple[str, ...]
    whitelist: str
    #: What the command also excludes from its run without the whitelist.
    whitelist_glob: str
    ignore_decorators: str
    min_confidence: int


def cached_scan(root: Path, scope: Scope) -> dict[bool, str] | None:
    """Both reports, keyed by "whitelist counted"; None means run the ``vulture`` command."""
    try:
        import vulture
        from vulture.core import Vulture, _is_test_file, _match
        from vulture.utils import get_modules
    except ImportError:
        return None
    if not usable(root):
        return None
    root = root.resolve()
    tool = sorted(Path(vulture.__file__).resolve().parent.rglob('*.py'))
    decorators = scope.ignore_decorators.split(',')
    stamp = _verdict_cache.digest(
        _verdict_cache.LOADED_CODE,
        scope.ignore_decorators,
        *[path.read_bytes() for path in tool],
    )
    old = _verdict_cache.load(root, NAME, stamp)
    entries: dict[str, object] = {}
    jobs: list[Job] = []
    digests: dict[str, str] = {}
    merged = Vulture(ignore_decorators=decorators)
    whitelisted: list[Job] = []
    present = [root / target for target in scope.targets if (root / target).is_dir()]
    if not present:
        return None
    for module in sorted(set(get_modules(present))):
        if _match(module, list(scope.exclude), case=False):
            continue
        relative = module.relative_to(root).as_posix()
        data = module.read_bytes()
        job = (relative, str(module), data, decorators)
        if _match(module, [scope.whitelist_glob], case=False):
            whitelisted.append(job)  # small, scanned every time and merged last
            continue
        # Vulture ignores some names only in test files, judged by the absolute path.
        digests[relative] = _verdict_cache.digest(str(_is_test_file(module)), data)
        entry = old.get(relative)
        if (
            isinstance(entry, list)
            and len(entry) == 2
            and entry[0] == digests[relative]
            and _merge(merged, relative, entry[1])
        ):
            entries[relative] = entry
        else:
            jobs.append(job)

    for job, facts in zip(jobs, _ast_scan.map_files(scan_file, jobs), strict=True):
        if facts is None or not _merge(merged, job[0], facts):
            msg = f'vulture failed: cannot read or parse {job[0]}'
            raise _baseline.ScanError(msg)
        entries[job[0]] = [digests[job[0]], facts]
    if jobs or len(entries) != len(old):
        _verdict_cache.save(root, NAME, stamp, entries)

    without = _report(merged, scope.min_confidence)
    for job in whitelisted:
        facts = scan_file(job)
        if facts is None or not _merge(merged, job[0], facts):
            msg = f'vulture failed: cannot read or parse {job[0]}'
            raise _baseline.ScanError(msg)
    return {False: without, True: _report(merged, scope.min_confidence)}
