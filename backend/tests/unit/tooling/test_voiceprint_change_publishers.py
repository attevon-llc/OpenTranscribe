"""Every write to a profile document either publishes or is reviewed as not needing to (issue #69).

An engine holds voiceprints in memory and learns of changes only from ``voiceprint_changes``.
A new code path that writes or deletes profile documents of the speaker index without
publishing would leave a deleted voiceprint matching until the next 60 s re-validation, so this
test scans ``backend/app`` for such writers and fails on any that is not in the reviewed list
below. Add the function to the list with the reason, or make it publish.

The scan is deliberately broad: a function that calls a write method (``index``, ``delete``,
``bulk``, ``update``, ``delete_by_query``, ``update_by_query``) on an OpenSearch client AND
mentions ``profile`` in its source. A writer of speaker documents that merely mentions a profile
id is therefore listed too, with the reason it needs no event.

``scope_changed`` (who may match against whom) is published by the functions in
``SCOPE_PUBLISHERS``: a collection share or unshare, a change of any voiceprint switch (every
layer ends in ``request_label_resync``) and an administrator removing or restoring an account.
Writers of ``CollectionMember`` and ``UserGroupMember`` (a file added to a shared collection, a
group member added) are deliberately NOT publishers: there are a dozen of them, and the engine
re-validates every index at each session start and every 60 s, which bounds their effect.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

pytestmark = pytest.mark.unit

APP = pathlib.Path(__file__).resolve().parents[3] / "app"
WRITE_METHODS = frozenset(
    {"index", "delete", "bulk", "update", "delete_by_query", "update_by_query"}
)

PUBLISHES = "publishes"
EXEMPT = "exempt"

#: ``module path relative to app/ : function`` -> (kind, reason).
REVIEWED: dict[str, tuple[str, str]] = {
    "services/opensearch_service/profiles.py:store_profile_embedding": (
        PUBLISHES,
        "the choke point of every profile vector write (upsert)",
    ),
    "services/opensearch_service/profiles.py:store_profile_embedding_v4": (
        PUBLISHES,
        "writes the live index too (the v4 name is legacy); upsert",
    ),
    "services/opensearch_service/profiles.py:remove_profile_embedding": (
        PUBLISHES,
        "the choke point of every single profile delete",
    ),
    "services/privacy/gdpr_voiceprint_erasure.py:delete_speaker_docs_by_query": (
        PUBLISHES,
        "every purge and erasure delete-by-query runs here: scope_changed for all",
    ),
    "services/privacy/purge.py:run_purge_pass": (
        EXEMPT,
        "deletes only through purge_voiceprint_docs, which ends in delete_speaker_docs_by_*",
    ),
    "services/opensearch_service/speaker_collections.py:update_speaker_collections": (
        EXEMPT,
        "speaker documents' collection ids; no vector or scope change",
    ),
    "services/opensearch_service/speaker_collections.py:move_speaker_to_profile_collection": (
        EXEMPT,
        "speaker documents' collection ids; no vector or scope change",
    ),
    "services/opensearch_service/speaker_collections.py:bulk_update_collection_assignments": (
        EXEMPT,
        "speaker documents' collection ids; no vector or scope change",
    ),
    "services/opensearch_service/speaker_maintenance.py:cleanup_orphaned_speaker_embeddings": (
        EXEMPT,
        "deletes speaker documents with no row; a speaker is never in a live index",
    ),
    "services/opensearch_service/speaker_metadata.py:update_speaker_profile": (
        EXEMPT,
        "the profile link and name of SPEAKER documents; the profile vector is untouched",
    ),
    "services/opensearch_service/speaker_write.py:add_speaker_embedding": (
        EXEMPT,
        "speaker documents (a profile id is a field of the speaker)",
    ),
    "services/opensearch_service/speaker_write.py:add_speaker_embedding_v4": (
        EXEMPT,
        "speaker documents (a profile id is a field of the speaker)",
    ),
    "services/opensearch_service/speaker_write.py:bulk_add_speaker_embeddings_v4": (
        EXEMPT,
        "speaker documents (a profile id is a field of the speaker)",
    ),
    "services/organizations/tenant_stamp_backfill.py:sync_profile_voiceprint_tenants": (
        EXEMPT,
        "rewrites the tenant stamp of a document, never its vector; scope comes from Postgres",
    ),
    "services/speakers/voiceprint_orphan_sweep.py:sweep_orphan_voiceprints": (
        EXEMPT,
        "deletes documents with no Postgres row; such a profile is in no scope",
    ),
    "tasks/search/opensearch_integrity_task.py:_cleanup_index_by_field": (
        EXEMPT,
        "deletes dangling documents of an index by a field; no Postgres row, no scope",
    ),
}


#: Functions that must publish ``scope_changed``.
SCOPE_PUBLISHERS = (
    "api/endpoints/media_collections/media_collections_shares.py:create_collection_share",
    "api/endpoints/media_collections/media_collections_shares.py:delete_collection_share",
    "services/privacy/label_reindex.py:request_label_resync",
    "services/organizations/removed_member_service.py:remove_account",
    "services/organizations/removed_member_service.py:restore_account",
)
#: Functions that mention ``CollectionShare`` and call ``add``/``delete`` without changing a share.
NOT_SHARE_WRITERS = frozenset({"services/access/permission_service.py:get_users_with_file_access"})
SHARE_WRITE_CALLS = frozenset({"add", "add_all", "delete", "merge"})


def _is_client(expression: ast.expr) -> bool:
    text = ast.unparse(expression).lower()
    return "client" in text or "opensearch" in text


def writers_of_profile_documents(sources: dict[str, str]) -> set[str]:
    """``<path>:<function>`` of every function that writes through an OpenSearch client and
    mentions ``profile``."""
    found: set[str] = set()
    for path, source in sources.items():
        if "profile" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            writes = any(
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr in WRITE_METHODS
                and _is_client(call.func.value)
                for call in ast.walk(node)
            )
            if writes and "profile" in (ast.get_source_segment(source, node) or ""):
                found.add(f"{path}:{node.name}")
    return found


def _app_sources() -> dict[str, str]:
    return {str(p.relative_to(APP)): p.read_text() for p in sorted(APP.rglob("*.py"))}


def _source_of(entry: str) -> str:
    path, name = entry.split(":")
    source = (APP / path).read_text()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name:
            return ast.get_source_segment(source, node) or ""
    raise AssertionError(f"{entry} not found")


def test_every_writer_of_profile_documents_is_reviewed():
    found = writers_of_profile_documents(_app_sources())

    assert found - REVIEWED.keys() == set(), (
        "a new writer of profile documents: make it publish a voiceprint_changes event "
        "(services/live/voiceprint_events.py) or add it to REVIEWED with the reason"
    )
    assert REVIEWED.keys() - found == set(), "a reviewed writer no longer exists: remove it"


@pytest.mark.parametrize("entry", [e for e, (kind, _) in REVIEWED.items() if kind == PUBLISHES])
def test_a_writer_that_must_publish_calls_the_publisher(entry):
    assert "voiceprint_events." in _source_of(entry)


def test_the_scan_sees_a_throwaway_direct_write():
    """Red check of the scanner itself: a direct delete of a profile document is found."""
    sources = {
        "services/new_feature.py": (
            "def drop(profile_uuid):\n"
            "    opensearch_client.delete(index='speakers', id=f'profile_{profile_uuid}')\n"
        )
    }

    assert writers_of_profile_documents(sources) == {"services/new_feature.py:drop"}


def test_the_scan_ignores_a_function_that_never_touches_a_client():
    sources = {"services/x.py": "def f(profile):\n    cache.delete(profile)\n"}

    assert writers_of_profile_documents(sources) == set()


def writers_of_collection_shares(sources: dict[str, str]) -> set[str]:
    """``<path>:<function>`` of every function that mentions ``CollectionShare`` and writes."""
    found: set[str] = set()
    for path, source in sources.items():
        if "CollectionShare" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if "CollectionShare" not in (ast.get_source_segment(source, node) or ""):
                continue
            writes = any(
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr in SHARE_WRITE_CALLS
                for call in ast.walk(node)
            )
            if writes:
                found.add(f"{path}:{node.name}")
    return found


def test_every_writer_of_a_collection_share_publishes_scope_changed():
    found = writers_of_collection_shares(_app_sources()) - NOT_SHARE_WRITERS

    assert found - set(SCOPE_PUBLISHERS) == set(), (
        "a new writer of collection shares: it must publish scope_changed "
        "(services/live/voiceprint_events.py) and be listed in SCOPE_PUBLISHERS"
    )


@pytest.mark.parametrize("entry", SCOPE_PUBLISHERS)
def test_a_scope_publisher_calls_publish_scope_changed(entry):
    assert "publish_scope_changed(" in _source_of(entry)


def test_the_share_scan_sees_a_throwaway_share_writer():
    sources = {
        "services/new_share.py": ("def grant(db):\n    db.add(CollectionShare(collection_id=1))\n")
    }

    assert writers_of_collection_shares(sources) == {"services/new_share.py:grant"}
