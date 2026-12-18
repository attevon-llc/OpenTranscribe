"""A purge selects voiceprint documents by what Postgres says is in its scope, not by their stamp.

A document written before the tenant backfill carries no ``organization_id``; a document can
also carry the WRONG one. Selecting by the stamp then misses an unstamped organization document
in the organization's own purge, and lets a member's personal purge delete it. These tests seed
deliberately inconsistent documents and clusters and assert exactly which survive each scope's
purge, and that the audit counts are what the store reported deleted.

Real Postgres rows; the speaker index is the in-memory ``FakeOpenSearch``; the centroid rebuild
of a cluster that also holds another tenant's speakers runs through ``speaker_os_seams``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING
from typing import cast

import pytest

from app.core.capabilities import COMMUNITY_CAPABILITIES
from app.core.capabilities import reset_capability_resolver
from app.core.capabilities import set_capability_resolver
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.models.speaker import SpeakerClusterMember
from app.services.privacy import purge
from app.services.privacy import purge_scope
from app.services.privacy.policy import clear_write_backstop_cache
from tests.fixtures.fake_speaker_index import FakeOpenSearch
from tests.fixtures.speaker_cleanup_seams import VOICE_A
from tests.fixtures.speaker_cleanup_seams import VOICE_B
from tests.fixtures.speaker_cleanup_seams import cosine
from tests.fixtures.speaker_cleanup_seams import make_cluster
from tests.fixtures.speaker_cleanup_seams import make_profile
from tests.fixtures.speaker_cleanup_seams import make_speaker

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.usefixtures("speaker_os_seams")


class _KeepOpen:
    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    def close(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _capabilities():
    set_capability_resolver(
        lambda _r: {**COMMUNITY_CAPABILITIES, "organizations": True, "org.defaults": True}
    )
    clear_write_backstop_cache()
    yield
    reset_capability_resolver()
    clear_write_backstop_cache()


@pytest.fixture
def index(monkeypatch) -> FakeOpenSearch:
    fake = FakeOpenSearch()
    monkeypatch.setattr("app.services.opensearch_service.opensearch_client", fake)
    return fake


def _world(gov, index, speaker_os_seams) -> SimpleNamespace:
    """Org A, a personal workspace and org B, with documents that do not agree with their rows."""
    db = gov.db

    def speaker(owner, org):
        return make_speaker(db, owner, gov.file(owner, org=org))

    a1 = speaker(gov.alice, gov.org)  # org A, document UNSTAMPED (predates the backfill)
    a2 = speaker(gov.bob, gov.org)  # org A, document stamped correctly
    personal = speaker(gov.alice, None)  # personal, document unstamped
    personal_misstamped = speaker(gov.alice, None)  # personal, document stamped with org A
    b1 = speaker(gov.outsider, gov.other_org)  # org B, stamped
    profile_a = make_profile(db, gov.alice, "Ann")
    profile_a.organization_id = gov.org.id
    profile_personal = make_profile(db, gov.alice, "Pia")
    all_a = make_cluster(db, gov.alice, a1, a2, label="all-in-a")  # row unstamped: legacy
    cross = make_cluster(db, gov.alice, a1, b1, label="cross-tenant")  # members in two tenants
    db.commit()

    index.add(str(a1.uuid), gov.alice.id, None)
    index.add(str(a2.uuid), gov.bob.id, gov.org.id)
    index.add(str(personal.uuid), gov.alice.id, None)
    index.add(str(personal_misstamped.uuid), gov.alice.id, gov.org.id)
    index.add(str(b1.uuid), gov.outsider.id, gov.other_org.id)
    index.add(f"profile_{profile_a.uuid}", gov.alice.id, None, document_type="profile")
    index.add(f"profile_{profile_personal.uuid}", gov.alice.id, None, document_type="profile")
    index.add(f"cluster_{all_a.uuid}", gov.alice.id, None, document_type="cluster")
    index.add(f"cluster_{cross.uuid}", gov.alice.id, None, document_type="cluster")
    speaker_os_seams["voiceprints"].update({str(a1.uuid): VOICE_A, str(b1.uuid): VOICE_B})
    return SimpleNamespace(
        a1=a1,
        a2=a2,
        personal=personal,
        personal_misstamped=personal_misstamped,
        b1=b1,
        profile_a=profile_a,
        profile_personal=profile_personal,
        all_a=all_a,
        cross=cross,
    )


def _ids(world, *names) -> set[str]:
    out: set[str] = set()
    for name in names:
        row = getattr(world, name)
        prefix = (
            "profile_"
            if name.startswith("profile")
            else "cluster_"
            if name in ("all_a", "cross")
            else ""
        )
        out.add(f"{prefix}{row.uuid}")
    return out


def _run(gov, scope):
    return purge.run_purge_pass(
        scope,
        ["voiceprints"],
        session_factory=lambda: cast("Session", _KeepOpen(gov.db)),
        reindex=lambda files: 0,
    )


def test_an_organization_purge_removes_its_unstamped_documents_and_only_its_own(
    gov, index, speaker_os_seams
):
    world = _world(gov, index, speaker_os_seams)

    result = _run(gov, purge_scope.PurgeScope("organization", organization_id=gov.org.id))

    survivors = index.ids()
    gone = _ids(world, "a1", "a2", "profile_a", "all_a")
    assert not (gone & survivors), f"not removed: {sorted(gone & survivors)}"
    assert _ids(world, "personal", "profile_personal", "cross", "b1") <= survivors
    assert str(world.personal_misstamped.uuid) not in survivors, (
        "a document carrying the organization's own stamp is the organization's, whatever its "
        "speaker row says: an organization purge also selects by the positive stamp"
    )
    assert result.errors == []


def _orphans(index, gov) -> SimpleNamespace:
    """Documents with no Postgres row: stamped for org A, org B, unstamped, and legacy-keyed."""
    import uuid

    ids = SimpleNamespace(
        speaker=str(uuid.uuid4()),
        legacy="424242",  # keyed by the pre-uuid integer speaker id
        profile=f"profile_{uuid.uuid4()}",
        cluster=f"cluster_{uuid.uuid4()}",
        other_org=str(uuid.uuid4()),
        unstamped=str(uuid.uuid4()),
    )
    index.add(ids.speaker, gov.alice.id, gov.org.id)
    index.add(ids.legacy, gov.alice.id, gov.org.id)
    index.add(ids.profile, gov.alice.id, gov.org.id, document_type="profile")
    index.add(ids.cluster, gov.alice.id, gov.org.id, document_type="cluster")
    index.add(ids.other_org, gov.outsider.id, gov.other_org.id)
    index.add(ids.unstamped, gov.alice.id, None)
    return ids


def test_an_organization_purge_removes_stamped_documents_that_have_no_row_or_a_legacy_key(
    gov, index, speaker_os_seams
):
    orphans = _orphans(index, gov)

    result = _run(gov, purge_scope.PurgeScope("organization", organization_id=gov.org.id))

    assert index.ids() == {orphans.other_org, orphans.unstamped}, (
        "every document the organization stamped goes; another organization's and one nobody "
        "stamped (whose owner cannot be told) stay"
    )
    assert result.counts()["opensearch"] == {
        "speaker_docs_deleted": 2,  # the uuid-keyed orphan and the integer-keyed legacy one
        "profile_docs_deleted": 1,
        "cluster_docs_deleted": 1,
    }
    assert result.residual().ok


def test_a_personal_or_member_purge_never_deletes_a_document_for_its_stamp(
    gov, index, speaker_os_seams
):
    orphans = _orphans(index, gov)
    before = index.ids()

    for scope in (
        purge_scope.PurgeScope("user", user_id=gov.alice.id, organization_id=None),
        purge_scope.PurgeScope("user", user_id=gov.alice.id, organization_id=gov.org.id),
        purge_scope.PurgeScope("instance_personal"),
    ):
        _run(gov, scope)

    assert index.ids() == before, (
        "a purge that is not the organization's selects by Postgres ids only: a document with no "
        f"row, stamped or not, is not reachable by it (unstamped: {orphans.unstamped})"
    )


def test_the_residual_of_an_organization_purge_sees_a_stamped_document_nothing_names(
    gov, index, speaker_os_seams
):
    from app.services.privacy.purge_residual import measure_voiceprint_residual
    from app.services.privacy.purge_voiceprints import VoiceprintTargets

    _orphans(index, gov)

    def keep_open():
        return cast("Session", _KeepOpen(gov.db))

    def measured(scope):
        return measure_voiceprint_residual(
            scope, VoiceprintTargets(), session_factory=keep_open, errors=[]
        ).counts

    org = measured(purge_scope.PurgeScope("organization", organization_id=gov.org.id))
    personal = measured(purge_scope.PurgeScope("user", user_id=gov.alice.id, organization_id=None))

    assert (org["speaker_docs"], org["profile_docs"], org["cluster_docs"]) == (2, 1, 1)
    assert (personal["speaker_docs"], personal["profile_docs"], personal["cluster_docs"]) == (
        0,
        0,
        0,
    )


def test_a_stamped_document_that_will_not_delete_leaves_the_organization_residual_above_zero(
    gov, index, speaker_os_seams
):
    orphans = _orphans(index, gov)
    real = index.delete_by_query

    def refuse_the_stamp_sweep(index_name, body, refresh=True, conflicts="proceed"):
        if "ids" not in body["query"]:
            raise ConnectionError("transient index failure")
        return real(index_name, body, refresh, conflicts)

    index.delete_by_query = refuse_the_stamp_sweep

    result = _run(gov, purge_scope.PurgeScope("organization", organization_id=gov.org.id))

    assert orphans.speaker in index.ids()
    assert not result.residual().ok
    assert result.residual().counts["speaker_docs"] == 2


def test_a_document_named_by_id_and_by_stamp_is_counted_once_in_the_residual(
    gov, index, speaker_os_seams
):
    world = _world(gov, index, speaker_os_seams)

    def refuse(index_name, body, refresh=True, conflicts="proceed"):
        raise ConnectionError("transient index failure")

    index.delete_by_query = refuse

    result = _run(gov, purge_scope.PurgeScope("organization", organization_id=gov.org.id))

    # a1 by id only (its document is unstamped), a2 by both, the stamped personal one by stamp.
    assert result.residual().counts["speaker_docs"] == 3
    assert str(world.a2.uuid) in index.ids()


def test_a_members_personal_purge_does_not_reach_an_unstamped_organization_document(
    gov, index, speaker_os_seams
):
    world = _world(gov, index, speaker_os_seams)

    result = _run(gov, purge_scope.PurgeScope("user", user_id=gov.alice.id, organization_id=None))

    survivors = index.ids()
    assert str(world.a1.uuid) in survivors, "alice's ORGANIZATION speaker's document survives"
    assert _ids(world, "a2", "b1", "profile_a", "all_a") <= survivors
    gone = _ids(world, "personal", "personal_misstamped", "profile_personal")
    assert not (gone & survivors)
    assert result.errors == []


def test_a_cluster_holding_two_tenants_is_trimmed_not_deleted(gov, index, speaker_os_seams):
    world = _world(gov, index, speaker_os_seams)
    cross_id, b1_id, a1_id = world.cross.id, world.b1.id, world.a1.id

    result = _run(gov, purge_scope.PurgeScope("organization", organization_id=gov.org.id))

    gov.db.expire_all()
    members = {
        m.speaker_id
        for m in gov.db.query(SpeakerClusterMember).filter(
            SpeakerClusterMember.cluster_id == cross_id
        )
    }
    assert members == {b1_id}, "only the in-scope member left"
    cluster = gov.db.get(SpeakerCluster, cross_id)
    assert cluster is not None and cluster.member_count == 1
    assert gov.db.get(Speaker, a1_id).cluster_id is None
    assert gov.db.get(Speaker, b1_id).cluster_id == cross_id
    centroid = speaker_os_seams["clusters"][str(world.cross.uuid)]
    assert cosine(centroid, VOICE_B) > 0.9999, "rebuilt from the member that stayed"
    assert result.counts()["postgres"]["cross_scope_clusters_trimmed"] == 1
    assert f"cluster_{world.cross.uuid}" in index.ids(), (
        "the other tenant's centroid is not deleted"
    )


def test_the_counts_are_what_the_store_reported_deleted_not_the_ids_asked_for(
    gov, index, speaker_os_seams
):
    world = _world(gov, index, speaker_os_seams)
    # Ask for more than exists: one of the scope's speakers has no document at all.
    index.docs = [d for d in index.docs if d["id"] != str(world.a2.uuid)]

    result = _run(gov, purge_scope.PurgeScope("organization", organization_id=gov.org.id))

    assert result.counts()["opensearch"] == {
        # a1 by its id and the personal speaker whose document carries the organization's stamp;
        # a2's was never indexed
        "speaker_docs_deleted": 2,
        "profile_docs_deleted": 1,
        "cluster_docs_deleted": 1,
    }


def test_a_purge_never_asks_postgres_for_not_in_a_subquery(gov, index, speaker_os_seams):
    """``NOT IN (SELECT ...)`` is a hashed SubPlan that goes quadratic past work_mem."""
    import re

    from sqlalchemy import event

    _world(gov, index, speaker_os_seams)
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = gov.db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        _run(gov, purge_scope.PurgeScope("organization", organization_id=gov.org.id))
    finally:
        event.remove(engine, "before_cursor_execute", record)

    cluster_selects = [s for s in statements if "speaker_cluster" in s and "SELECT" in s]
    assert cluster_selects, "control: the cluster selection statements were captured"
    offenders = [s for s in statements if re.search(r"NOT\s+IN\s*\(\s*SELECT", s, re.IGNORECASE)]
    assert offenders == []


def test_the_not_in_scope_test_plans_as_an_anti_join(gov, index, speaker_os_seams):
    from sqlalchemy import select
    from sqlalchemy import text

    from app.services.privacy.purge_voiceprints_queries import not_in_scope

    _world(gov, index, speaker_os_seams)
    scope = purge_scope.PurgeScope("organization", organization_id=gov.org.id)
    query = select(SpeakerClusterMember.cluster_id).where(
        not_in_scope(scope, SpeakerClusterMember.speaker_id)
    )
    compiled = query.compile(
        dialect=gov.db.get_bind().dialect, compile_kwargs={"literal_binds": True}
    )

    plan = "\n".join(r[0] for r in gov.db.execute(text(f"EXPLAIN {compiled}")))

    assert "Anti Join" in plan, plan
    assert "SubPlan" not in plan, plan


def test_not_in_scope_selects_exactly_the_members_outside_the_scope(gov, index, speaker_os_seams):
    from sqlalchemy import select

    from app.services.privacy.purge_voiceprints_queries import not_in_scope

    world = _world(gov, index, speaker_os_seams)
    scope = purge_scope.PurgeScope("organization", organization_id=gov.org.id)

    outside = {
        int(r[0])
        for r in gov.db.execute(
            select(SpeakerClusterMember.speaker_id).where(
                SpeakerClusterMember.cluster_id == world.cross.id,
                not_in_scope(scope, SpeakerClusterMember.speaker_id),
            )
        )
    }

    assert outside == {world.b1.id}, "org B's speaker is outside org A; org A's own a1 is inside"


def _promoted_cluster_of_one_machine_named_member(gov, owner, member_owner):
    """A promoted cluster ``owner`` has, whose only member is ``member_owner``'s voiceprint-named speaker."""
    from app.models.speaker import SpeakerCluster as Cluster

    speaker = make_speaker(
        gov.db,
        member_owner,
        gov.file(member_owner, org=gov.org),
        display_name="Zed",
        verified=True,
        identity_source="voiceprint",
    )
    profile = make_profile(gov.db, owner, "Zed")
    profile.organization_id = gov.org.id
    cluster = make_cluster(gov.db, owner, speaker, promoted_to=profile.id, label="zed")
    cluster = gov.db.get(Cluster, cluster.id)
    cluster.organization_id = gov.org.id
    gov.db.commit()
    return speaker, cluster


