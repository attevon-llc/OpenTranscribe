#!/usr/bin/env python3
"""Ratchet guard: a ``pub`` item of an engine library that nothing outside its library uses.

``unreachable_pub`` cannot see across crates: an item reachable from a library root counts as
used even when no other crate calls it. This guard asks rust-analyzer for a SCIP index of the
``engine/`` workspace and reads it: a ``pub`` item (fn, struct, enum, trait, type, const, static,
union, also an inherent method) of a library target is **used** when a reference to it sits in a
file outside that library's own ``src/`` (another crate, or the same package's ``tests/``,
``examples/``, ``benches/``, ``src/bin/``, ``src/main.rs`` and the modules only ``src/main.rs``
declares: narrowing the item would break those). Every other ``pub`` item is a finding: narrow it to ``pub(crate)`` (then ``dead_code``
names the dead ones) or delete it.

One kind of item stays ``pub`` with no outside reference: a type or trait that the signature of a
used ``pub`` item names (a field, a variant, a parameter, a return type, a bound). Callers hold it
by inference and never write its name, and rustc's ``private_interfaces`` / ``private_bounds``
lints reject narrowing it. Those live in ``allowlists/rust_unused_pub.txt``, class
``public-signature``, each with the item whose signature names it. Class ``lint-required`` is a
``pub`` item a lint demands beside a used one (``is_empty`` beside a ``pub len``,
``clippy::len_without_is_empty``).

Tool: ``rust-analyzer scip`` from the pinned engine toolchain (``engine/rust-toolchain.toml``);
the guard accepts only ``rust-analyzer`` ``PIN`` and exits 2 when it is missing or another
version. Classification uses the path of the referencing file, never the SCIP package name
(rust-analyzer gives every target of a package one symbol; rust-lang/rust-analyzer#23799).
The index is read with modules generated, at run time, from the vendored
``vendor/scip/scip.proto`` by ``grpc_tools.protoc``; ``protobuf`` and ``grpcio-tools`` are the
versions pinned in ``backend/requirements*.txt``. rust-analyzer runs build scripts and proc
macros to index, so this is a push-stage guard; its build output goes to ``$CARGO_TARGET_DIR``
(default ``.claude/tmp/cargo-target/unused-pub``), nothing lands in the tree. It indexes with
every cargo feature on, so a consumer behind a feature counts.

Key: ``<crate>::<module path>[::<impl type>]::<item>`` with value 1, in
``baselines/rust_unused_pub.txt`` (what is left needs a ``cfg`` gate first) and
``allowlists/rust_unused_pub.txt``.

Usage::

    check_unused_pub.py [--root DIR] [--baseline FILE] [--empty]
    check_unused_pub.py --tighten
    check_unused_pub.py --write-baseline --reason TEXT [--force]
"""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve()
PIN = '1.97.1'
TIMEOUT_SECONDS = 1800
_DEFINITION = 1  # scip SymbolRole.Definition
_PROTO_DIR = _HERE.parent / 'vendor' / 'scip'
#: Allowlist reason classes (see ``_baseline.load_allowlist``).
ALLOW_CLASSES = ('public-signature', 'lint-required')

#: Text before the item's name on its line, for a bare ``pub`` item.
_PUB_PREFIX = re.compile(
    r'^\s*pub\s+(?:(?:async|const|unsafe|extern\s+"[^"]*")\s+)*'
    r'(?:fn|struct|enum|trait|type|const|static|union)\s+$'
)
_DESCRIPTOR = re.compile(
    r'(?:`(?P<q>(?:[^`]|``)*)`|(?P<n>[A-Za-z0-9_$+\-]+))(?P<suffix>/|#|\.|:|!|\(.*?\)\.|\(.*?\))'
)


def load_scip() -> Any:
    """Import ``scip_pb2`` generated from the vendored proto, or raise ``ScanError``."""
    try:
        from grpc_tools import protoc  # heavy optional dependency, imported on use
    except ImportError as exc:
        msg = 'grpcio-tools is not installed; run the guard from backend/venv or its hook'
        raise bl.ScanError(msg) from exc
    out = tempfile.mkdtemp(prefix='scip-pb2-')
    code = protoc.main(
        ['protoc', f'-I{_PROTO_DIR}', f'--python_out={out}', str(_PROTO_DIR / 'scip.proto')]
    )
    if code != 0:
        msg = f'protoc failed (exit {code}) on {_PROTO_DIR}/scip.proto'
        raise bl.ScanError(msg)
    sys.path.insert(0, out)
    try:
        return importlib.import_module('scip_pb2')
    finally:
        sys.path.remove(out)


