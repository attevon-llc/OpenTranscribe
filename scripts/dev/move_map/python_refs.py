"""Rewrite the references in Python source that only the syntax tree shows.

``refs.rewrite_text`` handles a dotted module written out whole outside an import
(``patch("app.services.foo.X")``, ``app.services.foo.X`` in code). This pass owns every import
statement of a file it reads, and the text pass then skips them, so nothing is rewritten twice:

- ``from app.services.foo import X`` and ``import app.services.foo as f``;
- the parent form, ``from app.services import foo``, where the moved module is an imported NAME;
- a relative import, ``from ..services import foo`` or ``from .foo import X``, whose dots depend
  on where the importing file and the imported module both are;
- an import of a two-part module (``from app.state import x``), which the text pass leaves
  alone because ``app.state`` is also an attribute of an object;
- a path joined from parts, ``ROOT / "scripts" / "foo.sh"`` or ``os.path.join(root, "scripts",
  "foo.sh")``, which never contains the path as one string.

Built on LibCST 1.9.0, which keeps comments and layout: "Parsing and Rendering" and "Nodes"
(https://libcst.readthedocs.io/en/latest/tutorial.html,
https://libcst.readthedocs.io/en/latest/nodes.html), ``libcst.helpers.get_full_name_for_node``
(https://libcst.readthedocs.io/en/latest/helpers.html).

Why not ``libcst.codemod.commands.rename.RenameCommand`` (https://libcst.readthedocs.io/en/latest/
codemods.html), which the plan named: measured on 1.9.0, it does one rename per pass, drops an
``as`` alias (``import a.b.foo as f`` becomes ``import a.b.c.foo``), and re-adds a split import
at the top of the module through ``AddImportsVisitor``. This repo imports inside functions on
purpose (import cycles, heavy optional packages), so an import must stay in the statement
where it was written. The code below changes only the module of an import and splits a
statement in place.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Sequence

import libcst as cst
from libcst.helpers import get_full_name_for_node

from move_map.refs import Moves, dotted_names
from move_map.self_paths import depth, folder_above
from move_map.spans import KEEP
from move_map.tree import Names, replace_all, swap, walk

#: A quoted string with no space: one part of a joined path, or several parts with slashes.
_QUOTED = re.compile(r'[\'"]([^\'"\s]+)[\'"]')
_FROM = re.compile(r'^[ \t]*from[ \t]+([.\w]+)[ \t]+import[ \t]+(\([^)]*\)|[^\n]*)', re.M)
_IMPORT = re.compile(r'^[ \t]*import[ \t]+([^\n]+)', re.M)
_DOTTED = re.compile(r'[\w.]+')
_WORD = re.compile(r'\w+')
JOIN_CALLS = frozenset({'join', 'joinpath', 'Path', 'PurePath', 'PurePosixPath'})
MIN_PARTS = 2
#: More path rewrites than any real file holds; a guard against a rewrite that never settles.
MAX_PATH_REWRITES = 50


def _package_of(path: str) -> list[str]:
    """The dotted package a file's relative imports start from."""
    names = dotted_names(path)
    parts = names[0].split('.') if names else []
    return parts if path.endswith('/__init__.py') else parts[:-1]


def _plain_string(node: cst.BaseExpression) -> str | None:
    """The text of a string literal with no prefix (``f``, ``b``, ``r``) and no triple quote."""
    if not isinstance(node, cst.SimpleString):
        return None
    text = node.value
    return text[1:-1] if text[0] in '\'"' and text[1] != text[0] else None


