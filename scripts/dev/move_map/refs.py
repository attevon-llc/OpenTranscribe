"""Rewrite the references to moved files that are visible as text, in any kind of file.

A file's text is cut into path-like tokens and each token is looked up, so the cost does not
grow with the number of moves. A token names a moved file in one of these forms, and the
rewritten token keeps the form it had:

==========================  ===================================================================
form                        example (``backend/app/services/foo.py`` moves to ``.../llm/foo.py``)
==========================  ===================================================================
path from the repo root     ``backend/app/services/foo.py``; also ``./x``, ``$ROOT/x``, ``/x``
path from ``backend/``      ``app/services/foo.py`` (what ``cd backend && pytest ...`` names)
path from ``frontend/``     ``src/lib/axios.ts`` or, from ``src/``, ``lib/axios.ts``; only in
                            files under ``frontend/``
frontend alias              ``$lib/axios``, ``$lib/axios.ts`` (``$lib`` is ``frontend/src/lib``)
dotted Python module        ``app.services.foo`` and ``app.services.foo.NAME``
path from the file's folder ``../axios``, ``./Icon.svelte``, ``sub/page.md``: resolved from the
                            folder of the file that holds it, an import's extension optional;
                            only in the kinds of file listed in ``FILE_RELATIVE``
==========================  ===================================================================

A path that follows a plain folder name (``backend/scripts/x.py`` when ``scripts/x.py`` moves)
is a different file and is never touched. A dotted name needs three parts outside an import
statement: ``app.state`` is also an attribute of a FastAPI application.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field

from move_map import spans

TOKEN = re.compile(r'[A-Za-z0-9_.$@~+/-]+')
IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
#: Import roots: a Python file under one of these is importable by its dotted path below it.
PYTHON_ROOTS = ('backend/', '')
FRONTEND = 'frontend/'
ALIASES = ('lib', 'components', 'stores', 'styles', 'assets')
#: Extensions an import may leave off, in the order a bundler tries them.
IMPORT_SUFFIXES = ('', '.ts', '.js', '.svelte.ts', '/index.ts', '/index.js')
MIN_DOTTED_PARTS = 3
#: Kinds of file in which ``./x`` and ``../x`` are read from the file's own folder. Everywhere
#: else (shell, Python, YAML, a compose overlay, whose paths Compose resolves from the FIRST
#: ``-f`` file) they are read from the working folder, so they are not re-anchored when the
#: file moves; ``./x`` is then tried as a path from the repository root.
FILE_RELATIVE = ('.md', '.mdx', '.ts', '.js', '.mjs', '.cjs', '.svelte', '.css')
#: Kinds of file in which a bare ``x.md`` or ``sub/x.md`` is a link from the file's own folder.
BARE_RELATIVE = ('.md', '.mdx')


def dotted_names(path: str) -> list[str]:
    """Dotted module names of a Python file, one per import root it sits under."""
    if not path.endswith('.py'):
        return []
    names = []
    for root in PYTHON_ROOTS:
        if not path.startswith(root):
            continue
        parts = path[len(root) : -len('.py')].split('/')
        if parts[-1] == '__init__':
            parts = parts[:-1]
        if parts and all(IDENTIFIER.fullmatch(part) for part in parts):
            names.append('.'.join(parts))
    return names


def _strip_import_suffix(path: str) -> list[str]:
    """``lib/axios.ts`` -> ``lib/axios``; ``lib/api/index.ts`` -> ``lib/api`` as well."""
    for suffix in ('.ts', '.js'):
        if path.endswith(suffix) and not path.endswith('.d.ts'):
            bare = path[: -len(suffix)]
            return [bare, bare.removesuffix('/index')] if bare.endswith('/index') else [bare]
    return []


@dataclass
class Moves:
    """The moves whose references are rewritten, with every lookup table the passes need."""

    paths: dict[str, str]
    #: Files being moved by this run: their own folder-relative references are re-anchored.
    moving: dict[str, str] = field(default_factory=dict)
    #: Every file that exists, or existed before an applied row moved it (old-tree names).
    known: frozenset[str] = frozenset()

    @classmethod
    def of(cls, paths: dict[str, str], moving: dict[str, str], tracked: list[str]) -> Moves:
        """Moves over a tree: ``tracked`` is what ``git ls-files`` lists now."""
        return cls(paths, moving, frozenset(tracked) | paths.keys())

    def __post_init__(self) -> None:
        """Build, once, each form in which a moved path can be written."""
        self.dotted: dict[str, str] = {}
        self.backend: dict[str, str] = {}
        self.frontend: dict[str, str] = {}
        self.alias: dict[str, str] = {}
        for old, new in self.paths.items():
            for before, after in zip(dotted_names(old), dotted_names(new), strict=False):
                self.dotted[before] = after
            if old.startswith('backend/') and new.startswith('backend/'):
                self.backend[old.removeprefix('backend/')] = new.removeprefix('backend/')
            for root in (FRONTEND, FRONTEND + 'src/'):
                if old.startswith(root) and new.startswith(root):
                    self.frontend[old.removeprefix(root)] = new.removeprefix(root)
            self._add_alias(old, new)
        self.dotted_heads = frozenset(name.split('.', 1)[0] for name in self.dotted)
        self.new_dotted = frozenset(self.dotted.values())
        #: What the syntax-tree pass filters on: packages that hold a moved module, the moved
        #: modules' own last names, and file name -> the folder names it was seen under.
        self.parents = frozenset(name.rpartition('.')[0] for name in self.dotted) - {''}
        self.modules = frozenset(name.rpartition('.')[2] for name in self.dotted)
        self.leaves: dict[str, set[str]] = {}
        for old in self.paths:
            folder, _, leaf = old.rpartition('/')
            self.leaves.setdefault(leaf, set()).add(folder.rpartition('/')[2])
        self.folders = frozenset(
            path[:cut] for path in self.known for cut in range(len(path)) if path[cut] == '/'
        )

    def _add_alias(self, old: str, new: str) -> None:
        before, after = _alias_form(old), _alias_form(new)
        if before is None or after is None:
            return
        self.alias[before] = after
        for short_before, short_after in zip(
            _strip_import_suffix(before), _strip_import_suffix(after), strict=False
        ):
            self.alias[short_before] = short_after

    def moved_dotted(self, name: str, least: int = 1) -> str:
        """A dotted name after the moves: a moved module, or a name inside one; else as given.

        Read from the longest prefix down, and a prefix that is the NEW name of a moved module
        ends the search. A module moved into a package of its own name (``pkg.system`` to
        ``pkg.system.system``, with ``pkg.admin`` to ``pkg.system.admin``) makes the old name
        the start of new ones: ``pkg.system.admin`` is not the old ``pkg.system`` plus an
        attribute, and a name that is already new is not rewritten a second time.
        """
        parts = name.split('.')
        for length in range(len(parts), least - 1, -1):
            head = '.'.join(parts[:length])
            if head in self.new_dotted:
                return name
            new = self.dotted.get(head)
            if new is not None:
                return '.'.join([new, *parts[length:]])
        return name

    def target(self, path: str) -> str:
        """Where a path of the old tree is after the moves."""
        return self.paths.get(path, path)


def _alias_form(path: str) -> str | None:
    for alias in ALIASES:
        prefix = f'{FRONTEND}src/{alias}/'
        if path.startswith(prefix):
            return f'${alias}/{path[len(prefix) :]}'
    return None


def _split_lead(token: str) -> tuple[str, str]:
    """Cut ``./``, ``/`` or a ``$VAR/`` anchor off the front: what is left starts at the root."""
    match = re.match(r'(?:\./|/|\$[A-Za-z_][A-Za-z0-9_]*/)+', token)
    if match is None or match.group(0).startswith(tuple(f'${alias}/' for alias in ALIASES)):
        return '', token
    return match.group(0), token[match.end() :]


def _dotted(token: str, moves: Moves) -> str | None:
    if '/' in token or token.split('.', 1)[0] not in moves.dotted_heads:
        return None
    new = moves.moved_dotted(token, MIN_DOTTED_PARTS)
    return None if new == token else new


def _relative(token: str, holder: str, moves: Moves) -> str | None:
    """A token read as a path from its holder's folder, re-anchored after the moves."""
    old_folder = posixpath.dirname(holder)
    new_folder = posixpath.dirname(moves.moving.get(holder, holder))
    resolved = posixpath.normpath(posixpath.join(old_folder, token))
    if resolved.startswith('..'):
        return None
    for suffix in IMPORT_SUFFIXES if holder.startswith(FRONTEND) else ('',):
        old = resolved + suffix
        is_folder = '/' in token and old in moves.folders
        if old not in moves.known and not is_folder:
            continue
        if old not in moves.paths and holder not in moves.moving:
            continue
        new = moves.target(old)
        if suffix:
            new = new[: -len(suffix)] if new.endswith(suffix) else new
        rewritten = posixpath.relpath(new, new_folder or '.')
        if token.startswith('./') or (token.startswith('../') and not rewritten.startswith('..')):
            rewritten = rewritten if rewritten.startswith('..') else f'./{rewritten}'
        return rewritten
    return None


