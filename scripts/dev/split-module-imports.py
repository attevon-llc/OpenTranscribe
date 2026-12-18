#!/usr/bin/env python3
"""Re-point every importer of a module whose names were split over several modules.

A big module (``app.core.constants``) is cut into modules by concern and deleted, with no
re-export. This tool rewrites the files that used it. Run from the repository root with the
backend venv (it needs LibCST):

    PY=backend/venv/bin/python
    TOOL="$PY scripts/dev/split-module-imports.py --old app.core.constants"
    $TOOL --from-package backend/app/core/constants backend scripts          # rewrite in place
    $TOOL --from-package backend/app/core/constants --check backend scripts  # leftovers only

``--old MODULE``
    The dotted name of the module that was split.
``--from-package DIR``
    The package the old module became: each ``DIR/<part>.py`` is the new module
    ``MODULE.<part>`` and owns the names it defines at top level. The package is then the one
    record of which name lives where.
``--map FILE``
    Instead of ``--from-package``, for parts that live elsewhere: a TSV of ``name<TAB>new.module``.
``--check``
    Write nothing. Exit 1 with one ``path:line`` per line the tool would still rewrite.
``PATH ...``
    Tracked ``*.py`` files under these paths are read (default: the whole repository).

Forms rewritten, each in the statement where it was written (this repo imports inside
functions on purpose, so an import never moves to the top of the file):

- ``from old import A, B as C``: one ``from new.module import ...`` per module the names went to;
- ``from parent import old`` and ``import old as o``, then ``old.A`` at call time: the module
  object is kept, as ``import new.module as part_old`` and ``part_old.A``, so a test
  that patches the attribute on the module still reaches the code that reads it. The module
  as the first argument of ``setattr(old, "A", ...)``, ``getattr`` or ``patch.object`` follows;
- ``import old`` then ``old.A``: ``import new.module`` and ``new.module.A``;
- ``"old.A"`` inside a string or a comment (``patch("old.A")``, a docstring cross-reference).

A ``REVIEW path:line`` line is a use the tool will not guess about (``getattr(old, name)`` with
a computed name, a star import, a name no new module defines, an alias that is already taken):
fix it by hand. Exit codes: 0 done or clean, 1 leftovers or REVIEW lines, 2 a bad map.

Built on LibCST 1.9.0, which keeps comments and layout: "Parsing and Rendering"
(https://libcst.readthedocs.io/en/latest/tutorial.html), "Scope Analysis" and the
``ParentNodeProvider`` (https://libcst.readthedocs.io/en/latest/metadata.html). Not the
``RenameCommand`` codemod of https://libcst.readthedocs.io/en/latest/codemods_tutorial.html:
it renames one module to one module and re-adds the import at the top of the file (measured
for ``scripts/dev/move_map/python_refs.py``, which this tool is modelled on).
"""

from __future__ import annotations

import argparse
import ast
import difflib
import re
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

import libcst as cst
from libcst import CSTNodeT
from libcst import metadata as meta
from libcst.helpers import get_full_name_for_node

REPO_ROOT = Path(__file__).resolve().parents[2]


class MapError(ValueError):
    """The name map cannot be used (a name with two homes, an unreadable part)."""


@dataclass(frozen=True)
class Split:
    """The old module and the new module of each of its names."""

    old: str
    names: dict[str, str]

    @property
    def parent(self) -> str:
        """The package the old module is in."""
        return self.old.rpartition('.')[0]

    @property
    def leaf(self) -> str:
        """The last part of the old module's name."""
        return self.old.rpartition('.')[2]

    def alias(self, module: str) -> str:
        """The local name of a new module where the old module object was used."""
        return f'{module.rpartition(".")[2]}_{self.leaf}'

    def pattern(self) -> re.Pattern[str]:
        """Matches ``old.NAME`` written out in text, with NAME as group 1."""
        return re.compile(rf'(?<![\w.]){re.escape(self.old)}\.([A-Za-z_]\w*)')


def split_from_package(old: str, folder: Path) -> Split:
    """The split read from the package the old module became: who defines which name."""
    names: dict[str, str] = {}
    for path in sorted(folder.glob('*.py')):
        if path.name == '__init__.py':
            continue
        module = f'{old}.{path.stem}'
        for node in ast.parse(path.read_text(encoding='utf-8')).body:
            for name in _defined(node):
                if names.setdefault(name, module) != module:
                    msg = f'{name} is defined in {names[name]} and in {module}'
                    raise MapError(msg)
    if not names:
        msg = f'no module under {folder} defines a name'
        raise MapError(msg)
    return Split(old, names)