def split_symbol(symbol: str) -> tuple[str, list[tuple[str, str]]]:
    """Return ``(package name, [(descriptor name, suffix), ...])`` of a SCIP symbol string."""
    parts = symbol.split(' ', 4)
    if len(parts) != 5 or parts[0] != 'rust-analyzer':
        msg = f'unexpected symbol format: {symbol!r}'
        raise bl.ScanError(msg)
    tokens = []
    pos = 0
    text = parts[4]
    while pos < len(text):
        if text[pos] == '[':
            quoted = text.startswith('[`', pos)
            end = text.find('`]' if quoted else ']', pos) + (1 if quoted else 0)
            if end < 0:
                msg = f'unbalanced [ in {symbol!r}'
                raise bl.ScanError(msg)
            tokens.append((text[pos + 1 : end].strip('`').split('<')[0].strip(), '[]'))
            pos = end + 1
            continue
        match = _DESCRIPTOR.match(text, pos)
        if match is None:
            msg = f'unparseable descriptor {text[pos:]!r} in {symbol!r}'
            raise bl.ScanError(msg)
        name = match.group('q') if match.group('q') is not None else match.group('n')
        tokens.append((name.replace('``', '`'), match.group('suffix')))
        pos = match.end()
    return parts[2], tokens


def item_key(symbol: str) -> tuple[str, str] | None:
    """``(crate, key)`` for a module-level item or an inherent method; ``None`` for the rest.

    Namespaces (``mod/``) and a final type, term or method name make the key; ``impl#[Type]``
    contributes ``Type``. Anything else (a field, a variant, a parameter, a trait item, an item
    in a test module) is not a candidate.
    """
    crate, tokens = split_symbol(symbol)
    names: list[str] = []
    for index, (name, suffix) in enumerate(tokens):
        last = index == len(tokens) - 1
        if suffix == '/':
            if name == 'tests' or name.endswith('_tests'):
                return None
            names.append(name)
        elif name == 'impl' and suffix == '#':
            if last:
                return None
        elif suffix == '[]' or (last and (suffix in ('#', '.') or suffix.endswith(').'))):
            names.append(name)
        else:
            return None
    if not names:
        return None
    return crate, '::'.join([crate, *names])


_MOD_DECL = re.compile(r'^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+(\w+)\s*;', re.MULTILINE)


def binary_modules(engine: Path) -> frozenset[str]:
    """Paths of the modules that belong to a package's binary, not to its library.

    ``src/main.rs`` is its own crate: a ``mod x;`` it declares (``src/x.rs``, ``src/x/``) is
    binary code unless ``src/lib.rs`` declares the same module. A use from there is a use from
    another crate.
    """
    found: set[str] = set()
    for main in sorted(engine.glob('crates/*/src/main.rs')):
        src = main.parent
        lib = src / 'lib.rs'
        shared = set(_MOD_DECL.findall(lib.read_text(encoding='utf-8'))) if lib.is_file() else set()
        prefix = src.relative_to(engine).as_posix()
        for name in _MOD_DECL.findall(main.read_text(encoding='utf-8')):
            if name not in shared:
                found.update((f'{prefix}/{name}.rs', f'{prefix}/{name}/'))
    return frozenset(found)


def _lib_src(path: str, binary: frozenset[str] = frozenset()) -> str | None:
    """``crates/<dir>/src/`` when ``path`` is library code (not ``src/bin``, ``main.rs`` or a binary module)."""
    match = re.match(r'^(crates/[^/]+/src/)(.*)$', path)
    if match is None:
        return None
    rest = match.group(2)
    if rest.startswith('bin/') or rest == 'main.rs':
        return None
    if path in binary or any(path.startswith(p) for p in binary if p.endswith('/')):
        return None
    return match.group(1)


def _range_start(occurrence: Any) -> tuple[int, int] | None:
    if occurrence.HasField('single_line_range'):
        r = occurrence.single_line_range
        return r.line, r.start_character
    if occurrence.HasField('multi_line_range'):
        m = occurrence.multi_line_range
        return m.start_line, m.start_character
    if len(occurrence.range) >= 3:
        return occurrence.range[0], occurrence.range[1]
    return None


def _is_pub_definition(lines: list[bytes], line: int, col: int) -> bool:
    if line >= len(lines):
        return False
    return _PUB_PREFIX.match(lines[line][:col].decode('utf-8', 'replace')) is not None


