"""Which voiceprints a live session may be matched against (plan section 11.3).

Python decides and the engine never does (MP 6.5): the scope is derived from the session row
the live token names, never from anything the caller sends, so an engine that asks with one
user's token can only ever receive that user's scope. The request's profile uuids can only
*narrow* it; a uuid outside the scope is answered ``not_visible``, never served.

The scope is the batch matcher's: ``PermissionService.get_matchable_profile_ids`` in the
session's tenant (own profiles, profiles shared through a collection, minus the ones an owner's
privacy policy withholds from sharing), minus a profile without a usable voiceprint (see
``profile_scope_queries.profiles_with_voiceprint``, which applies the profile consent clause again:
the matcher's answer and the scope query cannot disagree). Live is never wider than batch (D17).

Vectors are read from the speaker index by id (``mget``) in slices of
:data:`~app.services.opensearch_service.profile_reads.MGET_BATCH` and sent as little-endian
float32, L2-normalised, so the engine's cosine is a dot product. Nothing here converts to or
from the OpenSearch score space: a vector is not a score.
"""

from __future__ import annotations

import hashlib
import itertools
import logging
import uuid as uuid_pkg
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import TYPE_CHECKING

import numpy as np

from app.core.embedding_models import SPEAKER_EMBEDDING_DIMENSION
from app.core.embedding_models import SPEAKER_EMBEDDING_MODEL
from app.models.live_session import CONTROL_STATES
from app.services.access.permission_service import PermissionService
from app.services.live import claims_policy
from app.services.live import profile_scope_queries as queries
from app.services.live import session_queries as q
from app.services.live.tokens import LiveTokenError
from app.services.live.voiceprint_events import hmac_of
from app.services.opensearch_service import speaker_space
from app.services.opensearch_service.profile_reads import MGET_BATCH
from app.services.opensearch_service.profile_reads import get_profile_embeddings_batch
from app.services.privacy.profile_consent_gate import profile_consent_required

if TYPE_CHECKING:
    from collections.abc import Collection
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

    from app.services.live.tokens import LiveTokenClaims

logger = logging.getLogger(__name__)

#: Vector math of the rows sent: the stored vectors, as 32-bit floats.
MATH = "fp32"
#: ``scope_version`` is 16 bytes (the proto's contract).
VERSION_BYTES = 16
#: Below this a vector has no direction and cannot be normalised.
MIN_NORM = 1e-6
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)


class ProfileScopeUnavailableError(Exception):
    """The voiceprint index cannot be described right now (model revision unknown)."""


@dataclass(frozen=True)
class ModelPin:
    """The model every vector in the scope comes from."""

    embedding_model: str
    model_revision: str
    math: str


@dataclass(frozen=True)
class ProfileScope:
    """The profiles one session may be matched against, with the keys engines index them by."""

    #: Opaque; ``<owner>:<org>`` with ``-`` for a personal scope, equal for sessions of one owner
    #: scope. ``owner`` and ``org`` are the values ``voiceprint_changes`` events carry.
    scope_key: str
    profiles: tuple[queries.ProfileRef, ...]


@dataclass(frozen=True)
class CentroidRow:
    """One voiceprint as sent: public id, row version, 256 little-endian L2-normalised f32."""

    profile_uuid: bytes
    version: int
    vector: bytes


@dataclass(frozen=True)
class CentroidChunk:
    """One message of ``GetProfileCentroids`` before the transport adds the scope metadata."""

    rows: tuple[CentroidRow, ...]
    not_visible: tuple[bytes, ...]
    last: bool


def owner_key(claims: LiveTokenClaims) -> str:
    """The owner's HMAC: the token's ``fk`` claim, which ``voiceprint_changes`` events carry too."""
    return claims.fk


def org_key(org_uuid: str) -> str:
    """The HMAC of an organisation uuid under the deployment secret (events carry the same).

    Raises:
        ProfileScopeUnavailableError: No internal secret is configured.
    """
    key = hmac_of(org_uuid)
    if key is None:
        raise ProfileScopeUnavailableError("no internal secret is configured")
    return key


def model_pin() -> ModelPin:
    """The embedding model of the index; read before a database session is opened.

    Raises:
        ProfileScopeUnavailableError: The index records no model revision.
    """
    revision = speaker_space.expected_revision()
    if revision is None:
        raise ProfileScopeUnavailableError("the speaker index names no model revision")
    return ModelPin(SPEAKER_EMBEDDING_MODEL.embedding_model, revision, MATH)


