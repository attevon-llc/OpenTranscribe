"""Point a test's whole chunk plane at one throwaway index: writes, reads and rewrites.

Since the versioned chunk indices (#1232 Lane A) the plane has three names, decided in two
places:

* writes: ``settings.OPENSEARCH_CHUNKS_INDEX`` (``chunk_index_topology.write_alias``);
* reads: ``chunk_index_topology.CHUNKS_ALIAS_NAME`` (``read_alias``), which is also what
  ``space_routing.resolve(None).read_alias`` returns for the original family;
* rewrites (delete/update by query): ``f"{write}_all"`` (``all_alias``, #978).

A test that repointed only the setting wrote its documents into its throwaway index and then
searched the live stack's ``transcript_search``: every search surface came back empty (v0.8.0
T1 run 2, about 150 integration reds). This is the ONE place a test may move any of these;
``tests/unit/tooling/test_chunks_plane_repoint_discipline.py`` fails on any other.
"""

from __future__ import annotations

from typing import Any

import pytest


def point_chunks_plane(
    mp: pytest.MonkeyPatch,
    write: str,
    *,
    read: str | None = None,
    client: Any | None = None,
) -> None:
    """Point writes, reads and rewrites of the chunk plane at a test's own names.

    Args:
        mp: The test's ``monkeypatch`` (or a ``MonkeyPatch.context()``); undone with it.
        write: The write name: a concrete throwaway index the test created (the legacy
            layout, read directly), or the write alias of a versioned layout.
        read: The read alias, when the test builds a versioned layout with real aliases.
            ``None`` reads ``write`` itself, which is how a concrete index is read.
        client: When given and ``write`` is a concrete index, the rewrite alias
            ``<write>_all`` is pointed at it, as ``ensure_chunks_index_exists`` does for a
            legacy plane. It is removed with the index.
    """
    from app.core.config import settings
    from app.services.search import chunk_index_topology as topology

    mp.setattr(settings, "OPENSEARCH_CHUNKS_INDEX", write)
    mp.setattr(topology, "CHUNKS_ALIAS_NAME", read if read is not None else write)
    if client is None:
        return
    concrete = client.indices.exists(index=write) and not client.indices.exists_alias(name=write)
    if concrete:
        client.indices.put_alias(index=write, name=topology.all_alias())


def remove_chunks_plane(client: Any, write: str) -> None:
    """Delete ``write`` whether it is a concrete index or the alias of an app-made plane.

    A test that lets the app create the plane (``ensure_chunks_index_exists`` on a fresh name)
    gets a versioned ``<write>_v6_0001`` behind ``write`` as an alias; deleting by the alias
    name is refused (``matches an alias``, T1 run 2), so every index behind it goes instead.
    """
    from tests.fixtures.opensearch_test_index import delete_test_index

    if client.indices.exists_alias(name=write):
        for index in client.indices.get_alias(name=write):
            delete_test_index(client, index)
    else:
        delete_test_index(client, write)


class ConcreteChunkIndices:
    """``client.indices`` of a stub cluster whose chunk plane is one concrete index.

    ``chunk_index_topology`` asks ``exists``, ``exists_alias``, ``get_alias`` and (for the
    embedding spec) ``get_mapping`` before any reader may query; a stub answering only
    ``exists`` raised ``AttributeError`` on every search surface once readers were routed
    through the topology. This answers the pre-#1232 layout: a concrete index named by the
    write setting, no aliases, no ``_meta``.
    """

    def exists(self, index: str) -> bool:
        return True

    def exists_alias(self, name: str) -> bool:
        return False

    def get_alias(self, **_: Any) -> dict[str, Any]:
        return {}

    def get_mapping(self, index: str) -> dict[str, Any]:
        return {index: {"mappings": {}}}


def segments_for(media_file, db_session) -> list[dict[str, Any]]:
    """The file's stored transcript segments, in the shape the indexer takes."""
    from app.services.ingest_artifacts.service import load_ordered_segments

    return [
        {
            "start": segment["start_time"],
            "end": segment["end_time"],
            "text": segment["text"],
            "speaker": segment["speaker"],
        }
        for segment in load_ordered_segments(db_session, media_file.id)
    ]


def index_media_file(
    media_file,
    db_session,
    *,
    speakers: list[str],
    accessible_user_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Index the file's chunks through the real service; a failure sentinel fails the test."""
    from app.services.search.indexing_service import TranscriptIndexingService

    result = TranscriptIndexingService().index_transcript_chunks(
        file_id=media_file.id,
        file_uuid=str(media_file.uuid),
        user_id=media_file.user_id,
        segments=segments_for(media_file, db_session),
        title=media_file.title or "",
        speakers=speakers,
        tags=[],
        accessible_user_ids=accessible_user_ids,
    )
    assert isinstance(result, dict), f"indexing returned a failure sentinel: {result!r}"
    return result
