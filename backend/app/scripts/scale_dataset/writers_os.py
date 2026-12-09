"""OpenSearch writer of the fast path: bulk load with refresh and replicas suspended (plan 7.4).

``opensearchpy.helpers.bulk`` (opensearch-py 3.2: ``chunk_size`` documents and ``max_chunk_bytes``
per request; https://opensearch.org/docs/latest/clients/python-low-level/#bulk-helpers) sends 5 to
10 MB requests. ``refresh_interval`` is set to ``-1`` and replicas to 0 for the build and put back
to the values read beforehand, then the index is refreshed once.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from opensearchpy import helpers

logger = logging.getLogger(__name__)

MARK_FIELD = "loadtest_dataset"
BULK_BYTES = 8 * 1024 * 1024
BULK_DOCS = 500


class OsWriter:
    """Writes ``(id, source)`` documents to one index or alias and restores its settings."""

    def __init__(self, client: Any, index: str) -> None:
        """Write to ``index`` (an index name or alias) through ``client``."""
        self.client = client
        self.index = index
        self.written = 0
        self._prior: dict[str, Any] = {}

    def prepare(self) -> None:
        """Map the mark field and suspend refresh and replicas, remembering the old values."""
        self.client.indices.put_mapping(
            index=self.index, body={"properties": {MARK_FIELD: {"type": "keyword"}}}
        )
        got = self.client.indices.get_settings(index=self.index)
        idx = next(iter(got.values()))["settings"]["index"]
        self._prior = {
            "refresh_interval": idx.get("refresh_interval", "1s"),
            "number_of_replicas": idx.get("number_of_replicas", "0"),
        }
        self.client.indices.put_settings(
            index=self.index, body={"index": {"refresh_interval": "-1", "number_of_replicas": 0}}
        )

    def write(self, docs: Iterable[tuple[str, dict[str, Any]]]) -> int:
        """Bulk index ``docs``; any failed item raises (``raise_on_error``)."""
        actions = (
            {"_op_type": "index", "_index": self.index, "_id": i, "_source": s} for i, s in docs
        )
        ok, _ = helpers.bulk(
            self.client,
            actions,
            chunk_size=BULK_DOCS,
            max_chunk_bytes=BULK_BYTES,
            max_retries=3,
            refresh=False,
        )
        self.written += int(ok)
        return int(ok)

    def restore(self) -> None:
        """Put refresh and replicas back to what ``prepare`` read, then refresh once."""
        if self._prior:
            self.client.indices.put_settings(index=self.index, body={"index": self._prior})
            self._prior = {}
        self.client.indices.refresh(index=self.index)


class OsRouter:
    """Routes each document to its tenant's write alias, one :class:`OsWriter` per alias.

    ``route(organization_id)`` returns ``(write_alias, embedding_space_stamp)``; production passes
    ``space_routing.resolve``'s fields so cloned documents land in the family a real write would.
    """

    def __init__(self, client: Any, route: Any) -> None:
        """Route documents with ``route(organization_id) -> (alias, stamp)``."""
        self.client = client
        self.route = route
        self._writers: dict[str, OsWriter] = {}
        self._stamps: dict[int | None, tuple[str, str]] = {}

    def _target(self, org: int | None) -> tuple[str, str]:
        if org not in self._stamps:
            self._stamps[org] = self.route(org)
        return self._stamps[org]

    def _writer(self, alias: str) -> OsWriter:
        if alias not in self._writers:
            writer = OsWriter(self.client, alias)
            writer.prepare()
            self._writers[alias] = writer
        return self._writers[alias]

    def prepare(self) -> None:
        """Open the personal-scope alias now so a missing index fails before any row is written."""
        self._writer(self._target(None)[0])

    def write(self, docs: list[tuple[str, dict[str, Any]]]) -> int:
        """Stamp each document's embedding space and bulk it to its tenant's alias."""
        by_alias: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for doc_id, src in docs:
            alias, stamp = self._target(src.get("organization_id"))
            src["embedding_space"] = stamp
            by_alias.setdefault(alias, []).append((doc_id, src))
        return sum(self._writer(a).write(items) for a, items in by_alias.items())

    def restore(self) -> None:
        """Restore every alias's refresh interval and replicas; a failing alias does not skip the rest."""
        _restore_each(list(self._writers.values()))


def _restore_each(writers: list[OsWriter]) -> None:
    if writers:
        try:
            writers[0].restore()
        finally:
            _restore_each(writers[1:])