@pytest.mark.parametrize(
    ("who_owns_the_cluster", "row_survives"), [("bob", True), ("alice", False)]
)
def test_a_members_purge_deletes_an_emptied_promoted_cluster_only_if_it_is_theirs(
    gov, index, speaker_os_seams, who_owns_the_cluster, row_survives
):
    owner = getattr(gov, who_owns_the_cluster)
    _, cluster = _promoted_cluster_of_one_machine_named_member(gov, owner, gov.alice)
    cluster_id, cluster_uuid = cluster.id, str(cluster.uuid)
    index.add(f"cluster_{cluster_uuid}", owner.id, gov.org.id, document_type="cluster")

    result = _run(
        gov, purge_scope.PurgeScope("user", user_id=gov.alice.id, organization_id=gov.org.id)
    )

    gov.db.expire_all()
    assert (gov.db.get(SpeakerCluster, cluster_id) is not None) is row_survives
    assert f"cluster_{cluster_uuid}" not in index.ids(), "the centroid averaged the purged voice"
    assert result.counts()["postgres"]["promoted_clusters_deleted"] == (0 if row_survives else 1)
    assert result.residual().ok


def test_a_second_pass_over_a_purged_scope_deletes_nothing_and_stays_clean(
    gov, index, speaker_os_seams
):
    _world(gov, index, speaker_os_seams)
    scope = purge_scope.PurgeScope("organization", organization_id=gov.org.id)
    _run(gov, scope)

    again = _run(gov, scope)

    assert again.counts()["opensearch"] == {
        "speaker_docs_deleted": 0,
        "profile_docs_deleted": 0,
        "cluster_docs_deleted": 0,
    }
    assert again.residual().ok


