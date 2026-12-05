"""A stateful in-memory OpenSearch cluster for the index-bootstrap tests.

Models only what ``opensearch_service.indices`` / ``aliases`` call: ``indices.exists / create /
get_alias / exists_alias / put_alias / update_aliases / get_mapping / put_mapping``, ``count`` and
``reindex``. ``update_aliases`` is applied as ONE unit and recorded, so a test can assert that an
alias moved in a single request; a request naming an alias binding that does not exist fails the
way the real API does when none of its ``remove`` actions matches. ``reindex`` is recorded and
fails the test that did not expect it (it copies documents, so the bootstrap must never call it
on a v3 backup).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from opensearchpy.exceptions import NotFoundError
from opensearchpy.exceptions import RequestError


class _Indices:
    def __init__(self, cluster: FakeCluster) -> None:
        self._c = cluster

    def exists(self, index: str) -> bool:
        return index in self._c.indices

    def exists_alias(self, name: str) -> bool:
        return bool(self._c.bindings(name))

    def get_alias(self, name: str) -> dict[str, Any]:
        bound = self._c.bindings(name)
        if not bound:
            raise NotFoundError(404, "aliases_not_found_exception", {})
        return {index: {"aliases": {name: {}}} for index in bound}

    def create(self, index: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._c.on_create is not None:
            self._c.on_create(self._c, index)
        if index in self._c.indices:
            raise RequestError(
                400,
                "resource_already_exists_exception",
                {"error": {"type": "resource_already_exists_exception"}},
            )
        self._c.creates.append(index)
        self._c.indices[index] = {"body": body or {}, "aliases": set()}
        return {"acknowledged": True}

    def put_alias(self, index: str, name: str) -> dict[str, Any]:
        self._c.indices[index]["aliases"].add(name)
        return {"acknowledged": True}

    def update_aliases(self, body: dict[str, Any]) -> dict[str, Any]:
        self._c.alias_requests.append(body)
        staged = {name: set(spec["aliases"]) for name, spec in self._c.indices.items()}
        removed = 0
        for action in body["actions"]:
            ((kind, params),) = action.items()
            if kind == "add":
                staged[params["index"]].add(params["alias"])
            elif kind == "remove":
                if params["alias"] in staged.get(params["index"], set()):
                    staged[params["index"]].discard(params["alias"])
                    removed += 1
            else:
                raise AssertionError(f"unexpected alias action {kind}")
        wanted = sum(1 for a in body["actions"] if "remove" in a)
        if wanted and not removed:
            raise NotFoundError(404, "aliases_not_found_exception", {})
        for name, aliases in staged.items():
            self._c.indices[name]["aliases"] = aliases
        return {"acknowledged": True}

    def get_mapping(self, index: str) -> dict[str, Any]:
        names = [index] if index in self._c.indices else self._c.bindings(index)
        if not names:
            raise NotFoundError(404, "index_not_found_exception", {})
        return {name: {"mappings": self._c.mappings(name)} for name in names}

    def put_mapping(self, index: str, body: dict[str, Any]) -> dict[str, Any]:
        mappings = self._c.indices[index]["body"].setdefault("mappings", {})
        if "_meta" in body:
            mappings["_meta"] = body["_meta"]  # a whole-object replacement, like the real API
        mappings.setdefault("properties", {}).update(body.get("properties", {}))
        self._c.mapping_puts.append((index, body))
        return {"acknowledged": True}


class FakeCluster:
    """The ``opensearch_client`` the bootstrap talks to."""

    def __init__(self) -> None:
        self.indices: dict[str, dict[str, Any]] = {}
        self.creates: list[str] = []
        self.alias_requests: list[dict[str, Any]] = []
        self.mapping_puts: list[tuple[str, dict[str, Any]]] = []
        self.reindexes: list[dict[str, Any]] = []
        self.docs: dict[str, int] = {}
        #: The index each document write (``index`` or a ``bulk`` action) named, in order.
        self.writes: list[str] = []
        #: The index each ``search`` named; no documents are held, so every search is empty.
        self.searches: list[str] = []
        #: Called just before ``create`` looks, so a test can make a replica win the race.
        self.on_create: Callable[[FakeCluster, str], None] | None = None
        self.indices_api = _Indices(self)

    # ``client.indices`` is an attribute of the real client; expose it the same way.
    @property
    def indices_(self) -> _Indices:  # pragma: no cover - alias for readability in tests
        return self.indices_api

    def bindings(self, alias: str) -> list[str]:
        return sorted(n for n, spec in self.indices.items() if alias in spec["aliases"])

    def mappings(self, index: str) -> dict[str, Any]:
        return dict(self.indices[index]["body"].get("mappings", {}))

    def meta(self, index: str) -> dict[str, Any]:
        return dict(self.mappings(index).get("_meta", {}))

    def add_index(self, name: str, *, aliases: tuple[str, ...] = (), docs: int = 0) -> None:
        self.indices[name] = {"body": {}, "aliases": set(aliases)}
        self.docs[name] = docs

    def count(self, index: str) -> dict[str, int]:
        names = [index] if index in self.indices else self.bindings(index)
        return {"count": sum(self.docs.get(n, 0) for n in names)}

    def reindex(self, body: dict[str, Any], **_: Any) -> dict[str, Any]:
        self.reindexes.append(body)
        return {"created": 0, "updated": 0, "failures": []}


def install(monkeypatch, cluster: FakeCluster) -> FakeCluster:
    """Point ``opensearch_service.client`` at the fake, with ``cluster.indices`` as the API."""
    from app.services.opensearch_service import client as _client

    # The real client has ``.indices`` as an attribute; the fake keeps ``indices`` as its state, so
    # hand the module a thin adapter exposing the API under that name.
    adapter = _Adapter(cluster)
    monkeypatch.setattr(_client, "opensearch_client", adapter)
    return cluster


class _Adapter:
    def __init__(self, cluster: FakeCluster) -> None:
        self._cluster = cluster
        self.indices = cluster.indices_api

    def count(self, index: str) -> dict[str, int]:
        return self._cluster.count(index)

    def reindex(self, body: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        return self._cluster.reindex(body, **kwargs)

    def index(self, index: str, **_: Any) -> dict[str, Any]:
        self._cluster.writes.append(index)
        return {"result": "created"}

    def bulk(self, body: list[dict[str, Any]], **_: Any) -> dict[str, Any]:
        self._cluster.writes.extend(line["index"]["_index"] for line in body if "index" in line)
        return {"errors": False, "items": []}

    def search(self, index: str, **_: Any) -> dict[str, Any]:
        self._cluster.searches.append(index)
        return {"hits": {"hits": []}}
