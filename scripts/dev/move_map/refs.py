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
frontend alias              ``$lib/axios``, ``$lib/axios.ts`` (``$lib`` is ``frontend/src/lib``;
                            the aliases are read from ``frontend/kit.config.js``)
dotted Python module        ``app.services.foo`` and ``app.services.foo.NAME``
path from the file's folder ``../axios``, ``./Icon.svelte``, ``sub/page.md``: resolved from the
                            folder of the file that holds it, an import's extension optional;
                            only in the kinds of file listed in ``FILE_RELATIVE``
==========================  ===================================================================

The text pass itself (which reader gets which stretch of a file) is ``move_map/text.py``.

A path that follows a plain folder name (``backend/scripts/x.py`` when ``scripts/x.py`` moves)
is a different file and is never touched. A dotted name needs three parts outside an import
statement: ``app.state`` is also an attribute of a FastAPI application.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field

TOKEN = re.compile(r'[A-Za-z0-9_.$@~+/-]+')
IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
#: Import roots: a Python file under one of these is importable by its dotted path below it.
PYTHON_ROOTS = ('backend/', '')
FRONTEND = 'frontend/'
#: The one alias SvelteKit defines itself; the rest are read from the frontend's own config
#: (``kit.alias``, https://svelte.dev/docs/kit/configuration#alias), never listed here.
DEFAULT_ALIASES = {'$lib': 'frontend/src/lib'}
ALIAS_CONFIGS = ('frontend/kit.config.js', 'frontend/svelte.config.js', 'frontend/vite.config.ts')
_ALIAS_BLOCK = re.compile(r'\balias\s*:\s*\{([^}]*)\}')
_ALIAS_ENTRY = re.compile(
    r"""['"]?([$@#~]?[\w-]+)['"]?\s*:\s*(?:path\.resolve\(\s*)?['"](?:\./)?([^'"]+)['"]"""
)
#: Kinds of file whose imports this repo's eslint rule wants written with an alias, not ``../``.
SPECIFIER_HOLDERS = ('.ts', '.js', '.mjs', '.cjs', '.svelte')


def read_aliases(config: str, folder: str = 'frontend') -> dict[str, str]:
    """The ``alias: { $lib: './src/lib', ... }`` table of a config file, as alias -> repo folder."""
    block = _ALIAS_BLOCK.search(config)
    if block is None:
        return {}
    return {
        alias: posixpath.normpath(posixpath.join(folder, target))
        for alias, target in _ALIAS_ENTRY.findall(block.group(1))
    }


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
    #: Import alias -> the folder it stands for (``$lib`` -> ``frontend/src/lib``).
    aliases: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_ALIASES))

    @classmethod
    def of(
        cls,
        paths: dict[str, str],
        moving: dict[str, str],
        tracked: list[str],
        aliases: dict[str, str] | None = None,
    ) -> Moves:
        """Moves over a tree: ``tracked`` is what ``git ls-files`` lists now."""
        known = frozenset(tracked) | paths.keys()
        return cls(paths, moving, known, aliases or dict(DEFAULT_ALIASES))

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
        #: File name -> the moved paths that end in it.
        self.by_leaf: dict[str, list[str]] = {}
        for old in self.paths:
            folder, _, leaf = old.rpartition('/')
            self.leaves.setdefault(leaf, set()).add(folder.rpartition('/')[2])
            self.by_leaf.setdefault(leaf, []).append(old)
        self.folders = frozenset(
            path[:cut] for path in self.known for cut in range(len(path)) if path[cut] == '/'
        )
        self._folders_moved: dict[str, str] = {}

    def _add_alias(self, old: str, new: str) -> None:
        before, after = self.alias_form(old), self.alias_form(new)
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

    def alias_form(self, path: str) -> str | None:
        """A path under an alias root, written with the alias (``$lib/axios.ts``); else None."""
        for alias, folder in self.aliases.items():
            if path.startswith(folder + '/'):
                return f'{alias}/{path[len(folder) + 1 :]}'
        return None

    def target(self, path: str) -> str:
        """Where a path of the old tree is after the moves.

        A folder whose every file moved to one new folder is that folder; any other folder
        (one that keeps a file, or whose files went to different places) stays where it is.
        """
        new = self.paths.get(path)
        if new is not None:
            return new
        return self._folder_target(path) if path in self.folders else path

    def _folder_target(self, folder: str) -> str:
        cached = self._folders_moved.get(folder)
        if cached is not None:
            return cached
        below = folder + '/'
        inside = [old for old in self.paths if old.startswith(below)]
        stays = any(path.startswith(below) and path not in self.paths for path in self.known)
        found = {
            self.paths[old][: len(self.paths[old]) - len(old) + len(folder)]
            for old in inside
            if self.paths[old].endswith(old[len(folder) :])
        }
        whole = (
            bool(inside)
            and not stays
            and len(found) == 1
            and len(inside)
            == len([old for old in inside if self.paths[old].endswith(old[len(folder) :])])
        )
        target = found.pop() if whole else folder
        self._folders_moved[folder] = target
        return target


