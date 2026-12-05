"""Which embedding models are served where, as ``fingerprint -> [urls]`` (#978 SM-A).

``docs/design/v080_search_phase2_plan.md`` sections 10.2 and 10.3. Every URL in
``SEARCH_EMBEDDING_REMOTE_URLS`` is asked what it serves: ``GET /v1/models`` when it answers
(a multi-model server, ``ot-engine`` later), otherwise ``GET /info`` (HF text-embeddings-
inference, one model per process; API 1.10.1). Several URLs that serve the same fingerprint are
replicas and are used round-robin. Topology stays env-only (#566); which tenant uses which
model is DB-backed (``search/space_queries.py``).

Nothing here imports torch or sentence-transformers (owner ruling D21,
``tests/unit/test_local_adapter_absent.py``): models are served by TEI or the engine.

The check (:func:`check_space`) compares the identity an index recorded in ``_meta.embedding``
with what is served. A mismatch disables that space's semantic leg and sets
``search_embedding_space_mismatch{space}``; the space is never queried with the wrong model.
"""

from __future__ import annotations

import itertools
import logging
import threading
from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from typing import Protocol

import requests

from app.core.embedding_models import OPENSEARCH_EMBEDDING_MODELS
from app.services.ingest_artifacts.sizing import EMBEDDING_MAX_WORDPIECES

from . import telemetry
from .space import SpaceIdentity
from .space import dtype_class_of
from .types import SPACE_TYPE

logger = logging.getLogger(__name__)

_CONNECT_TIMEOUT_S = 2.0
_READ_TIMEOUT_S = 5.0
_PROBE_TEXT = "dimension probe"


class ServerProbe(Protocol):
    """The two questions discovery asks a server (injected in tests)."""

    def get_json(self, url: str, path: str) -> dict[str, Any] | None:
        """``GET url+path`` as a JSON object; ``None`` when it is absent or unreachable."""
        ...

    def embed_dimension(self, url: str, model: str) -> int | None:
        """Width of the vector ``model`` returns for one short text; ``None`` on failure."""
        ...


class HttpServerProbe:
    """:class:`ServerProbe` over ``requests`` with bounded timeouts."""

    def __init__(self, api_key: str = "") -> None:
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._session = requests.Session()

    def get_json(self, url: str, path: str) -> dict[str, Any] | None:
        try:
            response = self._session.get(
                f"{url}{path}",
                headers=self._headers,
                timeout=(_CONNECT_TIMEOUT_S, _READ_TIMEOUT_S),
            )
        except requests.RequestException:
            logger.warning("Embedding server %s did not answer GET %s", url, path, exc_info=True)
            return None
        if response.status_code != 200:
            return None
        try:
            body = response.json()
        except ValueError:
            return None
        return body if isinstance(body, dict) else None

    def embed_dimension(self, url: str, model: str) -> int | None:
        try:
            response = self._session.post(
                f"{url}/v1/embeddings",
                json={"input": [_PROBE_TEXT], "model": model},
                headers=self._headers,
                timeout=(_CONNECT_TIMEOUT_S, _READ_TIMEOUT_S),
            )
            response.raise_for_status()
            return len(response.json()["data"][0]["embedding"])
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
            logger.warning("Dimension probe of %s at %s failed", model, url, exc_info=True)
            return None


@dataclass(frozen=True)
class ServedSpace:
    """One served model: its identity and the URLs (replicas) that serve it."""

    space_identity: SpaceIdentity
    urls: tuple[str, ...]


class ServedRegistry:
    """The result of one discovery pass. Immutable view plus a round-robin cursor."""

    def __init__(self, served: Sequence[ServedSpace]) -> None:
        self._by_fingerprint = {s.space_identity.fingerprint(): s for s in served}
        self._cursor = itertools.count()
        self._lock = threading.Lock()

    @property
    def spaces(self) -> list[ServedSpace]:
        """Every served model, in discovery order."""
        return list(self._by_fingerprint.values())

    def urls_for(self, fingerprint: str) -> tuple[str, ...]:
        """The replicas serving ``fingerprint`` (empty when none)."""
        served = self._by_fingerprint.get(fingerprint)
        return served.urls if served else ()

    def pick_url(self, fingerprint: str) -> str | None:
        """The next replica for ``fingerprint``, round-robin; ``None`` when none serves it."""
        urls = self.urls_for(fingerprint)
        if not urls:
            return None
        with self._lock:
            turn = next(self._cursor)
        return urls[turn % len(urls)]

    def serving(self, identity: SpaceIdentity) -> list[ServedSpace]:
        """Served models that produce ``identity``'s vectors (``identity.matches``)."""
        return [s for s in self._by_fingerprint.values() if identity.matches(s.space_identity)]

    def served_identity(self, wanted: SpaceIdentity, model: str) -> SpaceIdentity | None:
        """The identity of the first server producing ``wanted``'s vectors with exactly ``model``.

        Callers get the pinned identity (which names the space) without reaching into the
        served entries themselves. ``None`` when no server serves that model in that space.
        """
        for space in self.serving(wanted):
            if space.space_identity.model == model:
                return space.space_identity
        return None


