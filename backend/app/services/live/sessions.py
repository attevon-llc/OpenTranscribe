"""The lifecycle of a live session, up to the moment the browser holds a token (plan section 3.1).

``create_session`` runs the gates in the plan's order; the order matters because each later
step costs more and none may happen for a refused request:

1. ``live.enabled`` (:func:`require_enabled`, called by the API layer).
2. The legal processing gate (``legal/processing_gate``): the same acceptance a file upload
   needs. It is the API layer's step (``api/endpoints/live.py``), because the gate reaches
   ``app.tasks`` and a service may not import it (import-linter, "Application layers import
   downward only"); ``create_session`` is only called after it.
3. The per-user cap (``live.max_sessions_per_user``), under a row lock on the user.
4. The engine pick from ``AdminService.Capacity`` (a free slot, an offered kind).
5. The rows: the file, its consent stamp, collections, the session.
6. The privacy claims (``vp``, ``idp``, ``txt``), decided on the file row just written, because
   the file layer of the privacy decision reads that row. Privacy never refuses; it restricts.
7. The token.

A service token never reaches here: the routes declare no scope, and routes are closed to
service tokens by default (``auth/notes/service-tokens.md``).

The caller commits.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from typing import TYPE_CHECKING

import app.core.constants.live as live_constants
from app.engine_client.http_auth import EngineSecretError
from app.engine_client.http_auth import engine_secret
from app.engine_client.request_builder import fairness_key
from app.schemas.live import LiveSessionCreate
from app.schemas.live import LiveSessionCreated
from app.schemas.live import LiveTokenResponse
from app.services.files.upload_prepare_queries import add_file_to_collections
from app.services.live import claims_policy
from app.services.live import engine_pick
from app.services.live import session_queries as q
from app.services.live.engine_pick import LiveCapacity
from app.services.live.errors import LiveDisabledError
from app.services.live.errors import NoFreeSlotError
from app.services.live.errors import SessionCapError
from app.services.live.errors import SessionNotFoundError
from app.services.live.errors import SessionStateError
from app.services.live.tokens import MAX_LIFETIME_S
from app.services.live.tokens import LiveTokenClaims
from app.services.live.tokens import LiveTokenError
from app.services.live.tokens import mint_live_token
from app.services.privacy.file_consent import stamp_new_file
from app.services.system.system_settings_service import get_setting
from app.services.system.system_settings_service import get_setting_bool
from app.services.system.system_settings_service import get_setting_int

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.models.live_session import LiveSession
    from app.models.user import User

WS_PATH_TEMPLATE = "/engine/{engine_id}/v1/live"
SUBPROTOCOL = "ot-live.v1"


def require_enabled(db: Session) -> None:
    """Refuse unless ``live.enabled``.

    Raises:
        LiveDisabledError: Live transcription is turned off.
    """
    if not get_setting_bool(
        db, live_constants.LIVE_ENABLED_KEY, live_constants.DEFAULT_LIVE_ENABLED
    ):
        raise LiveDisabledError("Live transcription is turned off on this server.")


def _fairness_hex(user_uuid: str) -> str:
    try:
        secret = engine_secret()
    except EngineSecretError as exc:
        raise NoFreeSlotError("The transcription engine is not available.") from exc
    if secret is None:
        raise NoFreeSlotError("The transcription engine is not available.")
    return fairness_key(secret, user_uuid).hex()


def _issue_token(
    db: Session,
    user: User,
    row: LiveSession,
    file_uuid: uuid_pkg.UUID,
    capacity: LiveCapacity,
) -> tuple[LiveTokenClaims, str]:
    """Decide the policy claims, then sign. ``exp - iat`` is the 60 s maximum."""
    voiceprints = claims_policy.voiceprints_claim(db, int(row.media_file_id))
    whisper_model, parakeet_model = claims_policy.chosen_model_claims(db, int(user.id))
    org_uuid = q.organization_uuid_of(db, row.organization_id) if row.organization_id else None
    now = int(datetime.now(UTC).timestamp())
    claims = LiveTokenClaims(
        sub=str(user.uuid),
        sid=str(row.uuid),
        fid=str(file_uuid),
        eng=str(row.engine_id),
        org=str(org_uuid) if org_uuid is not None else None,
        jti=str(uuid_pkg.uuid4()),
        iat=now,
        nbf=now,
        exp=now + MAX_LIFETIME_S,
        lang=str(row.language),
        engs=capacity.offered,
        max_s=claims_policy.max_duration_s(db, int(user.id)),
        vp=voiceprints,
        idp=claims_policy.identity_display_claim(db, voiceprints=voiceprints),
        txt=claims_policy.captions_claim(db, int(user.id), row.organization_id),
        fk=_fairness_hex(str(user.uuid)),
        wm=whisper_model,
        pm=parakeet_model,
    )
    try:
        return claims, mint_live_token(claims)
    except LiveTokenError as exc:
        raise NoFreeSlotError("Live transcription is not configured on this server.") from exc


def create_session(
    db: Session, user: User, organization_id: int | None, request: LiveSessionCreate
) -> LiveSessionCreated:
    """Start a session: the per-user cap, engine slot check, rows, token.

    The caller has passed :func:`require_enabled` and the legal gate.

    Raises:
        SessionCapError: The user is at ``live.max_sessions_per_user``.
        NoFreeSlotError: No engine has a free slot.
        EngineNotOfferedError: The requested engine is not offered.
    """
    q.lock_user_for_session_creation(db, int(user.id))
    cap = get_setting_int(
        db,
        live_constants.LIVE_MAX_SESSIONS_PER_USER_KEY,
        live_constants.DEFAULT_LIVE_MAX_SESSIONS_PER_USER,
    )
    if q.count_unfinished_sessions(db, int(user.id)) >= cap:
        raise SessionCapError("You already have a live session open.")

    default = get_setting(
        db, live_constants.LIVE_DEFAULT_ENGINE_KEY, live_constants.DEFAULT_LIVE_DEFAULT_ENGINE
    )
    capacity, resolved = engine_pick.place(
        request.engine,
        default or "auto",
        request.language,
        claims_policy.offline_fallbacks(db, int(user.id)),
    )

    title = request.title or f"Live recording {datetime.now(UTC):%Y-%m-%d %H:%M}"
    media_file = q.create_live_file(
        db, user_id=int(user.id), organization_id=organization_id, title=title
    )
    stamp_new_file(
        db,
        media_file,
        None if request.voiceprint_consent == "unset" else request.voiceprint_consent,
        int(user.id),
    )
    add_file_to_collections(db, int(media_file.id), int(user.id), request.collection_uuids)
    row = q.create_session(
        db,
        media_file_id=int(media_file.id),
        user_id=int(user.id),
        organization_id=organization_id,
        engine_id=capacity.engine_id,
        language=request.language,
        engine_requested=request.engine,
        engine_resolved=resolved,
    )
    claims, token = _issue_token(db, user, row, media_file.uuid, capacity)
    return LiveSessionCreated.model_validate(
        {
            "session_uuid": row.uuid,
            "file_uuid": media_file.uuid,
            "ws_url": WS_PATH_TEMPLATE.format(engine_id=capacity.engine_id),
            "subprotocol": SUBPROTOCOL,
            "token": token,
            "token_expires_at": datetime.fromtimestamp(claims.exp, UTC),
            "engine_id": capacity.engine_id,
            "engines_available": list(capacity.offered),
            "identity_display": claims.idp,
            "captions": claims.txt,
            "max_duration_s": claims.max_s,
        }
    )


def remint_token(db: Session, user: User, session_uuid: str) -> LiveTokenResponse:
    """A fresh token for a session still ``minted`` (the first one expired unused).

    Raises:
        SessionNotFoundError: Not the caller's session.
        SessionStateError: The session is no longer ``minted``, or its engine restarted or left.
    """
    row = q.get_owned_session(db, int(user.id), session_uuid)
    if row is None:
        raise SessionNotFoundError("Live session not found.")
    if row.state != "minted":
        raise SessionStateError("A new token can only be issued for a session that has not opened.")
    capacity = engine_pick.capacity_of(str(row.engine_id))
    if capacity is None:
        raise SessionStateError("The engine of this session restarted. Start a new session.")
    claims, token = _issue_token(
        db, user, row, q.file_uuid_of(db, int(row.media_file_id)), capacity
    )
    return LiveTokenResponse(token=token, token_expires_at=datetime.fromtimestamp(claims.exp, UTC))


def mark_open(db: Session, session_uuid: uuid_pkg.UUID) -> bool:
    """The engine's heartbeat: ``minted -> open`` the first time, then a touch."""
    return q.mark_open(db, session_uuid, datetime.now(UTC))


def mark_ending(db: Session, session_uuid: uuid_pkg.UUID, reason: str) -> bool:
    """``minted | open -> ending``. Idempotent: a second call returns ``False``."""
    return q.mark_ending(db, session_uuid, reason)