def _split_lead(token: str, moves: Moves) -> tuple[str, str]:
    """Cut ``./``, ``/`` or a ``$VAR/`` anchor off the front: what is left starts at the root."""
    match = re.match(r'(?:\./|/|\$[A-Za-z_][A-Za-z0-9_]*/)+', token)
    if match is None or match.group(0).startswith(tuple(f'{alias}/' for alias in moves.aliases)):
        return '', token
    return match.group(0), token[match.end() :]


def _dotted(token: str, moves: Moves) -> str | None:
    if '/' in token or token.split('.', 1)[0] not in moves.dotted_heads:
        return None
    new = moves.moved_dotted(token, MIN_DOTTED_PARTS)
    return None if new == token else new


def _relative(token: str, holder: str, moves: Moves, specifier: bool = False) -> str | None:
    """A token read as a path from its holder's folder, re-anchored after the moves.

    ``specifier``: the token is what an import names. One that would be rewritten to ``../x``
    is then written with the alias of the folder ``x`` is under, when it is under one.
    """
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
        aliased = moves.alias_form(new) if specifier and rewritten.startswith('../') else None
        return rewritten if aliased is None or rewritten == token else aliased
    return None


#: Where the dev containers see the checkout: ``./backend:/app``, ``./frontend:/app`` and, in
#: one overlay, ``./scripts:/app/scripts`` (the compose files' ``volumes:``).
CONTAINER = '/app/'
CONTAINER_ROOTS = ('backend/', 'frontend/', '')


def container(token: str, moves: Moves) -> tuple[str | None, str | None]:
    """A path inside a container, ``/app/scripts/foo.py``: (its rewrite, or why it needs review).

    Both None for any other token and for a path that names no moved file. Rewritten when one
    host file can be meant and it stays under its mount; else given back for review.
    """
    core = token.rstrip('.')
    if not core.startswith(CONTAINER):
        return None, None
    rest = core[len(CONTAINER) :]
    hosts = [root + rest for root in CONTAINER_ROOTS if root + rest in moves.known]
    old = next((host for host in hosts if host in moves.paths), None)
    if old is None:
        return None, None
    new, root = moves.paths[old], old[: len(old) - len(rest)]
    if len(hosts) == 1 and new.startswith(root):
        return CONTAINER + new[len(root) :] + token[len(core) :], None
    others = ', '.join(host for host in hosts if host != old)
    why = f'{others} is mounted there too' if others else f'it left {root}, which is the mount'
    return None, f'{core} may name {old}, now {new} ({why})'


def rewrite_token(
    token: str, holder: str, moves: Moves, from_folder: bool = True, specifier: bool = False
) -> str:
    """One token of the file ``holder`` (its path before this run), after the moves.

    ``from_folder``: the token may be a path from the holder's own folder, when the holder is
    a kind of file that writes such paths. False for the text of a Markdown page outside its
    link targets. ``specifier``: the token is what an import statement names.
    """
    core = token.rstrip('.')
    tail = token[len(core) :]
    if not core.strip('./'):
        return token
    if core.startswith(('./', '../')):
        relative = from_folder and holder.endswith(FILE_RELATIVE)
        new = _relative(core, holder, moves, specifier) if relative else None
        if new is None and core.startswith('./') and core[2:] in moves.paths:
            new = './' + moves.paths[core[2:]]
        return token if new is None else new + tail
    lead, rest = _split_lead(core, moves)
    # A bare link target of a page is a path from the page's folder before it is anything else.
    linked = from_folder and not lead and holder.endswith(BARE_RELATIVE)
    new = _relative(rest, holder, moves) if linked else None
    new = new or moves.paths.get(rest) or _module_path(rest, moves.paths, moves)
    if new is None and not lead:
        new = moves.backend.get(rest) or moves.alias.get(rest) or _dotted(rest, moves)
        new = new or _module_path(rest, moves.backend, moves, 'backend/')
        if new is None and holder.startswith(FRONTEND):
            new = moves.frontend.get(rest)
    return token if new is None else lead + new + tail


_ATTRIBUTES = re.compile(r'(?:\.[A-Za-z_][A-Za-z0-9_]*)*')


def _module_path(path: str, table: dict[str, str], moves: Moves, root: str = '') -> str | None:
    """A Python module written as a slash path without ``.py``, an attribute or two after it.

    ``backend/app/services/backup_service.run_pg_dump`` names ``backup_service.py``. A path
    that is itself a file or a folder of the tree is that file or folder, never the module.
    """
    if '/' not in path or root + path in moves.known or root + path in moves.folders:
        return None
    folder, _, leaf = path.rpartition('/')
    name, dot, attributes = leaf.partition('.')
    if not _ATTRIBUTES.fullmatch(dot + attributes):
        return None
    new = table.get(f'{folder}/{name}.py')
    if new is None or not new.endswith('.py'):
        return None
    return new[: -len('.py')] + dot + attributes