def rewrite_token(token: str, holder: str, moves: Moves, from_folder: bool = True) -> str:
    """One token of the file ``holder`` (its path before this run), after the moves.

    ``from_folder``: the token may be a path from the holder's own folder, when the holder is
    a kind of file that writes such paths. False for the text of a Markdown page outside its
    link targets.
    """
    core = token.rstrip('.')
    tail = token[len(core) :]
    if not core.strip('./'):
        return token
    if core.startswith(('./', '../')):
        relative = from_folder and holder.endswith(FILE_RELATIVE)
        new = _relative(core, holder, moves) if relative else None
        if new is None and core.startswith('./') and core[2:] in moves.paths:
            new = './' + moves.paths[core[2:]]
        return token if new is None else new + tail
    lead, rest = _split_lead(core)
    # A bare link target of a page is a path from the page's folder before it is anything else.
    linked = from_folder and not lead and holder.endswith(BARE_RELATIVE)
    new = _relative(rest, holder, moves) if linked else None
    new = new or moves.paths.get(rest)
    if new is None and not lead:
        new = moves.backend.get(rest) or moves.alias.get(rest) or _dotted(rest, moves)
        if new is None and holder.startswith(FRONTEND):
            new = moves.frontend.get(rest)
    return token if new is None else lead + new + tail


