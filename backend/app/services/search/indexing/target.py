"""Which concrete index a ``TranscriptIndexingService`` writes, deletes and probes (#1232, #978).

Three kinds of operation, three answers:

* **Bulk writes** go to the write alias of the TENANT's index family (``space_routing``): the
  tenant of a document is its ``organization_id`` stamp, the same field every reader's tenant
  gate keys on, so a write and a read can never disagree about the space.
* **Deletes, counts and prunes** go through the global rewrite alias ``transcript_chunks_all``,
  so they reach a building or retained index and every other family too (an erasure or a
  reindex must not leave a copy in a space the file used to live in).
* The realtime ``mget`` orphan probe needs ONE concrete index: the tenant family's write index.

A rebuild constructs the service with an explicit ``ChunkIndexTarget``: every operation then
names that one index, and vectors are made with ITS spec.
"""

from __future__ import annotations

from app.services.search import chunk_index_topology as topology
from app.services.search.chunk_index_topology import ChunkIndexTarget
from app.services.search.space_routing import resolve


class IndexTargetMixin:
    """Resolves the index names the plane mixins use."""

    target_index: ChunkIndexTarget | None = None

    def _bulk_index_name(self, organization_id: int | None) -> str:
        """Where one tenant's bulk writes go."""
        if self.target_index is not None:
            return self.target_index.index
        return resolve(organization_id).write_alias

    def _rewrite_index_name(self) -> str:
        """Where per-file deletes, counts and prunes go (every copy of the file)."""
        if self.target_index is not None:
            return self.target_index.index
        return topology.all_alias()

    def _probe_index_name(self, organization_id: int | None) -> str:
        """The ONE concrete index a by-id (``mget``) read may address."""
        if self.target_index is not None:
            return self.target_index.index
        return topology.cached_write_index(resolve(organization_id).family)