def _catalog_dimension(model: str) -> int | None:
    info = OPENSEARCH_EMBEDDING_MODELS.get(f"huggingface/{model}")
    return info["dimension"] if info else None


def _identity(
    *,
    url: str,
    probe: ServerProbe,
    tokenizer_sha: Callable[[str, str | None], str | None],
    model: str,
    revision: str | None,
    dtype: str | None,
    dimension: int | None,
    window_tokens: int | None,
    space_type: str | None,
    tokenizer_sha256: str | None,
) -> SpaceIdentity | None:
    dim = dimension or _catalog_dimension(model) or probe.embed_dimension(url, model)
    if not model or not dim:
        logger.warning("Embedding server %s: model %r has no resolvable dimension", url, model)
        return None
    return SpaceIdentity(
        model=model,
        revision=revision,
        dimension=int(dim),
        window_tokens=int(window_tokens or EMBEDDING_MAX_WORDPIECES),
        space_type=space_type or SPACE_TYPE,
        tokenizer_sha256=tokenizer_sha256 or tokenizer_sha(model, revision),
        dtype_class=dtype_class_of(dtype),
    )


def _read_server(
    url: str, probe: ServerProbe, tokenizer_sha: Callable[[str, str | None], str | None]
) -> list[SpaceIdentity]:
    models = probe.get_json(url, "/v1/models")
    found: list[SpaceIdentity | None] = []
    if models is not None and isinstance(models.get("data"), list):
        for entry in models["data"]:
            if not isinstance(entry, dict):
                continue
            found.append(
                _identity(
                    url=url,
                    probe=probe,
                    tokenizer_sha=tokenizer_sha,
                    model=str(entry.get("id") or ""),
                    revision=entry.get("revision"),
                    dtype=entry.get("dtype"),
                    dimension=entry.get("dimension"),
                    window_tokens=entry.get("window_tokens"),
                    space_type=entry.get("space_type"),
                    tokenizer_sha256=entry.get("tokenizer_sha256"),
                )
            )
        return [i for i in found if i is not None]
    info = probe.get_json(url, "/info")
    if info is None:
        return []
    identity = _identity(
        url=url,
        probe=probe,
        tokenizer_sha=tokenizer_sha,
        model=str(info.get("model_id") or ""),
        revision=info.get("model_sha"),
        dtype=info.get("model_dtype"),
        dimension=None,
        window_tokens=None,
        space_type=None,
        tokenizer_sha256=None,
    )
    return [identity] if identity else []


def discover(
    urls: Sequence[str],
    *,
    probe: ServerProbe,
    tokenizer_sha: Callable[[str, str | None], str | None],
) -> ServedRegistry:
    """Ask every URL what it serves and group the answers by fingerprint.

    Unreachable URLs are left out (and logged by the probe); a model served by two URLs gets
    both as replicas.
    """
    grouped: dict[str, tuple[SpaceIdentity, list[str]]] = {}
    for url in urls:
        for identity in _read_server(url, probe, tokenizer_sha):
            _, replicas = grouped.setdefault(identity.fingerprint(), (identity, []))
            if url not in replicas:
                replicas.append(url)
    return ServedRegistry([ServedSpace(identity, tuple(r)) for identity, r in grouped.values()])


@dataclass(frozen=True)
class SpaceCheck:
    """Verdict of comparing one space's recorded identity with what is served.

    Attributes:
        space_key: The space checked.
        ok: A served model produces this space's vectors.
        reason: ``ok`` | ``not_served`` | ``no_identity`` (an index written before SM-A).
    """

    space_key: str
    ok: bool
    reason: str


def check_space(
    space_key: str, index: SpaceIdentity | None, registry: ServedRegistry
) -> SpaceCheck:
    """Compare an index's recorded identity with the served models. Pure."""
    if index is None:
        return SpaceCheck(space_key, False, "no_identity")
    if not registry.serving(index):
        return SpaceCheck(space_key, False, "not_served")
    return SpaceCheck(space_key, True, "ok")


_mismatch_lock = threading.Lock()
_mismatched: dict[str, str] = {}


def publish_checks(checks: Sequence[SpaceCheck]) -> None:
    """Replace this process's verdicts with ``checks`` and publish the gauge for each.

    A space absent from ``checks`` (retired since the last pass) drops out, and its gauge goes
    to 0 so a stale alert clears. A space with a failed check must not be queried
    semantically: readers consult :func:`mismatched_spaces`.
    """
    with _mismatch_lock:
        previous = set(_mismatched)
        _mismatched.clear()
        _mismatched.update({c.space_key: c.reason for c in checks if not c.ok})
    for gone in previous - {c.space_key for c in checks}:
        telemetry.set_space_mismatch(gone, False)
    for check in checks:
        telemetry.set_space_mismatch(check.space_key, not check.ok)


def mismatched_spaces() -> dict[str, str]:
    """``space_key -> reason`` of every space whose last check failed (the admin banner, and
    the readers that must fall back to BM25 for that space)."""
    with _mismatch_lock:
        return dict(_mismatched)