def _changed(tokens: set[str], holder: str, moves: Moves, from_folder: bool) -> dict[str, str]:
    changed = {}
    for token in tokens:
        new = rewrite_token(token, holder, moves, from_folder)
        if new != token:
            changed[token] = new
    return changed


def rewrite_text(text: str, holder: str, moves: Moves, skip_imports: bool = False) -> str:
    """Every token of a file's text, after the moves. ``holder`` is the file's old path.

    ``skip_imports``: the syntax-tree pass has rewritten this Python file's import statements,
    so the tokens inside them are left as that pass wrote them. A line marked
    ``move-map: keep`` is left as well. In a Markdown page only a link target is read from the
    page's folder; a path anywhere else on the page is read from the repository root.
    """
    if not moves.paths:
        return text
    tokens = {token for token in TOKEN.findall(text) if '/' in token or '.' in token}
    page = holder.endswith(BARE_RELATIVE)
    changed = _changed(tokens, holder, moves, from_folder=not page)
    in_links = _changed(tokens, holder, moves, from_folder=True) if page else {}
    if not changed and not in_links:
        return text
    skip = spans.merged(
        (spans.python_imports(text) if skip_imports else []) + spans.kept_lines(text)
    )
    links = spans.markdown_links(text) if page else []

    def after(match: re.Match[str]) -> str:
        token = match.group(0)
        table = in_links if links and spans.inside(links, match.start()) else changed
        new = table.get(token)
        if new is None or (skip and spans.inside(skip, match.start())):
            return token
        return new

    return TOKEN.sub(after, text)
