"""One database session per request: no code a route reaches opens a second one.

Owner rule. A route handler gets its session from ``get_db`` and hands it down. A service it
calls that opens a ``SessionLocal()`` / ``session_scope()`` of its own gets a second pooled
connection that cannot see the request's uncommitted rows, can wait on a lock the request holds,
and doubles the request's pool use.

The scan below builds a call graph over ``backend/app`` (calls resolved through each module's
imports and ``self.`` methods; calls on objects of unknown type are not followed) and marks:

* **hard**: a function that opens a session while it has no session parameter, or that calls a
  hard function, or that calls a *soft* function without passing a session;
* **soft**: a function that has a session parameter and falls back to its own session when it is
  not given one (``session_or_own``, ``db=None`` helpers). A caller that passes a session
  through is clean; one that does not is hard.

Every function under ``app/api`` and ``app/middleware`` is an entry point. One that opens a
session, or reaches a hard function without handing it a session, is a finding. A finding is
fixed by passing the request session down. The few that must keep a private session are in
``SANCTIONED``, each with the reason, and each must still open a session (a stale entry fails).

The scan follows calls, so a Celery task reached only through ``.delay()`` is not a finding.
It does not follow calls on objects of unknown type (``self._client().search(...)``), calls
through a callback handed in as an argument, or a method called through a class.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import pytest

APP_ROOT = Path(__file__).resolve().parents[2] / "app"

#: Names that open a session when called with no arguments (``session_scope(db)`` borrows).
FACTORIES = frozenset(
    {
        "SessionLocal",
        "session_scope",
        "_session_scope",
        "sessionmaker",
        "_default_session_factory",
    }
)

#: Opens a session only when it is handed none; a function that calls it is soft.
BORROWING_OPENERS = frozenset({"session_or_own"})

#: Parameter and argument names that carry a session.
SESSION_NAMES = frozenset({"db", "session", "sess", "_db", "own", "db_session"})

#: Sources that define a session factory rather than use one.
FACTORY_MODULES = frozenset({"app.db.base"})

ENTRY_PREFIXES = ("app.api", "app.middleware")

#: ``<module>::<function>`` -> why it keeps a session of its own. Each is reached from a route.
SANCTIONED: dict[str, str] = {
    "app.services.access.support_access_service::record_use": (
        "Writes the support-access use row in its own session ON PURPOSE: the row must survive a "
        "request that later rolls back, and the request fails closed (503) when it cannot be "
        "written. A shared session would drop the record with the failed request."
    ),
    "app.services.erasure_receipt.measure::measure_all": (
        "Counts each erasure store and rolls back after every count so one failed statement does "
        "not poison the next. On the request's session that rollback would discard the erase's "
        "own pending work, so the measurement keeps its own read session."
    ),
    "app.services.takedown.media_revocation_cache::hidden_from_requester": (
        "Called from the SSE frame generator of the subtitle export, which runs after the "
        "response has started and so outlives the request's get_db session."
    ),
    "app.services.voiceprint_upgrade.csv_export::iter_csv": (
        "A StreamingResponse generator: it pages with one short session per page and the "
        "handler closes the request session before returning it, so no pooled connection is "
        "held while the body streams."
    ),
    "app.api.websockets::_authenticate_in_session": (
        "A WebSocket has no request-scoped session (no get_db); authentication reads in one "
        "short session and releases it before the socket is served."
    ),
    "app.api.endpoints.speakers.speakers_profile_workflow::_clear_video_cache_for_speaker": (
        "Only the Celery speaker-update and speaker-merge tasks call it (it lives beside the "
        "workflow it serves); it reads one filename in a short session before the MinIO deletes."
    ),
    "app.services.search.space_admin::cancel_move": (
        "Cancelling a move removes the tenant's documents from the target in OpenSearch, which no "
        "transaction may span, and releases the move slot in short commits of its own that are "
        "shared with the Celery tasks (tenant_move_db: one short session per call)."
    ),
    "app.services.search.space_admin::claim_rollback": (
        "Claims the rollback slot and the tenant in commits of their own, so a stalled request "
        "cannot hold the move slot; the same short per-call sessions the rollback task uses."
    ),
    "app.services.embeddings.factory::active_catalog_model": (
        "The active-model read behind the embedding-provider cache: it runs only when the "
        "chunk-index generation has moved and the provider is rebuilt, from requests and workers "
        "alike. (The tenant-space cache behind `space_routing.resolve` fills the same way, through "
        "a loader passed as a default argument, which this scan does not follow.)"
    ),
    "app.api.endpoints.files.crud::publish_text_edit_followups": (
        "Runs as a BackgroundTask after the response, when the request's session is already "
        "closed; it queues debounced follow-ups and owns its own short reads for their lifetime."
    ),
    "app.tasks.search.opensearch_integrity_task::get_integrity_counts": (
        "The dry run of the orphan sweep, run inline for the admin page: it reads whole id sets "
        "in short sessions so no transaction spans the OpenSearch scan between them."
    ),
    "app.tasks.storage.storage_orphan_sweep_task::get_storage_orphan_counts": (
        "The dry run of the storage sweep, run inline for the admin page; it shares the sweep's "
        "short id-set reads so no transaction spans the object-store listing."
    ),
}


@dataclass(frozen=True)
class Finding:
    """One place a route reaches a session of its own."""

    where: str
    via: str

    def __str__(self) -> str:
        return f"{self.where} -> {self.via}"


def _module_name(path: Path, root: Path) -> str:
    parts = list(path.relative_to(root.parent).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _load(root: Path) -> dict[str, ast.Module]:
    return {
        _module_name(path, root): ast.parse(path.read_text(encoding="utf-8"))
        for path in sorted(root.rglob("*.py"))
    }


def _imports(module: str, tree: ast.Module, is_package: bool) -> dict[str, tuple[str, str | None]]:
    package = module if is_package else module.rpartition(".")[0]
    found: dict[str, tuple[str, str | None]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".")
                parts = parts[: len(parts) - (node.level - 1)]
                base = ".".join([*parts, *([node.module] if node.module else [])])
            for alias in node.names:
                found[alias.asname or alias.name] = (base, alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    found[alias.asname] = (alias.name, None)
                else:
                    found[alias.name.split(".")[0]] = (alias.name.split(".")[0], None)
    return found


Function = ast.FunctionDef | ast.AsyncFunctionDef


class CallGraph:
    """Functions of the scanned modules, their calls, and which of them open a session."""

    def __init__(self, sources: dict[str, ast.Module]) -> None:
        self.defs: dict[tuple[str, str], Function] = {}
        self.imports: dict[str, dict[str, tuple[str, str | None]]] = {}
        for module, tree in sources.items():
            self.imports[module] = _imports(module, tree, is_package=False)
            self._collect(module, tree, [])
        self.direct, borrowing = self._direct_openers()
        self.soft = {
            k for k in self.direct if self._has_session_param(self.defs[k]) or k in borrowing
        }
        self.hard = set(self.direct) - self.soft
        self.edges = {k: self._edges(k) for k in self.defs}

    def _collect(self, module: str, node: ast.AST, qual: list[str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                path = [*qual, child.name]
                self.defs[(module, ".".join(path))] = child
                self._collect(module, child, path)
            elif isinstance(child, ast.ClassDef):
                self._collect(module, child, [*qual, child.name])
            else:
                self._collect(module, child, qual)

    @staticmethod
    def _has_session_param(fn: Function) -> bool:
        args = fn.args
        return any(
            a.arg in SESSION_NAMES for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]
        )

    @staticmethod
    def _callee_name(call: ast.Call) -> str | None:
        func = call.func
        if isinstance(func, ast.Name):
            return func.id
        return func.attr if isinstance(func, ast.Attribute) else None

    def _direct_openers(self) -> tuple[dict[tuple[str, str], int], set[tuple[str, str]]]:
        found: dict[tuple[str, str], int] = {}
        borrowing: set[tuple[str, str]] = set()
        for key, fn in self.defs.items():
            if key[0] in FACTORY_MODULES:
                continue
            for node in ast.walk(fn):
                if not isinstance(node, ast.Call):
                    continue
                name = self._callee_name(node)
                if name in BORROWING_OPENERS:
                    found.setdefault(key, node.lineno)
                    borrowing.add(key)
                elif name in FACTORIES:
                    if name == "session_scope" and (node.args or node.keywords):
                        continue  # ``session_scope(db)`` borrows ``db``
                    found.setdefault(key, node.lineno)
        return found, borrowing

    @staticmethod
    def passes_session(call: ast.Call) -> bool:
        """Whether ``call`` hands a session on (a literal ``None`` does not)."""
        values = [*call.args, *(k.value for k in call.keywords)]
        for value in values:
            if isinstance(value, ast.Constant) and value.value is None:
                continue
            for node in ast.walk(value):
                if isinstance(node, ast.Name) and node.id in SESSION_NAMES:
                    return True
                if isinstance(node, ast.Attribute) and node.attr in {"session", "db"}:
                    return True
        return False

    def _resolve(self, module: str, qual: str, call: ast.Call) -> list[tuple[str, str]]:
        func = call.func
        imports = self.imports[module]
        out: list[tuple[str, str]] = []
        if isinstance(func, ast.Name):
            parts = qual.split(".")
            for i in range(len(parts), -1, -1):
                key = (module, ".".join([*parts[:i], func.id]))
                if key in self.defs:
                    out.append(key)
                    break
            if func.id in imports:
                base, original = imports[func.id]
                if original and (base, original) in self.defs:
                    out.append((base, original))
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            owner = func.value.id
            if owner in {"self", "cls"}:
                parts = qual.split(".")
                for i in range(len(parts) - 1, 0, -1):
                    key = (module, ".".join([*parts[:i], func.attr]))
                    if key in self.defs:
                        out.append(key)
                        break
            elif owner in imports:
                base, original = imports[owner]
                target = f"{base}.{original}" if original else base
                if (target, func.attr) in self.defs:
                    out.append((target, func.attr))
        return out

    def _edges(self, key: tuple[str, str]) -> list[tuple[tuple[str, str], bool, int]]:
        edges = []
        for node in ast.walk(self.defs[key]):
            if not isinstance(node, ast.Call):
                continue
            for target in self._resolve(key[0], key[1], node):
                if target[1].rsplit(".", 1)[-1] in FACTORIES | BORROWING_OPENERS:
                    continue
                edges.append((target, self.passes_session(node), node.lineno))
        return edges

    def propagate(
        self, sanctioned: Iterable[tuple[str, str]]
    ) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
        """``(hard, soft)`` once every function that reaches a session of its own is marked.

        ``sanctioned`` functions stop the propagation: they are neither hard nor soft.
        """
        barrier = set(sanctioned)
        hard = set(self.hard) - barrier
        soft = set(self.soft) - barrier
        changed = True
        while changed:
            changed = False
            for key, edges in self.edges.items():
                if key in hard or key in barrier:
                    continue
                for target, passes, _line in edges:
                    if target == key or target in barrier:
                        continue
                    if target in hard or (target in soft and not passes):
                        hard.add(key)
                        soft.discard(key)
                        changed = True
                        break
                    if (
                        target in soft
                        and passes
                        and key not in soft
                        and self._has_session_param(self.defs[key])
                    ):
                        # A conduit: it hands its own session on, so callers must hand it one.
                        soft.add(key)
                        changed = True
        return hard, soft


def findings(
    sources: dict[str, ast.Module],
    sanctioned: Iterable[str] = (),
    graph: CallGraph | None = None,
) -> list[Finding]:
    """Every entry point (``app.api``, ``app.middleware``) that reaches a private session."""
    barrier = {(m, f) for m, f in (s.split("::", 1) for s in sanctioned)}
    graph = graph or CallGraph(sources)
    hard, soft = graph.propagate(barrier)
    found: list[Finding] = []
    for key in sorted(graph.defs):
        if not key[0].startswith(ENTRY_PREFIXES) or key in barrier:
            continue
        where = f"{key[0]}::{key[1]}"
        if key in graph.direct and key in hard:
            found.append(Finding(where, "opens a session"))
        for target, passes, _line in graph.edges[key]:
            if target in hard or (target in soft and not passes):
                found.append(Finding(where, f"{target[0]}::{target[1]}"))
    return found


def _source(**modules: str) -> dict[str, ast.Module]:
    return {name.replace("__", "."): ast.parse(text) for name, text in modules.items()}


# ---- the repo -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def app_graph() -> CallGraph:
    return CallGraph(_load(APP_ROOT))


def test_no_route_reaches_a_session_of_its_own(app_graph):
    open_findings = findings({}, SANCTIONED, app_graph)

    assert open_findings == [], (
        "a request path opens a second database session; pass the request's session down "
        "(`db: Session = Depends(get_db)`, then `db=db`), or sanction it in SANCTIONED with a reason:\n"
        + "\n".join(f"  {f}" for f in open_findings)
    )


@pytest.mark.parametrize("name", sorted(SANCTIONED))
def test_every_sanctioned_function_is_still_what_keeps_a_route_clean(app_graph, name):
    """Dropping one entry must surface a route; otherwise the entry is stale."""
    without = [n for n in SANCTIONED if n != name]

    assert findings({}, without, app_graph), f"no route reaches {name} any more: drop its entry"


def test_every_sanctioned_entry_has_a_reason():
    assert all(len(reason) > 40 for reason in SANCTIONED.values())


# ---- the scan itself: each rule must fire on a seeded case -----------------------------------


def test_a_route_that_opens_a_session_is_a_finding():
    sources = _source(
        app__api__r="from app.db.base import SessionLocal\n"
        "def handler():\n    db = SessionLocal()\n    return db\n"
    )
    assert [str(f) for f in findings(sources)] == ["app.api.r::handler -> opens a session"]


def test_a_route_that_reaches_a_service_session_is_a_finding():
    sources = _source(
        app__api__r="from app.services import svc\ndef handler(db):\n    return svc.read(1)\n",
        app__services__svc="from app.db.session_utils import session_scope\n"
        "def read(x):\n    with session_scope() as db:\n        return db\n",
    )
    assert [str(f) for f in findings(sources)] == ["app.api.r::handler -> app.services.svc::read"]


def test_a_second_hop_is_followed():
    sources = _source(
        app__api__r="from app.services.svc import outer\ndef handler(db):\n    return outer(1)\n",
        app__services__svc="from app.services.inner import read\n"
        "def outer(x):\n    return read(x)\n",
        app__services__inner="from app.db.base import SessionLocal\n"
        "def read(x):\n    return SessionLocal()\n",
    )
    assert [f.via for f in findings(sources)] == ["app.services.svc::outer"]


def test_a_soft_helper_called_without_a_session_is_a_finding():
    sources = _source(
        app__api__r="from app.services.svc import read\ndef handler(db):\n    return read(1)\n",
        app__services__svc="from app.db.session_utils import session_or_own\n"
        "from app.db.base import SessionLocal\n"
        "def read(x, db=None):\n    own = db or SessionLocal()\n    return own\n",
    )
    assert [f.via for f in findings(sources)] == ["app.services.svc::read"]


def test_a_literal_none_does_not_count_as_passing_a_session():
    sources = _source(
        app__api__r="from app.services.svc import read\ndef handler(db):\n    return read(1, None)\n",
        app__services__svc="from app.db.base import SessionLocal\n"
        "def read(x, db=None):\n    return db or SessionLocal()\n",
    )
    assert [f.via for f in findings(sources)] == ["app.services.svc::read"]


def test_a_soft_helper_given_the_request_session_is_clean():
    sources = _source(
        app__api__r="from app.services.svc import read\ndef handler(db):\n    return read(1, db=db)\n",
        app__services__svc="from app.db.base import SessionLocal\n"
        "def read(x, db=None):\n    return db or SessionLocal()\n",
    )
    assert findings(sources) == []


def test_a_helper_that_drops_the_session_it_was_given_is_a_finding():
    sources = _source(
        app__api__r="from app.services.svc import outer\ndef handler(db):\n    return outer(1, db)\n",
        app__services__svc="from app.services.inner import read\n"
        "def outer(x, db):\n    return read(x)\n",
        app__services__inner="from app.db.base import SessionLocal\n"
        "def read(x):\n    return SessionLocal()\n",
    )
    assert [f.via for f in findings(sources)] == ["app.services.svc::outer"]


def test_a_borrowing_session_scope_is_not_a_factory():
    sources = _source(
        app__api__r="from app.services.svc import read\ndef handler(db):\n    return read(db)\n",
        app__services__svc="from app.services.sjs import session_scope\n"
        "def read(db):\n    with session_scope(db) as s:\n        return s\n",
    )
    assert findings(sources) == []


def test_a_task_function_reached_only_through_delay_is_not_a_finding():
    sources = _source(
        app__api__r="from app.tasks.t import work\ndef handler(db):\n    return work.delay(1)\n",
        app__tasks__t="from app.db.session_utils import session_scope\n"
        "def work(x):\n    with session_scope() as db:\n        return db\n",
    )
    assert findings(sources) == []


def test_a_sanctioned_function_stops_the_propagation():
    sources = _source(
        app__api__r="from app.services.svc import read\ndef handler(db):\n    return read(1)\n",
        app__services__svc="from app.db.session_utils import session_scope\n"
        "def read(x):\n    with session_scope() as db:\n        return db\n",
    )
    assert findings(sources, ["app.services.svc::read"]) == []


def test_the_session_factory_module_itself_is_not_a_finding():
    sources = _source(
        app__db__base="from sqlalchemy.orm import sessionmaker\n"
        "def get_db():\n    return sessionmaker()\n",
        app__api__r="from app.db.base import get_db\ndef handler(db=get_db):\n    return db\n",
    )
    assert findings(sources) == []
