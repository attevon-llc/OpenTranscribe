"""Cluster centroid recompute and speaker embedding lookup."""

import logging
from collections.abc import Sequence
from types import SimpleNamespace
from typing import TYPE_CHECKING
from typing import Any

import numpy as np
from sqlalchemy.orm import joinedload

from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.models.speaker import SpeakerClusterMember
from app.services.opensearch_service.client import OpenSearchUnavailableError
from app.services.privacy.policy import declined_file_ids

if TYPE_CHECKING:
    from app.services.clustering.speaker_clustering_service import SpeakerClusteringService

logger = logging.getLogger(__name__)


class CentroidRecomputeError(RuntimeError):
    """A strict centroid recompute could not replace the stored centroid."""


def cluster_geometry_scores(arr: np.ndarray | None, centroid: np.ndarray) -> tuple[float, float]:
    """Return a cluster's ``(quality_score, min_similarity)`` from its member voiceprints.

    ``quality_score`` is the mean cosine similarity of the members to the centroid, the same
    metric shown per member in the UI, so the cluster score agrees with the member scores.
    ``min_similarity`` is the tightest pairwise cosine similarity (the worst-case pair). A
    cluster with fewer than two members scores 1.0 on both.

    Args:
        arr: Member embeddings, one row per member, or None when there are none.
        centroid: The L2-normalized cluster centroid.

    Returns:
        ``(quality_score, min_similarity)``.
    """
    if arr is None or len(arr) < 2:
        return 1.0, 1.0
    normed = arr / np.linalg.norm(arr, axis=1, keepdims=True).clip(1e-8)
    sim_matrix = normed @ normed.T
    iu = np.triu_indices(len(arr), k=1)
    return float(np.mean(normed @ centroid)), float(np.min(sim_matrix[iu]))


def _detached_members(members: Sequence[SpeakerClusterMember]) -> list[Any]:
    """Plain copies of the members and their speakers, safe to read after a commit expires the rows."""
    return [
        SimpleNamespace(
            confidence=m.confidence,
            speaker=(
                SimpleNamespace(
                    id=int(m.speaker.id),
                    uuid=m.speaker.uuid,
                    media_file_id=m.speaker.media_file_id,
                    profile_id=m.speaker.profile_id,
                )
                if m.speaker
                else None
            ),
        )
        for m in members
    ]


def _apply_scores(
    cluster: SpeakerCluster,
    quality_score: float,
    min_similarity: float,
    best_speaker_id: int | None,
) -> None:
    cluster.quality_score = quality_score
    cluster.min_similarity = min_similarity
    if best_speaker_id:
        cluster.representative_speaker_id = best_speaker_id


