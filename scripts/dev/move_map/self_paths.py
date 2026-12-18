"""Lines that find other files from the file's own location (layout standard L5, item 3).

When a file moves, such a line points somewhere else. These Python forms say exactly which
folder they mean, so the tool rewrites them at the moment it moves the file (and only then,
which is what keeps a second run from shifting them twice):

- ``Path(__file__).resolve().parents[N]``
- ``Path(__file__).resolve().parent.parent`` (a chain of two or more; the same as ``parents[N]``)
- either of them on a name that holds the file or its folder, ``HERE.parent.parent`` after
  ``HERE = Path(__file__).resolve().parent``, and mixed, ``parents[0].parent``

The folder named is kept when the file is still below it after the move. ``.parent`` alone and
``parents[0]`` are the file's own folder: whether the neighbours it reaches moved with it is not
knowable from the line, so those, every other ``__file__`` form, and the TypeScript forms are
listed by ``--self-paths`` for the work item to read. Shell: ``move_map/shell_refs.py``.
"""

from __future__ import annotations

import re

import libcst as cst

from move_map.tree import Names, replace_all, walk

#: Per file suffix: the pattern of a line that finds files from the file's own location.
_SHELL = re.compile(r'BASH_SOURCE|dirname\s+"?\$0|\$\{?SCRIPT_DIR|^\s*(?:source|\.)\s+\S')
_SCRIPT = re.compile(r'import\.meta\.(?:url|dirname|glob)|__dirname|__filename')
LINE_FORMS = {
    '.py': re.compile(r'__file__'),
    '.sh': _SHELL,
    '.bash': _SHELL,
    '.ts': _SCRIPT,
    '.js': _SCRIPT,
    '.mjs': _SCRIPT,
    '.svelte': _SCRIPT,
}


def new_index(old: str, new: str, index: int) -> int | None:
    """``parents[index]`` of ``old`` as an index into the parents of ``new``.

    None when the file's own folder is meant (index 0) or the file is no longer below the
    folder: the line is then left as written and listed.
    """
    folders = old.split('/')[:-1]
    if index == 0 or index > len(folders):
        return None
    ancestor = folders[: len(folders) - index]
    target = new.split('/')[:-1]
    if target[: len(ancestor)] != ancestor:
        return None
    return len(target) - len(ancestor)


#: Calls that return the path they were given: the folder count does not change through them.
_SAME_PATH_METHODS = frozenset({'resolve', 'absolute', 'expanduser'})
_SAME_PATH_CALLS = frozenset({'Path', 'PurePath', 'PurePosixPath', 'abspath', 'realpath', 'str'})
#: A chain of names longer than this is a loop (``A = B.parent`` and ``B = A.parent``).
_MAX_NAMES = 20


def depth(node: cst.CSTNode, names: Names | None = None, through: int | None = None) -> int | None:
    """How far above the file an expression is: 0 the file, 1 its folder, 2 the folder above.

    None for an expression that is not built on ``__file__``. A name counts as what it was
    assigned (``HERE = Path(__file__).parent``) when ``names`` is given; with ``through``, only
    a name that is at most that far above the file.
    """
    return _depth(node, names, through, _MAX_NAMES)


def _depth(node: cst.CSTNode, names: Names | None, through: int | None, left: int) -> int | None:
    below: int | None
    if isinstance(node, cst.Attribute) and node.attr.value == 'parent':
        below = _depth(node.value, names, through, left)
        return None if below is None else below + 1
    index = _parents_index(node)
    if isinstance(node, cst.Subscript) and index is not None:
        below = _depth(cst.ensure_type(node.value, cst.Attribute).value, names, through, left)
        return None if below is None else below + index + 1
    if isinstance(node, cst.Name) and node.value != '__file__':
        value = names.value(node) if names is not None and left else None
        below = None if value is None else _depth(value, names, through, left - 1)
        return below if below is not None and (through is None or below <= through) else None
    if isinstance(node, cst.Call) and len(node.args) <= 1:
        func = node.func
        called = func.attr.value if isinstance(func, cst.Attribute) else ''
        called = func.value if isinstance(func, cst.Name) else called
        if isinstance(func, cst.Attribute) and called in _SAME_PATH_METHODS:
            return _depth(func.value, names, through, left)
        if node.args and called == 'dirname':
            below = _depth(node.args[0].value, names, through, left)
            return None if below is None else below + 1
        if node.args and called in _SAME_PATH_CALLS:
            return _depth(node.args[0].value, names, through, left)
    # Only the bare name is the file. A path joined onto it (``Path(__file__).parent / "x"``) is
    # another place, and ``other.__file__`` is another module's file: counting from either
    # shifted a line that the move does not change.
    return 0 if isinstance(node, cst.Name) and node.value == '__file__' else None


def folder_above(path: str, levels: int) -> str | None:
    """The folder ``levels`` above the file ``path`` (1 is its own); None above the root."""
    folders = path.split('/')[:-1]
    if levels < 1 or levels - 1 > len(folders):
        return None
    return '/'.join(folders[: len(folders) - (levels - 1)])


def _parent_chain(node: cst.CSTNode) -> tuple[int, cst.BaseExpression] | None:
    """``x.parent.parent`` -> (2, x); None for anything that does not end in ``.parent``."""
    length = 0
    below = node
    while isinstance(below, cst.Attribute) and below.attr.value == 'parent':
        length += 1
        below = below.value
    return (length, below) if length and isinstance(below, cst.BaseExpression) else None