def parse(index: Any, engine: Path) -> dict[str, int]:
    """Count the unused ``pub`` items of ``index`` (a scip ``Index``) over the sources in ``engine``."""
    definitions: dict[str, tuple[str, str]] = {}  # symbol -> (key, library src prefix)
    referenced_outside: set[str] = set()
    references: list[tuple[str, str]] = []  # (symbol, referencing path)
    binary = binary_modules(engine)
    for document in index.documents:
        path = document.relative_path
        lib = _lib_src(path, binary)
        source = None
        for occ in document.occurrences:
            if not occ.symbol or occ.symbol.startswith('local '):
                continue
            if not occ.symbol_roles & _DEFINITION:
                references.append((occ.symbol, path))
                continue
            if lib is None or occ.symbol in definitions:
                continue
            start = _range_start(occ)
            if start is None:
                continue
            parsed = item_key(occ.symbol)
            if parsed is None:
                continue
            if source is None:
                try:
                    source = (engine / path).read_bytes().split(b'\n')
                except OSError as exc:
                    msg = f'cannot read {engine / path} named by the index: {exc}'
                    raise bl.ScanError(msg) from exc
            if _is_pub_definition(source, *start):
                definitions[occ.symbol] = (parsed[1], lib)
    for symbol, path in references:
        found = definitions.get(symbol)
        if found is not None and (not path.startswith(found[1]) or _lib_src(path, binary) is None):
            referenced_outside.add(symbol)
    counts: dict[str, int] = {}
    for symbol, (key, _lib) in definitions.items():
        if symbol not in referenced_outside:
            counts[key] = counts.get(key, 0) + 1
    return counts


def check_tool(engine: Path) -> None:
    """Exit-2 conditions: ``rust-analyzer`` missing or not the pinned version.

    Runs in ``engine/`` so the rustup shim resolves the toolchain ``engine/rust-toolchain.toml``
    pins, as the scan does, rather than the host default.
    """
    try:
        proc = subprocess.run(
            ['rust-analyzer', '--version'],
            cwd=engine,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = f'rust-analyzer is not usable ({exc}); rustup component add rust-analyzer --toolchain {PIN}'
        raise bl.ScanError(msg) from exc
    words = proc.stdout.split()
    if proc.returncode != 0 or len(words) < 2 or words[1] != PIN:
        msg = f'rust-analyzer {PIN} is required, got {proc.stdout.strip() or proc.stderr.strip()!r}'
        raise bl.ScanError(msg)


def scan(root: Path) -> dict[str, int]:
    """Index ``engine/`` with rust-analyzer and count its unused ``pub`` items."""
    engine = root / 'engine'
    if not (engine / 'Cargo.toml').is_file():
        msg = f'{engine}/Cargo.toml is missing; pass --root explicitly'
        raise bl.ScanError(msg)
    check_tool(engine)
    scip = load_scip()
    target = os.environ.get('CARGO_TARGET_DIR') or str(
        root / '.claude' / 'tmp' / 'cargo-target' / 'unused-pub'
    )
    with tempfile.TemporaryDirectory(prefix='unused-pub-') as work:
        config = Path(work) / 'config.json'
        # Every feature on: a consumer behind a feature (``kernels-*``, ``test-support``) is a use.
        config.write_text(
            json.dumps({'cargo': {'targetDir': target, 'features': 'all'}}), encoding='utf-8'
        )
        output = Path(work) / 'index.scip'
        command = [
            'rust-analyzer',
            'scip',
            '.',
            '--config-path',
            str(config),
            '--output',
            str(output),
        ]
        try:
            proc = subprocess.run(
                command,
                cwd=engine,
                capture_output=True,
                text=True,
                check=False,
                timeout=TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as exc:
            msg = f'rust-analyzer scip exceeded {TIMEOUT_SECONDS} s'
            raise bl.ScanError(msg) from exc
        if proc.returncode != 0 or not output.is_file():
            msg = (
                f'rust-analyzer scip failed (exit {proc.returncode}): {proc.stderr.strip()[-600:]}'
            )
            raise bl.ScanError(msg)
        index = scip.Index()
        try:
            index.ParseFromString(output.read_bytes())
        except Exception as exc:  # protobuf raises its own DecodeError
            msg = f'the SCIP index is unreadable: {exc}'
            raise bl.ScanError(msg) from exc
    if not index.documents:
        msg = 'the SCIP index has no documents; refusing to pass on an empty index'
        raise bl.ScanError(msg)
    return parse(index, engine)


def main(argv: list[str] | None = None) -> int:
    """Run the guard and return its exit code (0 clean, 1 findings, 2 unusable input)."""
    return bl.run_scan_guard(
        argv,
        doc=__doc__ or '',
        here=_HERE,
        marker='engine/Cargo.toml',
        baseline_name='rust_unused_pub.txt',
        scan=scan,
        unit='unused pub item(s)',
        heading='pub items no other crate uses (narrow to pub(crate) or delete; do not baseline):',
        ok_message=lambda f: f'rust unused pub: {sum(f.values())} items, all recorded',
        allowlist_name='rust_unused_pub.txt',
        allowlist_classes=ALLOW_CLASSES,
    )


if __name__ == '__main__':
    sys.exit(main())