# --- the personal-scope kNN gate ----------------------------------------------------------


def _personal_hits(index, user_id, **clause_args) -> set[str]:
    """Documents a personal-scope voiceprint search for ``user_id`` would be allowed to match."""
    from app.services.opensearch_service.speaker_tenancy import _speaker_org_filter_clauses

    query = {
        "bool": {
            "filter": [
                {"term": {"user_id": user_id}},
                *_speaker_org_filter_clauses(None, **clause_args),
            ]
        }
    }
    return {d["id"] for d in index.docs if index._matches(d, query)}


def test_a_personal_search_does_not_match_an_unstamped_organization_files_voiceprint(
    gov, index, monkeypatch
):
    from app.models.media import MediaFile
    from app.services.opensearch_service import speaker_tenancy

    org_file = gov.file(gov.alice, org=gov.org)
    personal_file = gov.file(gov.alice, org=None)
    index.add("org-file-doc-unstamped", gov.alice.id, None, media_file_id=org_file.id)
    index.add("personal-file-doc", gov.alice.id, None, media_file_id=personal_file.id)
    index.add("org-file-doc-stamped", gov.alice.id, gov.org.id, media_file_id=org_file.id)
    monkeypatch.setattr(
        speaker_tenancy,
        "_org_file_ids_of",
        lambda user_ids: [
            int(r[0])
            for r in gov.db.query(MediaFile.id).filter(
                MediaFile.user_id.in_(list(user_ids)), MediaFile.organization_id.isnot(None)
            )
        ],
    )

    without = _personal_hits(index, gov.alice.id)
    with_gate = _personal_hits(index, gov.alice.id, user_ids=[gov.alice.id])

    assert "org-file-doc-unstamped" in without, "control: the stamp alone lets it through"
    assert with_gate == {"personal-file-doc"}