def _parents_index(node: cst.CSTNode) -> int | None:
    """``x.parents[3]`` -> 3; None for any other node."""
    if not isinstance(node, cst.Subscript) or len(node.slice) != 1:
        return None
    value, element = node.value, node.slice[0].slice
    if not (isinstance(value, cst.Attribute) and value.attr.value == 'parents'):
        return None
    if not (isinstance(element, cst.Index) and isinstance(element.value, cst.Integer)):
        return None
    return int(element.value.value)


def _form_depth(node: cst.CSTNode, names: Names) -> int | None:
    """How far above the file a ``.parent`` chain or ``.parents[N]`` is; None for any other node.

    A name in it counts only when it holds the file or the file's own folder: a name that
    holds a folder further up is shifted where it is assigned, and means the same folder after.
    """
    if _parents_index(node) is None and _parent_chain(node) is None:
        return None
    return depth(node, names, through=1)


def _joined_parts(module: cst.Module) -> dict[cst.CSTNode, list[str]]:
    """Each expression with names joined onto it (``x / "a" / "b.py"``), and those names."""
    found: dict[cst.CSTNode, list[str]] = {}
    for node in walk(module):
        parts: list[str] = []
        left = node
        while (
            isinstance(left, cst.BinaryOperation)
            and isinstance(left.operator, cst.Divide)
            and isinstance(left.right, cst.SimpleString)
            and isinstance(left.right.evaluated_value, str)
        ):
            parts.insert(0, left.right.evaluated_value)
            left = left.left
        if parts and left not in found:
            found[left] = [part for name in parts for part in str(name).split('/') if part]
    return found


def _with_target(old: str, new: str, levels: int, parts: list[str], paths: dict[str, str]) -> int:
    """How far above its new place the file reaches a joined path that moved with it.

    ``Path(__file__).parents[1] / "bench_common.py"`` names a file; when that file moved too,
    the line must reach it where it is now, and its depth follows the target, not the folder.
    -1 when the joined names do not name a moved file (the folder is then kept).
    """
    base = folder_above(old, levels)
    if base is None:
        return -1
    for count in range(len(parts), 0, -1):
        named = '/'.join(parts[:count])
        target = f'{base}/{named}' if base else named
        moved = paths.get(target)
        if moved is None:
            continue
        if moved != named and not moved.endswith('/' + named):
            return -1
        above = moved[: -len(named) - 1].split('/') if moved != named else []
        below = new.split('/')[:-1]
        if below[: len(above)] != above:
            return -1
        return len(below) - len(above) + 1
    return -1


def _shifted(
    node: cst.CSTNode, old: str, new: str, levels: int, reach: int = -1
) -> cst.CSTNode | None:
    """The form pointing at the same folder from the file's new place, or None to leave it.

    ``reach``: the depth the form must have after the move because what it names moved with
    the file (``_with_target``); -1 keeps the folder it names.
    """
    moved = new_index(old, new, levels - 1)
    change = 0 if moved is None else moved - (levels - 1)
    if reach >= 0:
        change = reach - levels
    if not change:
        return None
    index = _parents_index(node)
    if isinstance(node, cst.Subscript) and index is not None:
        if index + change < 0:
            return None
        element = cst.ensure_type(node.slice[0].slice, cst.Index)
        number = element.with_changes(value=cst.Integer(str(index + change)))
        return node.with_changes(slice=[node.slice[0].with_changes(slice=number)])
    chain = _parent_chain(node)
    if chain is None or chain[0] + change < 0:
        return None
    base = chain[1]
    for _ in range(chain[0] + change):
        base = cst.Attribute(value=base, attr=cst.Name('parent'))
    return base


def shift(source: str, old: str, new: str, paths: dict[str, str] | None = None) -> str:
    """Python source of a file moving from ``old`` to ``new``, the exact forms rewritten.

    ``paths``: every move of the run (old -> new), so a line that names a file moving with
    this one keeps reaching that file.
    """
    if '__file__' not in source or not old.endswith('.py'):
        return source
    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError:
        return source
    names = Names(module)
    moved: dict[cst.CSTNode, cst.CSTNode] = {}
    joined = _joined_parts(module) if paths else {}

    def stop(node: cst.CSTNode) -> bool:
        levels = _form_depth(node, names)
        parts = joined.get(node)
        reach = -1
        if levels is not None and parts and paths:
            reach = _with_target(old, new, levels, parts, paths)
        after = None if levels is None else _shifted(node, old, new, levels, reach)
        if after is not None:
            moved[node] = after
        return levels is not None

    for _node in walk(module, stop_below=stop):
        pass
    return replace_all(module, moved).code if moved else source


_BOUND = re.compile(r'^[ \t]*(\w+)[ \t]*(?::[^=\n]+)?=[^=\n]*__file__', re.M)


def _python_form(text: str) -> re.Pattern[str]:
    """Lines on ``__file__``, and lines that go up from a name assigned on such a line."""
    names = '|'.join(sorted(set(_BOUND.findall(text))))
    up = rf'|\b(?:{names})\b.*\.parents?\b|\bdirname\(.*\b(?:{names})\b' if names else ''
    return re.compile(rf'__file__{up}')


def listing(path: str, text: str) -> list[str]:
    """``path:line: text`` for each line of a file that finds files from its own location."""
    form = next((form for suffix, form in LINE_FORMS.items() if path.endswith(suffix)), None)
    if form is None:
        return []
    if path.endswith('.py'):
        form = _python_form(text)
    return [
        f'{path}:{number}: {line.strip()}'
        for number, line in enumerate(text.splitlines(), start=1)
        if form.search(line)
    ]