class _Imports:
    """Import statements of one file, rewritten from where the file was to where it will be."""

    def __init__(self, holder: str, moves: Moves) -> None:
        self.moves = moves
        self.old_package = _package_of(holder)
        self.new_package = _package_of(moves.moving.get(holder, holder))

    def _absolute(self, node: cst.ImportFrom) -> str | None:
        """The module an import names, with its dots resolved from the file's OLD place."""
        written = (get_full_name_for_node(node.module) or '') if node.module else ''
        if not node.relative:
            return written
        up = len(node.relative) - 1
        if up > len(self.old_package):
            return None
        base = self.old_package[: len(self.old_package) - up]
        return '.'.join([*base, *([written] if written else [])])

    def _written(self, module: str, relative: bool) -> tuple[Sequence[cst.Dot], str]:
        """How a module is written from the file's NEW place: the dots and the rest."""
        target, home = module.split('.'), self.new_package
        shared = 0
        while shared < min(len(target), len(home)) and target[shared] == home[shared]:
            shared += 1
        if not relative or shared == 0:
            return (), module
        dots = [cst.Dot() for _ in range(len(home) - shared + 1)]
        return dots, '.'.join(target[shared:])

    def from_import(self, node: cst.ImportFrom) -> list[cst.ImportFrom]:
        """``from x import a, b`` as one import per module its names now come from (usually one)."""
        old_module = self._absolute(node)
        if old_module is None:
            return [node]
        new_module = self.moves.moved_dotted(old_module)
        groups: dict[str, list[cst.ImportAlias]] = {new_module: []}
        for alias in () if isinstance(node.names, cst.ImportStar) else node.names:
            name = get_full_name_for_node(alias.name) or ''
            if f'{old_module}.{name}' in self.moves.new_dotted:
                # Already the new name of a moved module: it stays under the module as written.
                groups.setdefault(old_module, []).append(alias)
                continue
            moved = self.moves.dotted.get(f'{old_module}.{name}')
            if moved is None:
                groups[new_module].append(alias)
                continue
            parent, _, leaf = moved.rpartition('.')
            if leaf != name:
                kept = alias.asname or cst.AsName(name=cst.Name(name))
                alias = alias.with_changes(name=cst.Name(leaf), asname=kept)
            groups.setdefault(parent, []).append(alias)
        if not groups[new_module] and not isinstance(node.names, cst.ImportStar):
            del groups[new_module]
        statements = []
        for module, aliases in groups.items():
            dots, rest = self._written(module, bool(node.relative))
            new = node.with_changes(
                relative=dots, module=cst.parse_expression(rest) if rest else None
            )
            if aliases and len(groups) > 1:
                # A split puts a name last that had a comma after it; one group keeps its own.
                last = aliases[-1].with_changes(comma=cst.MaybeSentinel.DEFAULT)
                new = new.with_changes(names=[*aliases[:-1], last])
            statements.append(new)
        same = len(statements) == 1 and statements[0].deep_equals(node)
        return [node] if same else statements

    def plain_import(self, node: cst.Import) -> cst.Import:
        """``import a.b`` and ``import a.b as c`` with the module after the moves."""
        names = []
        for alias in node.names:
            name = get_full_name_for_node(alias.name) or ''
            new = self.moves.moved_dotted(name)
            names.append(
                alias if new == name else alias.with_changes(name=cst.parse_expression(new))
            )
        same = all(new is old for new, old in zip(names, node.names, strict=True))
        return node if same else node.with_changes(names=names)

    def line(self, line: cst.SimpleStatementLine) -> list[cst.SimpleStatementLine]:
        """One source line as the lines that replace it: itself, rewritten, or split in place."""
        parts: list[cst.BaseSmallStatement] = []
        if _kept(line):
            return [line]
        for statement in line.body:
            if isinstance(statement, cst.ImportFrom):
                parts += self.from_import(statement)
            elif isinstance(statement, cst.Import):
                parts.append(self.plain_import(statement))
            else:
                parts.append(statement)
        if len(parts) == len(line.body) and all(
            new is old for new, old in zip(parts, line.body, strict=True)
        ):
            return [line]
        if len(parts) == len(line.body):
            return [line.with_changes(body=parts)]
        if len(line.body) > 1:  # "import a; from b import c, d": stay on the one line
            return [
                line.with_changes(
                    body=[part.with_changes(semicolon=cst.MaybeSentinel.DEFAULT) for part in parts]
                )
            ]
        return [
            line.with_changes(body=[parts[0]]),
            *(cst.SimpleStatementLine(body=[part]) for part in parts[1:]),
        ]

    def block(self, original: cst.CSTNode, updated: cst.CSTNode) -> cst.CSTNode:
        """A block with its import lines rewritten; any other node as it is.

        An import line is rewritten from the node as parsed. Every other statement is taken
        from ``updated``, which holds the blocks below this one already rewritten.
        """
        if not isinstance(original, cst.Module | cst.IndentedBlock):
            return updated
        after = cst.ensure_type(updated, type(original)).body
        body: list[cst.BaseStatement] = []
        changed = False
        for statement, kept in zip(original.body, after, strict=True):
            lines = (
                self.line(statement)
                if isinstance(statement, cst.SimpleStatementLine)
                else [statement]
            )
            if len(lines) == 1 and lines[0] is statement:
                body.append(kept)
            else:
                body += lines
                changed = True
        return updated.with_changes(body=body) if changed else updated