def update_cluster_centroid(
    self: "SpeakerClusteringService",
    cluster: SpeakerCluster,
    user_id: int,
    refresh: str | bool = "wait_for",
    strict: bool = False,
    release_transaction: bool = False,
) -> None:
    """Recalculate and store the cluster centroid embedding.

    Args:
        cluster: The cluster whose centroid is rebuilt from its current members.
        user_id: Owner, written onto the centroid document.
        refresh: OpenSearch refresh policy for the centroid write.
        strict: Raise :class:`CentroidRecomputeError` instead of leaving the stored
            centroid untouched when it cannot be rebuilt (no member voiceprint, a
            zero vector, or a failed write). Erasure needs this: a swallowed failure
            leaves the OLD centroid, which still averages in a deleted voiceprint.
        release_transaction: Commit after the Postgres reads so the OpenSearch reads and
            the centroid write run with no transaction open (a held one queues every
            ``ALTER TABLE`` and pins the vacuum horizon). That commits whatever the
            caller had pending, so only a caller whose pending changes are already final
            may ask for it. The cluster's score columns are then written by the caller's
            own next commit, through a fresh short transaction.
    """
    members: Sequence[Any] = (
        self.db.query(SpeakerClusterMember)
        .options(joinedload(SpeakerClusterMember.speaker))
        .filter(SpeakerClusterMember.cluster_id == cluster.id)
        .all()
    )
    cluster_uuid = str(cluster.uuid)
    cluster_label = cluster.label
    cluster_org_id = int(cluster.organization_id) if cluster.organization_id is not None else None
    excluded_files = None
    if release_transaction:
        # ORM rows expire on commit and a later attribute read would reopen the
        # transaction, so the middle phase works on plain stand-ins.
        excluded_files = declined_file_ids(
            self.db, (m.speaker.media_file_id for m in members if m.speaker)
        )
        members = _detached_members(members)
        self.db.commit()

    try:
        embeddings, valid_members, best_speaker_id = _member_voiceprints(
            self, members, excluded_files
        )
    except OpenSearchUnavailableError as e:
        # A centroid rebuilt from the members that happened to answer is a different
        # voice; leave the stored one as it is.
        logger.warning("Centroid for cluster %s not rebuilt: %s", cluster_uuid, e)
        if strict:
            raise CentroidRecomputeError(str(e)) from e
        return

    if not embeddings:
        if strict:
            raise CentroidRecomputeError(f"cluster {cluster_uuid} has no member voiceprint")
        return

    # Weighted mean centroid: verified/profile-linked speakers get 2x weight
    arr = np.array(embeddings, dtype=np.float32)
    weights = np.array(
        [2.0 if m.speaker and m.speaker.profile_id else 1.0 for m in valid_members],
        dtype=np.float32,
    )
    centroid = np.average(arr, axis=0, weights=weights)
    norm = np.linalg.norm(centroid)
    if norm > 1e-8:
        centroid = centroid / norm
    else:
        logger.warning(
            "Zero-vector centroid for cluster %s — skipping OpenSearch storage",
            cluster_uuid,
        )
        if strict:
            raise CentroidRecomputeError(f"cluster {cluster_uuid} centroid is a zero vector")
        return

    quality_score, min_similarity = cluster_geometry_scores(arr, centroid)
    scores = (quality_score, min_similarity, best_speaker_id)
    if not release_transaction:
        _apply_scores(cluster, *scores)

    # Store in OpenSearch
    try:
        from app.services.opensearch_service import store_cluster_embedding

        stored = store_cluster_embedding(
            cluster_uuid=str(cluster.uuid),
            user_id=user_id,
            embedding=centroid.tolist(),
            label=cluster_label,
            refresh=refresh,
            organization_id=cluster_org_id,
        )
    except Exception as e:
        logger.warning("Could not update cluster centroid in OpenSearch: %s", e)
        if strict:
            raise CentroidRecomputeError(str(e)) from e
    else:
        if strict and not stored:
            raise CentroidRecomputeError(
                f"OpenSearch refused the centroid write for cluster {cluster_uuid}"
            )

    if release_transaction:
        # The short write phase. The stored document was built from the members read
        # above, so these scores describe exactly that document.
        _apply_scores(cluster, *scores)


def _member_voiceprints(
    self: "SpeakerClusteringService",
    members: Sequence[Any],
    excluded_files: set[int] | None = None,
) -> tuple[list[list[float]], list[SpeakerClusterMember], int | None]:
    """The members that have a voiceprint, their vectors, and the most confident one's id.

    Raises:
        OpenSearchUnavailableError: A member's voiceprint could not be read.
    """
    embeddings: list[list[float]] = []
    valid_members: list[SpeakerClusterMember] = []
    best_quality = -1.0
    best_speaker_id = None
    # Per-file consent (#1356): a voice from an opted-out file never enters the centroid.
    if excluded_files is None:
        excluded_files = declined_file_ids(
            self.db, (m.speaker.media_file_id for m in members if m.speaker)
        )
    for m in members:
        speaker = m.speaker
        if not speaker or speaker.media_file_id in excluded_files:
            continue
        emb = self._get_speaker_embedding(speaker)
        if emb is not None:
            embeddings.append(emb)
            valid_members.append(m)
            quality = float(m.confidence) if m.confidence else 0.0
            if quality > best_quality:
                best_quality = quality
                best_speaker_id = int(speaker.id)
    return embeddings, valid_members, best_speaker_id


def get_speaker_embedding(self: "SpeakerClusteringService", speaker: Speaker) -> list[float] | None:
    """Get embedding for a speaker from the active index; None only when it has none.

    Raises:
        OpenSearchUnavailableError: The index could not answer. Every caller acts on
            None (skips the speaker, or rebuilds a centroid without it), so an outage
            must not read as "no voiceprint".
    """
    from app.services.opensearch_service import get_speaker_embedding as opensearch_embedding

    return opensearch_embedding(str(speaker.uuid), strict=True)