def test_the_personal_gate_fails_closed_when_the_organization_files_cannot_be_listed(
    gov, index, monkeypatch
):
    from app.services.opensearch_service import speaker_tenancy

    index.add("personal-file-doc", gov.alice.id, None, media_file_id=gov.file(gov.alice, None).id)
    monkeypatch.setattr(speaker_tenancy, "_org_file_ids_of", lambda user_ids: None)

    assert _personal_hits(index, gov.alice.id, user_ids=[gov.alice.id]) == set()


def _filters_of(search_body: dict) -> str:
    """The filter clauses a recorded kNN request carried, as text to look for a clause in."""
    import json

    return search_body if isinstance(search_body, str) else json.dumps(search_body)


@pytest.fixture
def recording_cluster(monkeypatch):
    """A recording search client plus a patched organization-file listing."""
    from unittest.mock import MagicMock

    from app.services.opensearch_service import client as os_client
    from app.services.opensearch_service import matching
    from app.services.opensearch_service import speaker_tenancy

    client = MagicMock(name="opensearch")
    client.search.return_value = {"hits": {"hits": []}}
    client.msearch.return_value = {"responses": [{"hits": {"hits": []}}]}
    monkeypatch.setattr(os_client, "opensearch_client", client)
    monkeypatch.setattr("app.services.opensearch_service.opensearch_client", client)
    monkeypatch.setattr(matching, "ensure_indices_exist", lambda: None)
    monkeypatch.setattr(matching, "query_embedding_dimension_mismatch", lambda *a: False)
    monkeypatch.setattr(speaker_tenancy, "_org_file_ids_of", lambda user_ids: [901, 902])
    return client