def split_from_map(old: str, path: Path) -> Split:
    """The split read from a TSV of ``name<TAB>new.module`` lines (``#`` starts a comment)."""
    names: dict[str, str] = {}
    for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), start=1):
        if not line.strip() or line.startswith('#'):
            continue
        name, _, module = line.partition('\t')
        if not module or '\t' in module or names.setdefault(name, module) != module:
            msg = f'{path}:{number}: want one "name<TAB>module" line per name'
            raise MapError(msg)
    return Split(old, names)


def _defined(node: ast.stmt) -> list[str]:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return [node.name]
    targets: list[ast.expr] = []
    if isinstance(node, ast.Assign):
        targets = list(node.targets)
    elif isinstance(node, ast.AnnAssign):
        targets = [node.target]
    return [n.id for target in targets for n in ast.walk(target) if isinstance(n, ast.Name)]


def package_of(path: Path) -> list[str]:
    """The dotted package a file's relative imports start from (folders with ``__init__.py``)."""
    parts: list[str] = []
    folder = path.resolve().parent
    while (folder / '__init__.py').is_file():
        parts.insert(0, folder.name)
        folder = folder.parent
    return parts


def _plain_string(node: cst.BaseExpression) -> str | None:
    if not isinstance(node, cst.SimpleString):
        return None
    text = node.value
    return text[1:-1] if text[0] in '\'"' and text[1:2] != text[0] else None


@dataclass
class _Plan:
    """What one file needs: nodes to swap, import statements to replace, uses to review."""

    swaps: dict[cst.CSTNode, cst.BaseExpression] = field(default_factory=dict)
    statements: dict[cst.CSTNode, list[cst.BaseSmallStatement]] = field(default_factory=dict)
    reviews: list[tuple[int, str]] = field(default_factory=list)