def row_version(embedded_at: datetime) -> int:
    """A profile's row version: microseconds since the epoch of its last voiceprint rebuild."""
    return (embedded_at - _EPOCH) // _MICROSECOND


def scope_for(db: Session, claims: LiveTokenClaims) -> ProfileScope | None:
    """The scope of the session ``claims`` names, or ``None`` when voiceprints are not allowed.

    The user, tenant and file come from the session row, which the caller found through the
    signed token; the token's ``vp`` claim and a fresh policy read must both allow voiceprints
    (the policy may have changed since the token was minted; it only ever restricts).

    Raises:
        LiveTokenError: The session is no longer one the engine may talk about.
    """
    row = q.get_session_by_uuid_in_states(db, claims.sid, CONTROL_STATES)
    if row is None:
        raise LiveTokenError("live session vanished")
    if not claims.vp or not claims_policy.voiceprints_claim(db, int(row.media_file_id)):
        return None
    ids = PermissionService.get_matchable_profile_ids(
        db, int(row.user_id), organization_id=row.organization_id
    )
    profiles = tuple(
        queries.profiles_with_voiceprint(
            db, ids, consent_required=profile_consent_required(db, row.organization_id)
        )
    )
    org = org_key(claims.org) if claims.org else None
    return ProfileScope(f"{owner_key(claims)}:{org or '-'}", profiles)


def scope_version(scope: ProfileScope, pin: ModelPin) -> bytes:
    """16 bytes that change when the profile set, any row version or the model changes.

    An order-independent digest (the rows are sorted by id) of ``(uuid, version)`` and the model
    revision; engines compare it for equality only.
    """
    digest = hashlib.blake2b(digest_size=VERSION_BYTES)
    digest.update(f"{pin.embedding_model}@{pin.model_revision}/{pin.math}".encode())
    for ref in scope.profiles:
        digest.update(f"|{ref.uuid}:{row_version(ref.embedded_at)}".encode())
    return digest.digest()


def unit_vector_bytes(vector: Collection[float]) -> bytes | None:
    """``vector`` L2-normalised as little-endian float32, or ``None`` if it cannot be sent.

    A vector of the wrong length, with a non-finite component or with no direction is dropped:
    a corrupt document must not become a row that matches everything.
    """
    arr = np.asarray(vector, dtype=np.float64)
    if arr.shape != (SPEAKER_EMBEDDING_DIMENSION,) or not np.isfinite(arr).all():
        return None
    norm = float(np.linalg.norm(arr))
    if norm < MIN_NORM:
        return None
    return (arr / norm).astype("<f4").tobytes()


def iter_centroids(
    scope: ProfileScope, only: Collection[uuid_pkg.UUID] | None = None
) -> Iterator[CentroidChunk]:
    """The scope's voiceprints in chunks, then one last chunk naming what is not visible.

    Args:
        scope: What the session may match against.
        only: Narrow the answer to these profiles; ``None`` is the whole scope. A uuid outside
            the scope, or one whose vector is gone, is reported ``not_visible`` (so the engine
            tombstones it) and never served.

    Raises:
        OpenSearchUnavailableError: The index could not be read.
    """
    by_uuid = {ref.uuid: ref for ref in scope.profiles}
    if only is None:
        wanted = list(scope.profiles)
        hidden: list[uuid_pkg.UUID] = []
    else:
        asked = sorted(set(only))
        wanted = [by_uuid[u] for u in asked if u in by_uuid]
        hidden = [u for u in asked if u not in by_uuid]
    skipped = 0
    for batch in itertools.batched(wanted, MGET_BATCH):
        vectors = get_profile_embeddings_batch(str(ref.uuid) for ref in batch)
        rows: list[CentroidRow] = []
        for ref in batch:
            raw = vectors.get(str(ref.uuid))
            packed = unit_vector_bytes(raw) if raw is not None else None
            if packed is None:
                skipped += 1
                if only is not None:
                    hidden.append(ref.uuid)
                continue
            rows.append(CentroidRow(ref.uuid.bytes, row_version(ref.embedded_at), packed))
        if rows:
            yield CentroidChunk(tuple(rows), (), last=False)
    if skipped:
        logger.warning("%d scoped profiles had no usable vector and were not sent", skipped)
    yield CentroidChunk((), tuple(u.bytes for u in hidden), last=True)