def test_every_personal_speaker_search_carries_the_organization_file_exclusion(
    recording_cluster, monkeypatch, db_session, normal_user
):
    """The gate is only worth anything if each speaker kNN read passes the owners to it."""
    from app.services.opensearch_service import matching
    from app.services.speaker_matching.speaker_matching_service import SpeakerMatchingService
    from app.services.speakers import similarity_service

    embedding = [0.1, 0.2, 0.3, 0.4]
    matching.find_matching_speaker(embedding, normal_user.id, organization_id=None)
    matching.msearch_speaker_similarities(
        [{"speaker_uuid": "u", "embedding": embedding}], normal_user.id, organization_id=None
    )
    similarity_service.SimilarityService.opensearch_similarity_search(
        embedding, normal_user.id, organization_id=None
    )
    import numpy as np

    built = SpeakerMatchingService(db_session)._build_speaker_match_query(
        np.array(embedding), normal_user.id, 5, None
    )

    bodies = [c.kwargs["body"] for c in recording_cluster.search.call_args_list]
    bodies += [c.kwargs["body"] for c in recording_cluster.msearch.call_args_list]
    bodies.append(built)
    assert len(bodies) == 4
    for body in bodies:
        assert '"media_file_id": [901, 902]' in _filters_of(body), body


def _explain(gov, stmt) -> dict:
    """The root plan node of ``EXPLAIN (FORMAT JSON)`` for ``stmt``."""
    import json

    from sqlalchemy import text

    compiled = stmt.compile(
        dialect=gov.db.get_bind().dialect, compile_kwargs={"literal_binds": True}
    )
    raw = gov.db.execute(text(f"EXPLAIN (FORMAT JSON) {compiled}")).scalar_one()
    document: list[dict] = json.loads(raw) if isinstance(raw, str) else raw
    root: dict = document[0]["Plan"]
    return root