class _Planner:
    """Reads one parsed file and fills a ``_Plan``; changes nothing."""

    def __init__(self, wrapper: meta.MetadataWrapper, split: Split, package: Sequence[str]) -> None:
        self.split = split
        self.package = list(package)
        self.scopes = wrapper.resolve(meta.ScopeProvider)
        self.parents = wrapper.resolve(meta.ParentNodeProvider)
        self.positions = wrapper.resolve(meta.PositionProvider)
        self.plan = _Plan()
        self.taken = {node.value for node in _walk(wrapper.module) if isinstance(node, cst.Name)}
        for node in _walk(wrapper.module):
            if isinstance(node, cst.ImportFrom):
                self._from_import(node)
            elif isinstance(node, cst.Import):
                self._import(node)

    def _review(self, node: cst.CSTNode, message: str) -> None:
        self.plan.reviews.append((self.positions[node].start.line, message))

    def _absolute(self, node: cst.ImportFrom) -> str | None:
        written = (get_full_name_for_node(node.module) or '') if node.module else ''
        if not node.relative:
            return written
        up = len(node.relative) - 1
        if up > len(self.package):
            return None
        base = self.package[: len(self.package) - up]
        return '.'.join([*base, *([written] if written else [])])

    def _from_import(self, node: cst.ImportFrom) -> None:
        module = self._absolute(node)
        if isinstance(node.names, cst.ImportStar):
            if module == self.split.old:
                self._review(node, f'star import of {self.split.old}')
            return
        if module == self.split.old:
            self._names_import(node, node.names)
        elif module == self.split.parent:
            mine = [a for a in node.names if a.evaluated_name == self.split.leaf]
            if mine:
                rest = [a for a in node.names if a.evaluated_name != self.split.leaf]
                kept: list[cst.BaseSmallStatement] = (
                    [node.with_changes(names=_last_bare(rest))] if rest else []
                )
                self._module_object(node, mine[0], kept)

    def _names_import(self, node: cst.ImportFrom, aliases: Sequence[cst.ImportAlias]) -> None:
        groups: dict[str, list[cst.ImportAlias]] = {}
        for alias in aliases:
            name = alias.evaluated_name
            home = self.split.names.get(name)
            if home is None:
                home = self.split.old
                if f'{self.split.old}.{name}' not in self.split.names.values():
                    self._review(node, f'{name} is in no new module of {self.split.old}')
            groups.setdefault(home, []).append(alias)
        if set(groups) == {self.split.old}:
            return
        self.plan.statements[node] = [
            cst.ImportFrom(module=_name_or_attribute(home), names=_last_bare(found))
            for home, found in groups.items()
        ]

    def _import(self, node: cst.Import) -> None:
        mine = [a for a in node.names if a.evaluated_name == self.split.old]
        if not mine:
            return
        rest = [a for a in node.names if a.evaluated_name != self.split.old]
        kept: list[cst.BaseSmallStatement] = (
            [node.with_changes(names=_last_bare(rest))] if rest else []
        )
        if mine[0].asname is not None:
            self._module_object(node, mine[0], kept)
            return
        used: dict[str, None] = {}
        for chain in self._references(node, self.split.old):
            use = self.parents.get(chain)
            home = (
                self.split.names.get(use.attr.value)
                if isinstance(use, cst.Attribute) and use.value is chain
                else None
            )
            if home is None:
                self._review(chain, f'{self.split.old} used as an object')
                continue
            self.plan.swaps[chain] = _name_or_attribute(home)
            used[home] = None
        if used:
            self.plan.statements[node] = kept + [
                cst.Import(names=[cst.ImportAlias(name=_name_or_attribute(home))]) for home in used
            ]

    def _references(self, node: cst.CSTNode, local: str) -> list[cst.CSTNode]:
        """The nodes that read the name this import statement binds.

        A plain name is read as a ``Name``; the dotted name of ``import a.b.c`` as the whole
        ``a.b.c`` attribute chain.
        """
        scope = self.scopes.get(node)
        found: dict[cst.CSTNode, None] = {}
        for assignment in scope[local] if scope is not None else ():
            if isinstance(assignment, meta.ImportAssignment) and assignment.node is node:
                for access in assignment.references:
                    found[access.node] = None
        return list(found)

    def _module_object(
        self, node: cst.CSTNode, alias: cst.ImportAlias, kept: list[cst.BaseSmallStatement]
    ) -> None:
        """``from parent import old`` or ``import old as o``: one module alias per part used."""
        local = alias.evaluated_alias or self.split.leaf
        used: dict[str, None] = {}
        for name_node in self._references(node, local):
            home = self._home_of_use(name_node)
            if home is None:
                self._review(name_node, f'{local} (the module {self.split.old}) used as an object')
                continue
            if self.split.alias(home) in self.taken:
                self._review(name_node, f'the name {self.split.alias(home)} is already used here')
                continue
            self.plan.swaps[name_node] = cst.Name(self.split.alias(home))
            used[home] = None
        if not used:
            if not self._references(node, local):
                self._review(
                    node, f'{local} (the module {self.split.old}) is imported and not used'
                )
            return
        self.plan.statements[node] = kept + [
            cst.Import(
                names=[
                    cst.ImportAlias(
                        name=_name_or_attribute(home),
                        asname=cst.AsName(
                            name=cst.Name(self.split.alias(home)),
                            whitespace_before_as=cst.SimpleWhitespace(' '),
                            whitespace_after_as=cst.SimpleWhitespace(' '),
                        ),
                    )
                ]
            )
            for home in used
        ]

    def _home_of_use(self, name_node: cst.CSTNode) -> str | None:
        """The new module of the name read through the module object, or None when unknown."""
        parent = self.parents.get(name_node)
        if isinstance(parent, cst.Attribute) and parent.value is name_node:
            return self.split.names.get(parent.attr.value)
        call = self.parents.get(parent) if isinstance(parent, cst.Arg) else None
        if isinstance(call, cst.Call) and len(call.args) > 1 and call.args[0] is parent:
            return self.split.names.get(_plain_string(call.args[1].value) or '')
        return None


def _walk(node: cst.CSTNode) -> Iterable[cst.CSTNode]:
    yield node
    for child in node.children:
        yield from _walk(child)


def _name_or_attribute(name: str) -> cst.Name | cst.Attribute:
    first, *rest = name.split('.')
    node: cst.Name | cst.Attribute = cst.Name(first)
    for part in rest:
        node = cst.Attribute(value=node, attr=cst.Name(part))
    return node


def _last_bare(aliases: Sequence[cst.ImportAlias]) -> list[cst.ImportAlias]:
    """The aliases as one import list: a comma between them and none after the last."""
    spaced = cst.Comma(whitespace_after=cst.SimpleWhitespace(' '))
    return [
        alias.with_changes(comma=cst.MaybeSentinel.DEFAULT if last else spaced)
        for alias, last in zip(aliases, [False] * (len(aliases) - 1) + [True], strict=True)
    ]