def _kept(node: cst.CSTNode) -> bool:
    """A statement whose line ends in a ``move-map: keep`` comment: nothing in it is rewritten."""
    if not isinstance(node, cst.SimpleStatementLine):
        return False
    comment = node.trailing_whitespace.comment
    return comment is not None and KEEP.search(comment.value) is not None


class _Folders:
    """The folder of the repository an expression names, when the file itself says which.

    ``Path(__file__).resolve().parents[2]``, a name assigned such an expression, and either of
    them joined to plain strings with ``/``. Anything else (a parameter, an imported name) is
    unknown, and a path joined to it is matched the way a bare path is.
    """

    def __init__(self, module: cst.Module, holder: str, moves: Moves) -> None:
        self.names = Names(module)
        self.old_holder = holder
        self.new_holder = moves.moving.get(holder, holder)

    def of(self, node: cst.CSTNode, left: int = 20) -> tuple[str, str] | None:
        """(the folder a joined path is read from, the folder its rewrite is written from).

        They differ only for the own folder of a file this run moves: the path was written
        for the old folder and the rewritten one is read from the new. A folder further up
        was already shifted by ``self_paths`` and is the same folder from both places.
        """
        if isinstance(node, cst.BinaryOperation) and isinstance(node.operator, cst.Divide):
            base, part = self.of(node.left, left), _plain_string(node.right)
            if base is None or part is None:
                return None
            old, new = (posixpath.normpath(posixpath.join(folder, part)) for folder in base)
            return None if old.startswith('..') or new.startswith('..') else (old, new)
        levels = depth(node, self.names)
        if levels is not None:
            new_folder = folder_above(self.new_holder, levels)
            old_folder = folder_above(self.old_holder, levels) if levels == 1 else new_folder
            return None if new_folder is None or old_folder is None else (old_folder, new_folder)
        if isinstance(node, cst.Name) and left:
            value = self.names.value(node)
            return None if value is None else self.of(value, left - 1)
        return None


class _JoinedPaths:
    """Paths written as a run of string parts: ``a / "scripts" / "foo.sh"``, ``join(a, "scripts", "foo.sh")``."""

    def __init__(self, moves: Moves, folders: _Folders) -> None:
        self.moves = moves
        self.folders = folders

    def _new_parts(self, parts: list[str]) -> list[str] | None:
        """A run of parts that names a moved file, as the parts of its new path."""
        old = posixpath.normpath('/'.join(parts))
        new = (
            self.moves.paths.get(old) or self.moves.backend.get(old) or self.moves.frontend.get(old)
        )
        if new is None:
            return None
        return new.split('/') if all('/' not in part for part in parts) else [new]

    def _under(self, base: tuple[str, str], parts: list[str]) -> list[str] | None:
        """A run of parts read from a known folder, as the parts of the moved file's new path.

        None when the file did not move, or moved out of the folder the rewrite is written
        from: a path that needs ``..`` is left for a person.
        """
        read_from, written_from = base
        new = self.moves.paths.get(posixpath.normpath(posixpath.join(read_from, *parts)))
        if new is None or (written_from and not new.startswith(written_from + '/')):
            return None
        below = new[len(written_from) + 1 :] if written_from else new
        after = below.split('/') if all('/' not in part for part in parts) else [below]
        return None if after == parts else after

    def _rewrite_run(self, values: list[cst.BaseExpression]) -> list[cst.BaseExpression] | None:
        """``values`` with the first run of string literals that names a moved file replaced.

        A run starts where the strings start (``"backend"`` before ``"scripts"`` makes it
        another file), and is read from the folder the expression before it names when the
        file says which folder that is; then one string is enough.
        """
        texts = [_plain_string(value) for value in values]
        for start in range(len(values)):
            if start and texts[start - 1] is not None:
                continue
            base = self.folders.of(values[0]) if start == 1 else None
            least = 1 if base else MIN_PARTS
            for end in range(len(values), start + least - 1, -1):
                run = [text for text in texts[start:end] if text is not None]
                if len(run) != end - start:
                    continue
                new = self._under(base, run) if base else self._new_parts(run)
                if new is None:
                    continue
                quote = cst.ensure_type(values[start], cst.SimpleString).value[0]
                literals = [cst.SimpleString(f'{quote}{part}{quote}') for part in new]
                return [*values[:start], *literals, *values[end:]]
        return None

    def _division(self, node: cst.BinaryOperation) -> cst.BaseExpression | None:
        operands: list[cst.BaseExpression] = []
        operators: list[cst.BaseBinaryOp] = []
        left: cst.BaseExpression = node
        while isinstance(left, cst.BinaryOperation) and isinstance(left.operator, cst.Divide):
            operands.insert(0, left.right)
            operators.insert(0, left.operator)
            left = left.left
        new = self._rewrite_run([left, *operands])
        if new is None:
            return None
        chain = new[0]
        for index, operand in enumerate(new[1:]):
            operator = operators[index] if index < len(operators) else cst.Divide()
            chain = cst.BinaryOperation(left=chain, operator=operator, right=operand)
        return (
            chain.with_changes(lpar=node.lpar, rpar=node.rpar)
            if isinstance(chain, cst.BinaryOperation)
            else chain
        )

    def _call(self, node: cst.Call) -> cst.Call | None:
        called = (get_full_name_for_node(node.func) or '').rpartition('.')[2]
        if called not in JOIN_CALLS or any(arg.keyword or arg.star for arg in node.args):
            return None
        new = self._rewrite_run([arg.value for arg in node.args])
        return (
            None if new is None else node.with_changes(args=[cst.Arg(value=value) for value in new])
        )

    def rewritten(self, node: cst.CSTNode) -> cst.CSTNode | None:
        """The node with a moved path's parts replaced, or None when it holds none."""
        if isinstance(node, cst.BinaryOperation):
            return self._division(node)
        if isinstance(node, cst.Call):
            return self._call(node)
        return None


