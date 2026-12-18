"""Phase 2 of a re-cluster: embeddings, tenant partitions, and the engine's complete linkage."""

import logging
from collections import defaultdict
from collections.abc import Callable
from typing import TYPE_CHECKING
from typing import Any
from typing import NamedTuple

from app.engine_client.cluster import cluster_rows
from app.engine_client.embed import Priority
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.services.clustering.recluster_groups import Groups
from app.services.privacy.policy import declined_file_ids

if TYPE_CHECKING:
    from app.services.clustering.speaker_clustering_service import SpeakerClusteringService

logger = logging.getLogger(__name__)

Report = Callable[[int, int, str, float], None]


#: gRPC deadline of one partition's ``Cluster`` call. The engine's pair pass over 15 000
#: voiceprints takes seconds; this bounds a stuck engine, not a large library.
CLUSTER_DEADLINE_S = 600.0


def compute_similarity_groups(
    self: "SpeakerClusteringService",
    emb_rows: list[list[float]],
    ordered_ids: list[int],
    threshold: float,
    report: Any,
) -> dict[int, list[int]]:
    """Complete-linkage groups of one tenant partition, cut at ``threshold`` (RAW cosine).

    The engine computes them (``Embed.Cluster``, the flat clusters of scipy's
    ``linkage(method="complete")`` + ``fcluster(t=1 - threshold)`` that this function ran in
    v0.7.0). Called once per tenant partition by ``batch_recluster``, so the engine never sees
    two tenants' voiceprints in one call. The returned groups map labels to speaker ids and
    include singletons (filtered by the caller); a zero or non-finite vector is its own group.
    """
    n = len(emb_rows)
    if n < 2:
        return {}
    logger.info("Phase 2: clustering %d speakers in the engine (dim=%d)", n, len(emb_rows[0]))
    report(4, 5, "Clustering voiceprints...", 0.4)
    result = cluster_rows(
        emb_rows,
        min_raw_cosine=threshold,
        priority=Priority.BACKFILL,
        deadline_s=CLUSTER_DEADLINE_S,
    )
    if result.invalid_rows:
        logger.warning("Phase 2: %d voiceprints were zero or not finite", len(result.invalid_rows))
    report(4, 5, "Clustering voiceprints...", 0.75)
    groups: dict[int, list[int]] = defaultdict(list)
    for speaker_id, label in zip(ordered_ids, result.labels, strict=True):
        groups[label].append(speaker_id)
    return dict(groups)


# ----------------------------------------------------------------------
# Step 3 (Phase 2): complete-linkage clusters from the engine
#
# a) Query unlabeled speaker UUIDs from DB
# b) Fetch embeddings from OpenSearch
# c) Partition per tenant scope (the speaker's file org)
# d) Per partition: one engine Cluster call - see compute_similarity_groups
# ----------------------------------------------------------------------


class Unlabeled(NamedTuple):
    """The unlabeled speakers' aligned ids and embeddings, and the embedding cache."""

    ordered_ids: list[int]
    emb_rows: list[list[float]]
    emb_cache: dict[int, list[float]]
    total: int


