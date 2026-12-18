"""The voiceprint half of a privacy purge: relational rows, then the OpenSearch documents (#1280).

Everything here is scoped by what POSTGRES says belongs to the purged scope, never by a document's
own tenant stamp. A speaker's tenant is its FILE's (:meth:`PurgeScope.speaker_filters`); a
profile's is its row's; a cluster's is its MEMBERS'. OpenSearch documents are then selected by the
ids of those rows (speaker uuids, ``profile_<uuid>``, ``cluster_<uuid>``). A document written
before the tenant backfill carries no stamp: deleting by stamp misses it in an organization purge
and reaches it from a member's personal one.

What is deleted, and what is only reverted
-------------------------------------------
* A name and link a voiceprint wrote (``speaker.identity_source = 'voiceprint'``) revert to an
  unnamed, unlinked, unverified speaker. A link a voiceprint added to a person's own name
  (``'voiceprint_link'``) is removed, with the voice suggestion and confidence of the match
  that added it; the name and ``verified`` stay. A ``human`` or NULL
  identity is never touched. Machine-identified speakers leave promoted clusters (a cluster left
  empty is deleted).
* Voiceprint suggestions, with their confidence and detail, also on a speaker a person verified
  (its name, ``verified`` flag, profile link and identity record are left as they are);
  ``speaker_match`` rows with EITHER side in scope (a
  row joining an in-scope speaker to the same person's speaker in another scope is deleted too:
  it is voice-derived data of the purged scope, and counted separately); unpromoted clusters
  whose members are all in scope (a cluster that also holds another scope's speakers only loses
  the in-scope ones and has its centroid rebuilt from the rest); profile embedding counters.
* The speaker, profile and cluster-centroid documents of those ids, in every speaker index. An
  ORGANIZATION purge also deletes the documents carrying that organization's stamp
  (:func:`org_stamp_clause`): an orphan document Postgres has no row for, or one keyed by the
  pre-uuid integer speaker id, is the organization's all the same. A personal or user purge is
  id-scoped only: a document with no stamp is never reached by it.

Another tenant's rows, profiles and documents are never touched.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING
from typing import Any
from typing import cast

from app.services.privacy import purge_pending
from app.services.privacy import purge_voiceprints_queries as q

# Re-exported until ``purge_residual`` imports it from the queries module itself.
from app.services.privacy.purge_voiceprints_queries import matches_touching as matches_touching
from app.services.speakers.speaker_identity_history import forget_voiceprint_events

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from app.services.privacy.purge_scope import PurgeScope

#: Ids per ``IN (...)`` list in :mod:`app.services.privacy.purge`; this module binds one array.
_CHUNK = 5000


@dataclass
class VoiceprintTargets:
    """What the relational half selected, for the OpenSearch half and the verification.

    Attributes:
        speaker_uuids: Every in-scope speaker (their voiceprint documents go).
        profile_uuids: Every in-scope profile (their embedding documents go).
        cluster_uuids: Clusters whose centroid document goes: the ones deleted, and promoted
            clusters belonging to an in-scope profile.
        rebuild_cluster_uuids: Clusters that also hold another scope's speakers (or a promoted
            cluster of another scope's profile): their centroid is rebuilt from the rest.
        rebuild_owner_ids: Owners of those clusters.
        recompute_profile_ids: Profiles a ``files`` scope's speakers were linked to, captured
            BEFORE the relational purge: their embedding is recomputed from the speakers they
            have left once the purged speakers' documents are gone. Never deleted. A tenant-wide
            scope adds the profiles that still hold a voiceprint of a held or quarantined file.
        keeps_protected: The scope left a held or quarantined file's voiceprints in place, so the
            stamp- and match-all-based document sweeps (which cannot tell them apart) are skipped.
    """

    speaker_uuids: list[str] = field(default_factory=list)
    profile_uuids: list[str] = field(default_factory=list)
    cluster_uuids: list[str] = field(default_factory=list)
    rebuild_cluster_uuids: list[str] = field(default_factory=list)
    rebuild_owner_ids: list[int] = field(default_factory=list)
    recompute_profile_ids: list[int] = field(default_factory=list)
    keeps_protected: bool = False

    def doc_ids(self) -> dict[str, list[str]]:
        """OpenSearch ``_id`` values by kind: ``speaker`` / ``profile`` / ``cluster``."""
        return {
            "speaker": list(self.speaker_uuids),
            "profile": [f"profile_{u}" for u in self.profile_uuids],
            "cluster": [f"cluster_{u}" for u in self.cluster_uuids],
        }


@dataclass
class PostgresPurge:
    """Result of :func:`purge_voiceprints_postgres`."""

    counts: dict[str, int]
    #: Speakers whose label or status may have changed (status refresh + reindex).
    cleared: list[int]
    targets: VoiceprintTargets


def _rowcount(db: Session, statement: Any) -> int:
    return int(cast("CursorResult[Any]", db.execute(statement)).rowcount or 0)


def org_stamp_clause(
    scope: PurgeScope, kind: str, *, keeps_protected: bool = False
) -> dict[str, Any] | None:
    """Documents of ``kind`` carrying the purged organization's own stamp, or ``None``.

    Only an ORGANIZATION scope has one: a positive match on ``organization_id`` is the
    organization's data whether or not Postgres still has the row. It is never used for a
    personal or user scope, where an absent stamp means "personal" and a stamp-based delete
    would reach a document it must not.

    Args:
        scope: The purge scope.
        kind: ``speaker`` / ``profile`` / ``cluster`` (the ``document_type`` of the document;
            a speaker document has none).
        keeps_protected: The purge left a held or quarantined file's voiceprints, which this
            stamp would also match: no sweep, ids only (orphans wait for the next purge).
    """
    if scope.kind != "organization" or keeps_protected:
        return None
    stamp = {"term": {"organization_id": scope.organization_id}}
    if kind == "speaker":
        return {
            "bool": {
                "filter": [stamp],
                "must_not": [{"terms": {"document_type": ["profile", "cluster"]}}],
            }
        }
    return {"bool": {"filter": [stamp, {"term": {"document_type": kind}}]}}


def _revert_machine_identities(
    db: Session, scope: PurgeScope
) -> tuple[list[int], list[int], int, int, int, int]:
    """Steps 1 and 2: revert voiceprint-made identities, unlink voiceprint-made links.

    The record of how each identity came to be (time, person, detail: it names the profile or
    speaker the voice matched) and of the voice suggestion that went with it is cleared in the
    same statement, so no purge leaves a description of a name it removed.

    Returns:
        ``(reverted_ids, unlinked_ids, suggestions_cleared_with_them, links_removed,
        provenance_cleared, suggestion_details_cleared)``. ``links_removed`` counts only links
        that still pointed at a profile: a deleted profile already set the speaker's
        ``profile_id`` NULL (``ON DELETE SET NULL``), leaving a marker with no link to remove.
        ``provenance_cleared`` counts rows that actually held an identity time, person or
        detail; ``suggestion_details_cleared`` rows that held a suggestion detail.
    """
    with_suggestion, provenance_cleared, suggestion_details_cleared, links_removed = (
        q.machine_identity_counts(db, scope)
    )
    reverted = q.revert_voiceprint_identities(db, scope)
    unlinked = q.unlink_voiceprint_links(db, scope)
    return (
        reverted,
        unlinked,
        with_suggestion,
        links_removed,
        provenance_cleared,
        suggestion_details_cleared,
    )


def _remove_from_promoted_clusters(
    db: Session, speaker_ids: list[int]
) -> tuple[int, list[tuple[int, str, int, int | None]]]:
    """Step 3: machine-identified speakers leave promoted clusters.

    Deletes their membership rows, clears ``speaker.cluster_id`` where it points at a promoted
    cluster, recounts the touched clusters and deletes those left empty.

    Returns:
        ``(membership_rows_removed, touched)`` where ``touched`` lists every promoted cluster
        that lost a member as ``(id, uuid, member_count_now, promoted_profile_id)``; the empty
        ones are already deleted.
    """
    touched_ids = q.promoted_clusters_of_speakers(db, speaker_ids)
    member_cluster_ids = q.delete_promoted_memberships(db, speaker_ids)
    touched_ids.update(member_cluster_ids)
    q.unlink_speakers_from_promoted_clusters(db, speaker_ids)
    q.recount_clusters(db, touched_ids)
    return len(member_cluster_ids), q.cluster_summaries(db, touched_ids)


def _purge_clusters(
    db: Session, scope: PurgeScope, counts: dict[str, int], targets: VoiceprintTargets
) -> None:
    """Step: unpromoted clusters by their MEMBERS (not their stamp), promoted by their profile.

    A cluster whose members are all in scope (or that has none and is stamped to the scope) is
    deleted with its centroid. A cluster that also holds speakers of another scope loses only the
    in-scope members; its centroid is rebuilt from the rest.
    """
    candidates = q.unpromoted_cluster_candidates(db, scope)
    mixed = q.clusters_with_outside_speakers(db, scope, candidates)
    whole = candidates - mixed

    targets.cluster_uuids.extend(q.cluster_uuids(db, whole))
    counts["cluster_members_deleted"] += q.delete_cluster_members(db, whole)
    counts["speakers_unclustered"] += q.unlink_speakers_from_clusters(db, whole)
    counts["clusters_deleted"] += q.delete_clusters(db, whole)

    counts["cluster_members_deleted"] += q.delete_in_scope_members(db, scope, mixed)
    counts["speakers_unclustered"] += q.unlink_in_scope_speakers(db, scope, mixed)
    q.recount_clusters(db, mixed)
    for cluster_uuid, owner_id in q.cluster_uuids_and_owners(db, mixed):
        targets.rebuild_cluster_uuids.append(cluster_uuid)
        targets.rebuild_owner_ids.append(owner_id)
    counts["cross_scope_clusters_trimmed"] += len(mixed)


def purge_voiceprints_postgres(
    db: Session, scope: PurgeScope, *, pending_task_id: str | None = None
) -> PostgresPurge:
    """The relational half of a voiceprint purge. Commits.

    Args:
        db: The session; committed once at the end.
        scope: Whose data.
        pending_task_id: The purge's task id. Its centroid ids are recorded in
            ``privacy_purge_pending`` in the same commit that deletes the cluster rows
            (:mod:`app.services.privacy.purge_pending`), so no crash can lose them. ``None``
            records nothing (a caller that deletes and measures in one call, with no later pass).

    Returns:
        The counts (keys of the audit event's ``postgres`` group), the speakers whose status and
        label need refreshing (see :func:`app.services.privacy.purge.refresh_cleared_speakers`),
        and the ids the OpenSearch half and the verification need.
    """
    counts: dict[str, int] = dict.fromkeys(
        (
            "speaker_identities_reverted",
            "speaker_links_removed",
            "suggestions_cleared",
            "identity_provenance_cleared",
            "suggestion_details_cleared",
            "speaker_matches_deleted",
            "cross_scope_matches",
            "speakers_unclustered",
            "cluster_members_deleted",
            "clusters_deleted",
            "cross_scope_clusters_trimmed",
            "promoted_cluster_members_removed",
            "promoted_clusters_deleted",
            "profiles_reset",
            "files_skipped_held",
            "files_skipped_quarantined",
            "profiles_retained",
            "identity_history_events_deleted",
            "upgrade_reviews_voided",
        ),
        0,
    )
    from app.services.privacy.purge_file_guard import scope_protection

    protection = scope_protection(db, scope)
    counts.update(protection.counts())
    targets = VoiceprintTargets(keeps_protected=protection.any)
    targets.speaker_uuids = q.speaker_uuids_in_scope(db, scope)
    profile_rows = q.profile_ids_and_uuids_in_scope(db, scope)
    targets.profile_uuids = [u for _id, u in profile_rows]
    if scope.kind == "profile":
        # A deleted profile has no row left to name its document; the scope carries the uuid.
        targets.profile_uuids = sorted({*targets.profile_uuids, *scope.profile_uuids})
    scope_profile_ids = [i for i, _uuid in profile_rows]
    files_scope = scope.kind == "files"
    speaker_scoped = scope.kind in ("files", "profile")
    if protection.profiles_retained:
        # Not in ``scope_profile_ids`` (sql_filters), so neither reset nor deleted: the profile
        # keeps a protected file's voice, and its embedding is recomputed from what it has.
        targets.recompute_profile_ids = q.profile_ids_keeping_protected_voice(db, scope)
    if files_scope:
        targets.recompute_profile_ids = q.profile_ids_linked_to_scope_speakers(db, scope)

    (
        reverted,
        unlinked,
        suggestions_with_them,
        links_removed,
        provenance_cleared,
        details_with_them,
    ) = _revert_machine_identities(db, scope)
    counts["speaker_identities_reverted"] = len(reverted)
    counts["speaker_links_removed"] = links_removed
    counts["suggestions_cleared"] = suggestions_with_them
    counts["identity_provenance_cleared"] = provenance_cleared
    counts["suggestion_details_cleared"] = details_with_them
    machine_ids = reverted + unlinked

    # A files scope deletes EVERY in-scope voiceprint, a person-linked speaker's too, so every
    # in-scope speaker leaves the promoted clusters whose centroid averaged it in (its profile
    # link stays; the profile's embedding is recomputed without it).
    leaving = q.speaker_ids_in_scope(db, scope) if speaker_scoped else machine_ids
    removed, touched = _remove_from_promoted_clusters(db, leaving)
    counts["promoted_cluster_members_removed"] = removed

    owned_profiles = set(scope_profile_ids)
    emptied = [t for t in touched if t[2] == 0]
    emptied_owner = q.cluster_owner_ids(db, [t[0] for t in emptied])
    deletable: list[int] = []
    for cluster_id, cluster_uuid, _count, _profile in emptied:
        # The centroid averaged the voices this purge removed, so it always goes. The row goes
        # too unless a person's own purge reaches a cluster another member owns: that row is
        # theirs, and an empty one is harmless (they re-cluster, or delete it).
        targets.cluster_uuids.append(cluster_uuid)
        if scope.kind == "user" and emptied_owner.get(cluster_id) != scope.user_id:
            continue
        deletable.append(cluster_id)
    counts["promoted_clusters_deleted"] += q.delete_clusters(db, deletable)
    for _id, cluster_uuid, count, profile_id in touched:
        if count > 0 and profile_id not in owned_profiles:
            # Another scope's promoted cluster that lost an in-scope machine member.
            targets.rebuild_cluster_uuids.append(cluster_uuid)
    # Promoted clusters of an in-scope profile: their centroid is an average of the voiceprints
    # this purge deletes, so it goes too (the cluster and its human members stay).
    targets.cluster_uuids.extend(q.cluster_uuids_promoted_to(db, scope_profile_ids))

    _purge_clusters(db, scope, counts, targets)

    counts["speaker_matches_deleted"] = q.delete_matches_inside_scope(db, scope)
    counts["cross_scope_matches"] = q.delete_matches_touching_scope(db, scope)
    counts["profiles_reset"] = q.reset_profile_embedding_counters(db, scope)

    # Every voiceprint suggestion left, whoever verified the speaker: a verified speaker's NAME
    # is the person's and is not touched (only the four suggestion columns go), but the
    # suggestion, its confidence and its detail are a voice comparison.
    counts["suggestion_details_cleared"] += q.count_remaining_suggestion_details(db, scope)
    cleared_suggestions = q.clear_remaining_suggestions(db, scope, already_recorded=machine_ids)
    counts["suggestions_cleared"] += len(cleared_suggestions)
    # What a voiceprint wrote is also gone from the speakers' history (#1336).
    counts["identity_history_events_deleted"] = forget_voiceprint_events(
        db, q.scope_speaker_ids(scope)
    )
    # An open voiceprint-upgrade review must not re-create a purged voice (its re-embed checks
    # that the review is still open), so the purge closes them in the same commit.
    from app.services.voiceprint_upgrade import repository as upgrade_repo

    counts["upgrade_reviews_voided"] = upgrade_repo.void_open_reviews_of_speakers(
        db, q.scope_speaker_ids(scope)
    )
    if pending_task_id is not None:
        purge_pending.record(db, pending_task_id, scope, targets.cluster_uuids)
    db.commit()
    cleared = sorted(set(machine_ids) | set(cleared_suggestions))
    targets.cluster_uuids = list(dict.fromkeys(targets.cluster_uuids))
    targets.rebuild_cluster_uuids = list(dict.fromkeys(targets.rebuild_cluster_uuids))
    targets.rebuild_owner_ids = sorted(set(targets.rebuild_owner_ids))
    return PostgresPurge(counts=counts, cleared=cleared, targets=targets)


def rebuild_trimmed_clusters(db: Session, targets: VoiceprintTargets) -> list[dict[str, Any]]:
    """Rebuild (or erase) the centroids of clusters that also hold another scope's speakers.

    Runs after the relational commit, through the one cluster-refresh implementation the
    speaker delete uses (:func:`speaker_cleanup.reconcile_speaker_impact`). Never raises.

    Returns:
        ``{"stage", "error"}`` per centroid that may still carry the purged voices.
    """
    from app.services.speakers.speaker_cleanup import SpeakerImpact
    from app.services.speakers.speaker_cleanup import reconcile_speaker_impact

    if not targets.rebuild_cluster_uuids:
        return []
    owners = q.owners_of_cluster_uuids(db, targets.rebuild_cluster_uuids)
    return reconcile_speaker_impact(
        db,
        SpeakerImpact(owner_ids=owners, cluster_uuids=set(targets.rebuild_cluster_uuids)),
    )


def _stamp(scope: PurgeScope, targets: VoiceprintTargets, kind: str) -> dict[str, Any] | None:
    return org_stamp_clause(scope, kind, keeps_protected=targets.keeps_protected)


def purge_voiceprint_docs(
    scope: PurgeScope, targets: VoiceprintTargets, errors: list[dict[str, Any]]
) -> dict[str, int]:
    """Delete the scope's speaker, profile and cluster-centroid documents. Holds no session.

    Returns:
        ``{"speaker_docs_deleted", "profile_docs_deleted", "cluster_docs_deleted"}``: what
        OpenSearch reports as deleted, never the number of ids asked for.
    """
    from app.services.privacy.gdpr_voiceprint_erasure import delete_speaker_docs_by_ids
    from app.services.privacy.gdpr_voiceprint_erasure import delete_speaker_docs_by_query

    if scope.kind == "instance_all" and not targets.keeps_protected:
        # Everything: no ids to enumerate, and orphan documents with no Postgres row go too.
        # Split by kind so each is counted on its own.
        profile = delete_speaker_docs_by_query(
            {"query": {"bool": {"filter": [{"term": {"document_type": "profile"}}]}}},
            errors=errors,
            label="the whole instance (profiles)",
        )
        cluster = delete_speaker_docs_by_query(
            {"query": {"bool": {"filter": [{"term": {"document_type": "cluster"}}]}}},
            errors=errors,
            label="the whole instance (clusters)",
        )
        speaker = delete_speaker_docs_by_query(
            {"query": {"match_all": {}}}, errors=errors, label="the whole instance (speakers)"
        )
        return {
            "speaker_docs_deleted": speaker,
            "profile_docs_deleted": profile,
            "cluster_docs_deleted": cluster,
        }
    ids = targets.doc_ids()
    label = f"scope {scope.kind}"
    return {
        "speaker_docs_deleted": delete_speaker_docs_by_ids(
            ids["speaker"], also=_stamp(scope, targets, "speaker"), errors=errors, label=label
        ),
        "profile_docs_deleted": delete_speaker_docs_by_ids(
            ids["profile"], also=_stamp(scope, targets, "profile"), errors=errors, label=label
        ),
        "cluster_docs_deleted": delete_speaker_docs_by_ids(
            ids["cluster"], also=_stamp(scope, targets, "cluster"), errors=errors, label=label
        ),
    }