def rewrite_python(source: str, holder: str, moves: Moves) -> str | None:
    """Python source of ``holder`` (its path before this run) with the tree forms rewritten.

    None for source that does not parse: the text pass then runs on all of it, imports too.
    """
    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError:
        return None
    # Imports: every block is rewritten from the original tree, in one pass.
    imports = _Imports(holder, moves)
    module = swap(module, imports.block)
    # Joined paths: every outermost one in a pass, until a pass finds none (one inside
    # another is found by the next). A rewritten path is not a moved path (the ledger refuses
    # a target that is another row's old path), so this ends.
    for _ in range(MAX_PATH_REWRITES):
        paths = _JoinedPaths(moves, _Folders(module, holder, moves))
        found: dict[cst.CSTNode, cst.CSTNode] = {}

        def stop(node: cst.CSTNode, paths: _JoinedPaths = paths, found: dict = found) -> bool:
            new = None if _kept(node) else paths.rewritten(node)
            if new is not None:
                found[node] = new
            return new is not None or _kept(node)

        for _node in walk(module, stop_below=stop):
            pass
        if not found:
            break
        module = replace_all(module, found)
    return module.code


def _names_moved(module: str, moves: Moves) -> bool:
    """True when a dotted module, or a package it is inside, is a moved module."""
    parts = module.split('.')
    return any('.'.join(parts[:length]) in moves.dotted for length in range(1, len(parts) + 1))


def needs_tree(source: str, holder: str, moves: Moves) -> bool:
    """A cheap filter, because parsing every file is slow: can ``rewrite_python`` change this one?

    Yes when an import statement could name a moved module (the text pass leaves the imports
    of a file this pass has read to this pass), or when the last two parts of a moved path are
    both quoted, alone or as segments of a quoted part with slashes.
    """
    for module, names in _FROM.findall(source):
        if module.startswith('.'):
            if holder in moves.moving or not moves.modules.isdisjoint(
                _WORD.findall(f'{module} {names}')
            ):
                return True
        elif (
            module in moves.parents and not moves.modules.isdisjoint(_WORD.findall(names))
        ) or _names_moved(module, moves):
            return True
    for names in _IMPORT.findall(source):
        if any(_names_moved(name, moves) for name in _DOTTED.findall(names)):
            return True
    # ``"scripts" / "perf/load/tool.py"``: a part may hold several path segments.
    quoted = {segment for text in _QUOTED.findall(source) for segment in text.split('/')}
    return any(
        folder in quoted for leaf in moves.leaves.keys() & quoted for folder in moves.leaves[leaf]
    )