def _has_subplan(node: dict) -> bool:
    """True if any node is a per-row SubPlan (PostgreSQL docs 14.1.1: it re-runs per outer row).

    An InitPlan runs once, so it is not the regression this guards.
    """
    if node.get("Parent Relationship") == "SubPlan":
        return True
    return any(_has_subplan(child) for child in node.get("Plans", []))


_JOIN_NODES = {"Nested Loop", "Hash Join", "Merge Join"}


def _sublink_became_a_join(node: dict) -> bool:
    """True if a join node sits under the ModifyTable: the ANY sublink was pulled up into a join.

    Which strategy wins (semi, unique-ified inner, hash, nested loop) is a cost choice that
    follows table statistics, so only "a join" is asserted (subselect.c
    convert_ANY_sublink_to_join; joinpath.c JOIN_UNIQUE_OUTER/INNER).
    """
    if node.get("Node Type") in _JOIN_NODES:
        return True
    return any(_sublink_became_a_join(child) for child in node.get("Plans", []))


def _scan(rel: str, relationship: str = "Outer") -> dict:
    return {"Node Type": "Index Scan", "Relation Name": rel, "Parent Relationship": relationship}


_UNIQUE_JOIN_PLAN = {
    "Node Type": "ModifyTable",
    "Plans": [
        {
            "Node Type": "Nested Loop",
            "Plans": [
                {
                    "Node Type": "Unique",
                    "Parent Relationship": "Outer",
                    "Plans": [_scan("speaker_match")],
                },
                _scan("speaker_match", "Inner"),
            ],
        }
    ],
}
_OR_SUBPLAN_PLAN = {
    "Node Type": "ModifyTable",
    "Plans": [
        {
            "Node Type": "Seq Scan",
            "Plans": [
                {"Node Type": "Index Scan", "Parent Relationship": "SubPlan"},
            ],
        }
    ],
}


def test_plan_helpers_accept_a_join_and_reject_a_subplan():
    """Must-fire cases for the structural assertions, with no database."""
    assert not _has_subplan(_UNIQUE_JOIN_PLAN)
    assert _sublink_became_a_join(_UNIQUE_JOIN_PLAN)
    assert _has_subplan(_OR_SUBPLAN_PLAN)
    assert not _sublink_became_a_join(_OR_SUBPLAN_PLAN)


def test_cross_scope_match_delete_plans_without_a_subplan(gov, index, speaker_os_seams):
    """The either-side speaker_match delete is a UNION under a join, not an OR of subqueries.

    The control is the OLD shape written inline: it must plan WITH a SubPlan, otherwise the
    assertion on the new shape could not tell the two apart.
    """
    from sqlalchemy import delete
    from sqlalchemy import or_

    from app.models.speaker import SpeakerMatch
    from app.services.privacy.purge_voiceprints_queries import matches_touching
    from app.services.privacy.purge_voiceprints_queries import scope_speaker_ids

    _world(gov, index, speaker_os_seams)
    scope = purge_scope.PurgeScope("organization", organization_id=gov.org.id)
    in_scope = scope_speaker_ids(scope)

    old_shape = delete(SpeakerMatch).where(
        or_(SpeakerMatch.speaker1_id.in_(in_scope), SpeakerMatch.speaker2_id.in_(in_scope))
    )
    assert _has_subplan(_explain(gov, old_shape)), "control: the OR shape must plan a SubPlan"

    plan = _explain(
        gov, delete(SpeakerMatch).where(SpeakerMatch.id.in_(matches_touching(in_scope)))
    )
    assert not _has_subplan(plan), plan
    assert _sublink_became_a_join(plan), plan
