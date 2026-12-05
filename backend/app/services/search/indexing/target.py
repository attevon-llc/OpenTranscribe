"""Which concrete index a ``TranscriptIndexingService`` writes, deletes and probes (#1232 Lane A).

With no target (every ordinary caller) bulk writes go through the write alias, so they land in
the live write index, and per-file deletes go through it too, so they also reach a building or
retained index. The realtime ``mget`` orphan probe needs ONE concrete index and asks the
topology for the write index. A rebuild constructs the service with an explicit
``ChunkIndexTarget``: every write, delete and probe then names that index, and vectors are made
with ITS spec, not the live one.
"""

from __future__ import annotations

from app.services.search import chunk_index_topology as topology
from app.services.search.chunk_index_topology import ChunkIndexTarget


class IndexTargetMixin:
    """Resolves the index names the plane mixins use."""

    target_index: ChunkIndexTarget | None = None

    def _write_index_name(self) -> str:
        """Where bulk writes and per-file deletes go."""
        if self.target_index is not None:
            return self.target_index.index
        return topology.write_alias()

    def _probe_index_name(self) -> str:
        """The ONE concrete index a by-id (``mget``) read may address."""
        if self.target_index is not None:
            return self.target_index.index
        return topology.cached_write_index()