def load_unlabeled_embeddings(
    self: "SpeakerClusteringService",
    user_id: int,
    off_scopes: set[int | None],
    threshold: float,
) -> Unlabeled:
    """Load the embeddings of speakers that have no profile label yet."""
    from app.services.opensearch_service import iter_speaker_embeddings

    unlabeled_query = self.db.query(Speaker.id, Speaker.uuid).filter(
        Speaker.user_id == user_id,
        Speaker.profile_id.is_(None),
    )
    if off_scopes:
        unlabeled_query = unlabeled_query.join(
            MediaFile, MediaFile.id == Speaker.media_file_id
        ).filter(self._scope_not_in(MediaFile.organization_id, off_scopes))
    _unlabeled_all = unlabeled_query.add_columns(Speaker.media_file_id).all()
    _declined_unlabeled = declined_file_ids(self.db, {r.media_file_id for r in _unlabeled_all})
    unlabeled_rows = [r for r in _unlabeled_all if r.media_file_id not in _declined_unlabeled]
    unlabeled_uuid_to_id: dict[str, int] = {str(r.uuid): int(r.id) for r in unlabeled_rows}
    unlabeled_uuids = list(unlabeled_uuid_to_id.keys())
    total_unlabeled = len(unlabeled_uuids)

    logger.info(
        "Phase 2: %d unlabeled speakers for user %d (threshold=%.2f)",
        total_unlabeled,
        user_id,
        threshold,
    )

    # Collect embeddings into aligned index arrays
    ordered_ids: list[int] = []
    emb_rows: list[list[float]] = []

    for batch in iter_speaker_embeddings(user_id, speaker_uuids=unlabeled_uuids, batch_size=500):
        for item in batch:
            sid = unlabeled_uuid_to_id.get(item["speaker_uuid"])
            if sid is not None:
                ordered_ids.append(sid)
                emb_rows.append(item["embedding"])

    # Embedding cache: speaker_id -> embedding (reused across phases).
    # Cache embeddings so centroid computation skips OpenSearch
    emb_cache: dict[int, list[float]] = {}
    for i, sid in enumerate(ordered_ids):
        emb_cache[sid] = emb_rows[i]

    # Validate embedding dimensions are consistent
    if emb_rows:
        expected_dim = len(emb_rows[0])
        valid_indices = [i for i, e in enumerate(emb_rows) if len(e) == expected_dim]
        if len(valid_indices) < len(emb_rows):
            skipped = len(emb_rows) - len(valid_indices)
            logger.warning(
                "Skipped %d embeddings with mismatched dimensions (expected %d)",
                skipped,
                expected_dim,
            )
            emb_rows = [emb_rows[i] for i in valid_indices]
            ordered_ids = [ordered_ids[i] for i in valid_indices]
    return Unlabeled(ordered_ids, emb_rows, emb_cache, total_unlabeled)


def ahc_groups_per_tenant(
    self: "SpeakerClusteringService",
    unlabeled: Unlabeled,
    threshold: float,
    report: Report,
) -> tuple[Groups, dict[tuple[int, int], int | None]]:
    """AHC groups of the unlabeled speakers, built PER tenant scope.

    The similarity graph is built per tenant scope (the speaker's FILE org, None =
    personal) so a member's org and personal speakers are never AHC-linked into one
    cluster. Community edition: every file org is NULL -> a single personal partition ->
    identical grouping to the unpartitioned code.
    """
    ordered_ids, emb_rows = unlabeled.ordered_ids, unlabeled.emb_rows
    org_by_speaker: dict[int, int | None] = {}
    if ordered_ids:
        for sid, org in (
            self.db.query(Speaker.id, MediaFile.organization_id)
            .join(MediaFile, MediaFile.id == Speaker.media_file_id)
            .filter(Speaker.id.in_(ordered_ids))
            .all()
        ):
            org_by_speaker[int(sid)] = int(org) if org is not None else None

    partitions: dict[int | None, tuple[list[int], list[list[float]]]] = {}
    for sid, emb_row in zip(ordered_ids, emb_rows, strict=True):
        p_ids, p_rows = partitions.setdefault(org_by_speaker.get(sid), ([], []))
        p_ids.append(sid)
        p_rows.append(emb_row)

    # Groups keyed by (partition index, AHC label); group_org carries
    # each group's tenant scope through to cluster creation.
    groups: Groups = {}
    group_org: dict[tuple[int, int], int | None] = {}
    for p_idx, (scope_org, (p_ids, p_rows)) in enumerate(partitions.items()):
        if len(p_ids) < 2:
            continue
        p_groups = self._compute_similarity_groups(p_rows, p_ids, threshold, report)
        for lbl, g_member_ids in p_groups.items():
            groups[(p_idx, lbl)] = g_member_ids
            group_org[(p_idx, lbl)] = scope_org
        logger.info(
            "Phase 2 AHC (%s): %d groups (>= 2 members: %d) from %d speakers",
            f"org {scope_org}" if scope_org is not None else "personal",
            len(p_groups),
            sum(1 for g in p_groups.values() if len(g) >= 2),
            len(p_ids),
        )
    return groups, group_org