class _Apply(cst.CSTTransformer):
    """Puts a ``_Plan`` into the tree and rewrites ``old.NAME`` in strings and comments."""

    def __init__(self, plan: _Plan, split: Split) -> None:
        super().__init__()
        self.plan = plan
        self.split = split
        self.pattern = split.pattern()

    def _text(self, text: str) -> str:
        def new(match: re.Match[str]) -> str:
            home = self.split.names.get(match[1])
            return f'{home}.{match[1]}' if home else match[0]

        return self.pattern.sub(new, text)

    def on_leave(
        self, original_node: CSTNodeT, updated_node: CSTNodeT
    ) -> CSTNodeT | cst.RemovalSentinel | cst.FlattenSentinel[CSTNodeT]:
        """The node that takes the place of ``original_node`` (LibCST calls this for every node)."""
        # The replacements are always nodes of a kind valid at that position.
        return cast(
            'CSTNodeT | cst.FlattenSentinel[CSTNodeT]', self._leave(original_node, updated_node)
        )

    def _leave(
        self, original_node: cst.CSTNode, updated_node: cst.CSTNode
    ) -> cst.CSTNode | cst.FlattenSentinel[cst.CSTNode]:
        if original_node in self.plan.swaps:
            return self.plan.swaps[original_node]
        if isinstance(updated_node, cst.SimpleString | cst.FormattedStringText | cst.Comment):
            return updated_node.with_changes(value=self._text(updated_node.value))
        if isinstance(original_node, cst.SimpleStatementLine) and isinstance(
            updated_node, cst.SimpleStatementLine
        ):
            return self._statement_line(original_node, updated_node)
        return updated_node

    def _statement_line(
        self, original: cst.SimpleStatementLine, updated: cst.SimpleStatementLine
    ) -> cst.CSTNode | cst.FlattenSentinel[cst.CSTNode]:
        """One line per import that replaces an import of the old module, where it stood."""
        if not any(small in self.plan.statements for small in original.body):
            return updated
        body: list[cst.BaseSmallStatement] = []
        for was, now in zip(original.body, updated.body, strict=True):
            body.extend(self.plan.statements.get(was, [now]))
        return cst.FlattenSentinel(
            [
                updated.with_changes(
                    body=[small.with_changes(semicolon=cst.MaybeSentinel.DEFAULT)],
                    leading_lines=updated.leading_lines if index == 0 else (),
                )
                for index, small in enumerate(body)
            ]
        )


def rewrite_source(
    source: str, split: Split, package: Sequence[str] = ()
) -> tuple[str, list[tuple[int, str]]]:
    """``source`` with every use of the old module re-pointed, and the uses left to review.

    ``package`` is the dotted package of the file, as a list, for its relative imports.
    """
    if split.leaf not in source:
        return source, []
    wrapper = meta.MetadataWrapper(cst.parse_module(source))
    plan = _Planner(wrapper, split, package).plan
    return wrapper.visit(_Apply(plan, split)).code, sorted(plan.reviews)


def tracked_python(root: Path, paths: Sequence[str]) -> list[Path]:
    """The tracked ``*.py`` files under ``paths`` (all of them when ``paths`` is empty)."""
    done = subprocess.run(
        ['git', 'ls-files', '-z', '--', *(paths or ['.'])],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return [root / name for name in done.stdout.split('\0') if name.endswith('.py')]


def run(split: Split, files: Iterable[Path], root: Path, *, check: bool) -> int:
    """Rewrite (or, with ``check``, list) the files; return the process exit code."""
    findings = 0
    for path in files:
        if not path.is_file():
            continue
        text = path.read_text(encoding='utf-8')
        new, reviews = rewrite_source(text, split, package_of(path))
        shown = path.relative_to(root).as_posix()
        for line, message in reviews:
            findings += 1
            sys.stdout.write(f'REVIEW {shown}:{line}: {message}\n')
        if new == text:
            continue
        if not check:
            path.write_text(new, encoding='utf-8')
            sys.stdout.write(f'rewrote {shown}\n')
            continue
        old_lines = text.splitlines()
        matcher = difflib.SequenceMatcher(a=old_lines, b=new.splitlines(), autojunk=False)
        for tag, start, end, _, _ in matcher.get_opcodes():
            for number in range(start, end) if tag != 'equal' else ():
                findings += 1
                sys.stdout.write(f'{shown}:{number + 1}: {old_lines[number].strip()}\n')
    return 1 if findings else 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line; return the exit code."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument('--old', required=True, help='dotted name of the module that was split')
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--from-package', type=Path, help='the package the old module became')
    source.add_argument('--map', type=Path, help='TSV of name<TAB>new.module')
    parser.add_argument('--check', action='store_true', help='write nothing; exit 1 on a leftover')
    parser.add_argument('--root', type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    parser.add_argument('paths', nargs='*', help='tracked *.py under these paths (default: all)')
    args = parser.parse_args(argv)
    try:
        if args.from_package is not None:
            split = split_from_package(args.old, args.root / args.from_package)
        else:
            split = split_from_map(args.old, args.root / args.map)
    except (MapError, OSError, SyntaxError) as exc:
        sys.stderr.write(f'ERROR: {exc}\n')
        return 2
    return run(split, tracked_python(args.root, args.paths), args.root, check=args.check)


if __name__ == '__main__':
    sys.exit(main())
