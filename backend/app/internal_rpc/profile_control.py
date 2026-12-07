"""``GetProfileCentroids`` and ``ValidateIndexVersion``: request checks and wire messages.

Pure translation between the proto messages and ``services/live/profile_scope``; no I/O, so the
servicer stays a thin shell that authenticates, runs the work on its pool and maps statuses.

Statuses (the engine's contract, ``internal_rpc/CLAUDE.md``):

* ``PERMISSION_DENIED``: the token is not one this API serves (as for every call).
* ``FAILED_PRECONDITION``: voiceprints are not allowed for this session. Not a revocation: the
  engine runs the session without identity. ``ValidateIndexVersion`` answers the same fact in
  ``voiceprints_allowed`` so a loaded index can be dropped at once.
* ``INVALID_ARGUMENT``: a requested profile id is not 16 bytes, or too many are requested.
* ``UNAVAILABLE``: the speaker index cannot be read right now; retry.
"""

from __future__ import annotations

import uuid as uuid_pkg
from typing import TYPE_CHECKING

from app.engine_client._gen import engine_pb2 as pb
from app.services.live.bands import LiveBandValues
from app.services.live.profile_scope import CentroidChunk
from app.services.live.profile_scope import ModelPin
from app.services.live.profile_scope import ProfileScope
from app.services.live.profile_scope import scope_version

if TYPE_CHECKING:
    from collections.abc import Iterable

#: Most profiles one request may name; a larger set is asked for as the whole scope.
MAX_REQUESTED_PROFILES = 5000
#: A profile uuid on the wire is this many bytes.
UUID_BYTES = 16


class InvalidProfileRequestError(ValueError):
    """The request names profiles in a form this service refuses (``INVALID_ARGUMENT``)."""


def parse_profile_uuids(raw: Iterable[bytes]) -> frozenset[uuid_pkg.UUID] | None:
    """The requested profiles; ``None`` (an empty list) asks for the whole scope.

    Raises:
        InvalidProfileRequestError: An id is not 16 bytes, or more than
            :data:`MAX_REQUESTED_PROFILES` are named.
    """
    ids = list(raw)
    if not ids:
        return None
    if len(ids) > MAX_REQUESTED_PROFILES:
        raise InvalidProfileRequestError(f"at most {MAX_REQUESTED_PROFILES} profiles per request")
    try:
        return frozenset(uuid_pkg.UUID(bytes=bytes(b)) for b in ids)
    except ValueError as exc:
        raise InvalidProfileRequestError(f"a profile id is not {UUID_BYTES} bytes") from exc


def bands_message(bands: LiveBandValues) -> pb.LiveBands:
    """The proto form of the bands."""
    return pb.LiveBands(
        high=bands.high,
        medium=bands.medium,
        margin=bands.margin,
        hysteresis=bands.hysteresis,
        hold_ticks=bands.hold_ticks,
        min_evidence_s=bands.min_evidence_s,
    )


def centroid_message(
    chunk: CentroidChunk,
    *,
    scope: ProfileScope,
    version: bytes,
    pin: ModelPin,
    bands: LiveBandValues | None,
) -> pb.GetProfileCentroidsResponse:
    """One streamed message: the scope metadata, the bands on the first, then the chunk."""
    message = pb.GetProfileCentroidsResponse(
        scope_key=scope.scope_key,
        scope_version=version,
        embedding_model=pin.embedding_model,
        model_revision=pin.model_revision,
        math=pin.math,
        rows=[
            pb.ProfileRow(profile_uuid=r.profile_uuid, version=r.version, vector_f32le=r.vector)
            for r in chunk.rows
        ],
        not_visible=list(chunk.not_visible),
        last=chunk.last,
    )
    if bands is not None:
        message.bands.CopyFrom(bands_message(bands))
    return message


def voiceprints_denied_reply() -> pb.ValidateIndexVersionResponse:
    """Voiceprints are no longer allowed: nothing is current and the index must be dropped."""
    return pb.ValidateIndexVersionResponse(current=False, voiceprints_allowed=False)


def index_reply(
    scope: ProfileScope, pin: ModelPin, loaded_version: bytes
) -> pb.ValidateIndexVersionResponse:
    """Whether the engine's index still equals the scope (voiceprints are allowed)."""
    return pb.ValidateIndexVersionResponse(
        current=scope_version(scope, pin) == bytes(loaded_version), voiceprints_allowed=True
    )
