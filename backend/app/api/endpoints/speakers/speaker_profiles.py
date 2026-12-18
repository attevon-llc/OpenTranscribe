import logging
import uuid
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import status
from kombu.exceptions import KombuError
from sqlalchemy import ColumnExpressionArgument
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.deps_context import refuse_under_support_grant
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.auth.lifecycle_gates import _get_client_info
from app.api.endpoints.speakers import speaker_profiles_attributes
from app.api.endpoints.speakers import speaker_profiles_collections
from app.api.endpoints.speakers import speaker_profiles_matching
from app.api.error_handlers import ErrorHandler
from app.api.hold_refusal import refuse_if_frozen
from app.core.exceptions import DomainError
from app.core.exceptions import StorageError
from app.db.base import get_db
from app.models.speaker import SpeakerCollection
from app.models.speaker import SpeakerProfile
from app.models.user import User
from app.schemas.profile_privacy import ProfileDeleteAccepted
from app.services.access.permission_service import PermissionService
from app.services.access.permission_service import org_scope_pred
from app.services.access.platform_bypass import PlatformBypass
from app.services.access.request_context import RequestContext
from app.services.access.uuid_helpers import _resource_in_tenant_scope
from app.services.access.uuid_helpers import require_profile_in_scope
from app.services.access.uuid_helpers import require_resource_owner
from app.services.files.file_availability import unavailable_list_exempt
from app.services.privacy import profile_access_log
from app.services.privacy import profile_lifecycle
from app.services.privacy.policy_admin import PurgeNotQueuedError
from app.services.privacy.redact_view import derived_profile_genders
from app.services.speaker_matching.speaker_matching_service import SpeakerMatchingService
from app.services.speakers import speaker_lookup_queries
from app.services.speakers.speaker_profile_activity import touch_profile_interaction
from app.services.speakers.speaker_profile_queries import list_profiles
from app.services.speakers.speaker_profile_queries import media_file_ids_linked_to
from app.services.speakers.speaker_profile_queries import profile_ids_owned_by
from app.services.speakers.speaker_profile_queries import profile_media_instance_counts
from app.services.speakers.speaker_profile_queries import users_with_ids
from app.services.speakers.speaker_profile_rename import apply_profile_name_to_speakers
from app.services.speakers.speaker_profile_rename import held_member_count

logger = logging.getLogger(__name__)

router = APIRouter()


def _owner_names_for_shared(
    db: Session, profiles: list[SpeakerProfile], current_user_id: int
) -> dict[int, str]:
    """Display names of the other users who own any of ``profiles`` (shared-profile labels)."""
    owner_user_ids = {int(p.user_id) for p in profiles if int(p.user_id) != current_user_id}
    owner_names: dict[int, str] = {}
    if owner_user_ids:
        for owner in users_with_ids(db, owner_user_ids):
            owner_names[owner.id] = owner.full_name or owner.email or f"User {owner.id}"
    return owner_names


def _profile_avatar_url(profile: SpeakerProfile, bypass: PlatformBypass) -> str | None:
    """Presigned avatar URL for ``profile``, or ``None`` when absent or unavailable."""
    from app.services.storage.minio_service import get_file_url

    avatar_url = None
    if profile.avatar_path:
        try:
            avatar_url = get_file_url(profile.avatar_path, expires=bypass.presign_ttl(3600))
        except StorageError:
            logger.exception(f"Failed to get avatar URL for profile {profile.uuid}")
    return avatar_url


def _profile_list_entry(
    profile: SpeakerProfile,
    *,
    instance_count: int,
    media_count: int,
    predicted_gender: str | None,
    avatar_url: str | None,
    is_shared: bool,
    owner_name: str | None,
) -> dict[str, Any]:
    """One row of the profile list response."""
    return {
        "uuid": str(profile.uuid),
        "name": profile.name,
        "description": profile.description,
        "created_at": profile.created_at.isoformat() if profile.created_at else None,
        "updated_at": profile.updated_at.isoformat() if profile.updated_at else None,
        "instance_count": instance_count,
        "media_count": media_count,
        # A CONFIRMED gender wins over the derived majority (#543).
        #
        # `SpeakerProfile.predicted_gender` had exactly one writer
        # (`confirm_profile_gender`) and ZERO readers, so confirming a
        # gender persisted a column nothing ever looked at. On a profile
        # WITH members it appeared to work only because that same call
        # also bulk-sets every member, which moved the derived majority;
        # on a member-less profile the write was invisible everywhere and
        # the UI toggle could never light up.
        #
        # Behaviour-preserving for every profile that has ever been
        # confirmed: the confirm writes both, so the column and the
        # majority already agree (verified on live data). A profile that
        # was never confirmed has NULL here and still reports the derived
        # value — byte-identical to before.
        "predicted_gender": predicted_gender,
        "avatar_url": avatar_url,
        "is_shared": is_shared,
        "owner_name": owner_name,
        # ``needs_sample`` once the voiceprint upgrade left no member voice to average: the
        # card asks for a new recording (``vocab.VoiceState``).
        "voice_state": profile.voice_state,
    }


@router.get("/profiles", response_model=list[dict[str, Any]])
def list_speaker_profiles(
    request: Request,
    collection_uuid: str | None = Query(None, description="Filter by collection UUID"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> list[dict[str, Any]]:
    """List the caller's speaker profiles in the active tenant, including shared ones."""
    try:
        # A caller who sees all in scope gets every profile of the tenant; regular users
        # see own + shared
        sees_all = ctx.bypass.sees_all_in_scope
        scope_pred: ColumnExpressionArgument[bool] | None
        if sees_all:
            scope_pred = org_scope_pred(SpeakerProfile.organization_id, ctx.org_id)
            owned_ids: set[int] = set()  # Will compute below for is_shared flag
        else:
            accessible = PermissionService.get_accessible_profile_ids_with_source(
                db, current_user.id, organization_id=ctx.org_id
            )
            if not accessible:
                return []
            accessible_ids = [pid for pid, _ in accessible]
            owned_ids = {pid for pid, is_own in accessible if is_own}
            scope_pred = SpeakerProfile.id.in_(accessible_ids)

        collection_id: int | None = None
        if collection_uuid:
            # Filter by collection - convert UUID to ID
            from app.services.access.uuid_helpers import get_by_uuid

            collection = get_by_uuid(db, SpeakerCollection, collection_uuid)
            if not _resource_in_tenant_scope(collection, ctx.org_id):
                raise HTTPException(status_code=404, detail="SpeakerCollection not found")
            require_resource_owner(
                collection,
                current_user,
                forbidden_detail="Not authorized to access this collection",
            )
            collection_id = collection.id

        profiles = list_profiles(db, scope_pred, collection_id=collection_id)

        # For a see-all caller, compute owned_ids to mark is_shared correctly
        if sees_all:
            owned_ids = profile_ids_owned_by(db, current_user.id)

        owner_names = _owner_names_for_shared(db, profiles, current_user.id)
        profile_ids = [p.id for p in profiles]

        counts_by_profile = profile_media_instance_counts(
            db, profile_ids, include_quarantined=unavailable_list_exempt(ctx.bypass)
        )

        # Most common gender per profile, as the privacy policy allows it (#1280): this is
        # the DERIVED gender, a majority vote over the member speakers. A profile whose
        # owner scope has gender inference off is voted on by CONFIRMED genders only. It is
        # the fallback, not the answer: a gender the user explicitly CONFIRMED on the
        # profile wins (see `predicted_gender` below, issue #543).
        gender_by_profile = derived_profile_genders(db, profiles)

        result = []
        for profile in profiles:
            # created_at/updated_at are nullable: a server_default fills a column only for
            # an INSERT that omits it, so a raw-SQL insert, a backfill or an explicit UPDATE
            # leaves NULL on a persisted row. These are plain dict fields, so an unknown
            # timestamp is reported as null — asserting here 500s the caller's entire
            # profile list over one row, and vanishes under `python -O` anyway.
            profile_id = profile.id
            is_shared = profile_id not in owned_ids
            media_count, instance_count = counts_by_profile.get(profile_id, (0, 0))

            avatar_url = _profile_avatar_url(profile, ctx.bypass)

            result.append(
                _profile_list_entry(
                    profile,
                    instance_count=instance_count,
                    media_count=media_count,
                    predicted_gender=profile.predicted_gender or gender_by_profile.get(profile_id),
                    avatar_url=avatar_url,
                    is_shared=is_shared,
                    owner_name=owner_names.get(int(profile.user_id)) if is_shared else None,
                )
            )

        profile_access_log.record_profile_list_view(
            db,
            request,
            actor=current_user,
            organization_id=ctx.org_id,
            profile_uuids=[entry["uuid"] for entry in result],
            bypass=ctx.bypass,
        )
        return result

    except (HTTPException, DomainError):
        # Intentional auth/validation errors (e.g. the foreign-collection 403 at
        # :65) must propagate unchanged — do not mask them as a generic 500.
        raise
    except Exception as e:
        logger.exception(f"Error listing speaker profiles: {e}")
        raise ErrorHandler.internal_error() from e


@router.post(
    "/profiles", response_model=dict[str, Any], dependencies=[Depends(refuse_under_support_grant)]
)
def create_speaker_profile(
    name: str,
    description: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Create a new speaker profile (org-stamped from the request context, #262e)."""
    try:
        # Names are unique per user per tenant (v430).
        existing = speaker_lookup_queries.profile_by_exact_name(
            db, current_user.id, name, ctx.org_id
        )

        if existing:
            raise HTTPException(
                status_code=400, detail="Speaker profile with this name already exists"
            )

        profile = SpeakerProfile(
            user_id=current_user.id,
            name=name,
            description=description,
            uuid=str(uuid.uuid4()),
            # Tenant stamp — matches the pipeline-side create_speaker_profile
            # (None = personal scope; always None in the community edition).
            organization_id=ctx.org_id,
        )

        db.add(profile)
        db.commit()
        db.refresh(profile)

        # created_at/updated_at populated by server_default after refresh
        assert profile.created_at is not None
        assert profile.updated_at is not None
        return {
            "uuid": str(profile.uuid),
            "name": profile.name,
            "description": profile.description,
            "created_at": profile.created_at.isoformat(),
            "updated_at": profile.updated_at.isoformat(),
        }

    except (HTTPException, DomainError):
        raise
    except Exception as e:
        logger.exception(f"Error creating speaker profile: {e}")
        db.rollback()
        raise ErrorHandler.internal_error() from e


def _dispatch_profile_rename_propagation(
    renames: list[tuple[str, str]], new_name: str | None
) -> None:
    """Replay a committed profile rename into ``transcript_chunks`` (issue #675).

    Chunk documents snapshot the speaker display name at index time, and nothing
    repairs a merely-*wrong* value: ``search_index_maintenance`` only finds files
    with no chunks at all. So a profile rename that skipped this left search facets,
    chat's speaker-scoped ``terms`` filter and every citation serving the old name
    until someone happened to reindex the file.

    ``dispatch_speaker_rename`` is the single entry point every rename path uses
    (``tasks/rename_propagation_task.py``); it coalesces the pairs per file, so one
    task is queued per affected file however many members that file holds.

    **No ``speaker_id``.** That argument exists so the task can re-resolve the
    current name at run time and converge when two renames race. A profile-wide
    rename sweeps many speakers at once and has no single id to re-read — the
    omission is the documented contract, not an oversight.

    Best-effort by design, and it must stay that way: the rename is already
    committed, so an unreachable broker must not turn it into a caller-visible
    failure. The chunk plane then stays stale until the next reindex, which is
    exactly the pre-#405 behaviour.
    """
    if not renames or not new_name:
        return
    try:
        from app.tasks.search.rename_propagation_task import dispatch_speaker_rename

        dispatch_speaker_rename(renames, new_name)
    except (KombuError, OSError) as exc:  # a committed rename must not 500 on dispatch
        logger.warning(
            f"Could not queue chunk-plane profile rename propagation: {exc}", exc_info=True
        )


@router.put("/profiles/{profile_uuid}", response_model=dict[str, Any])
def update_speaker_profile(
    profile_uuid: str,
    name: str | None = None,
    description: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Update a speaker profile.

    A name change is **not** a metadata edit. ``SpeakerProfile.name`` is not a
    field of any search document; what the chunk plane carries is each member
    speaker's canonical label, so renaming the profile re-applies the new name to
    every member (the invariant every other profile-linking path upholds — see
    ``services/speaker_profile_rename``) and then replays the change into
    ``transcript_chunks``. Doing only one half would leave Postgres and the index
    disagreeing in whichever direction was skipped.
    """
    try:
        profile = require_profile_in_scope(
            db, profile_uuid, current_user, organization_id=ctx.org_id
        )

        profile_id = profile.id
        renames: list[tuple[str, str]] = []
        held_skipped = 0

        if name:
            # Check for name conflicts
            existing = speaker_lookup_queries.profile_by_exact_name(
                db,
                current_user.id,
                name,
                profile.organization_id,
                excluding_profile_id=profile_id,
            )

            if existing:
                raise HTTPException(
                    status_code=400,
                    detail="Speaker profile with this name already exists",
                )

            profile.name = name
            # Collected BEFORE the commit below: these are the names the chunk
            # documents were indexed with, and after the commit Postgres can no
            # longer say what they were (issue #405).
            renames = apply_profile_name_to_speakers(
                db,
                int(profile_id),
                name,
                actor_user_id=current_user.id,
                restrict_to_user_id=None if ctx.bypass.sees_all_in_scope else current_user.id,
                organization_id=profile.organization_id,
            )
            held_skipped = held_member_count(db, int(profile_id))

        if description is not None:
            profile.description = description

        touch_profile_interaction(db, int(profile.id), "human_edit")
        db.commit()
        db.refresh(profile)

        # ─── POST-COMMIT REGION ───────────────────────────────────────────────
        # The rename is durable from here, so nothing below may raise a 500 that
        # tells the client it did not happen — the broad handler's `db.rollback()`
        # cannot undo it. Dispatch AFTER the commit, never before: a rolled-back
        # rename that reached the index would leave the new name existing only
        # there (`SpeakerRenameTracker.flush`'s reasoning, same rule).
        _dispatch_profile_rename_propagation(renames, name)

        # updated_at populated by server_default after refresh
        assert profile.updated_at is not None
        return {
            "uuid": str(profile.uuid),
            "name": profile.name,
            "description": profile.description,
            "updated_at": profile.updated_at.isoformat(),
            "held_skipped": held_skipped,
        }

    except (HTTPException, DomainError):
        raise
    except Exception as e:
        logger.exception(f"Error updating speaker profile: {e}")
        db.rollback()
        raise ErrorHandler.internal_error() from e


router.include_router(speaker_profiles_matching.router)


@router.get("/profiles/{profile_uuid}/occurrences", response_model=list[dict[str, Any]])
def get_speaker_profile_occurrences(
    profile_uuid: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> list[dict[str, Any]]:
    """Get all media files of the active tenant where a speaker profile appears."""
    try:
        profile = require_profile_in_scope(
            db, profile_uuid, current_user, organization_id=ctx.org_id, owner_only=False
        )
        profile_id = profile.id

        # find_speaker_occurrences is a pure DB read: no embedding model is involved.
        matching_service = SpeakerMatchingService(db)

        # Get occurrences. A quarantined file's occurrence must 404-equivalent drop out
        # of this list for a non-admin, the same as everywhere else under `files/`.
        occurrences = matching_service.find_speaker_occurrences(
            int(profile_id),
            current_user.id,
            include_quarantined=unavailable_list_exempt(ctx.bypass),
            organization_id=ctx.org_id,
        )

        profile_access_log.record_profile_view(
            db,
            request,
            actor=current_user,
            profile=profile,
            surface=profile_access_log.SURFACE_OCCURRENCES,
            bypass=ctx.bypass,
        )
        return occurrences

    except (HTTPException, DomainError):
        raise
    except Exception as e:
        logger.exception(f"Error getting speaker occurrences: {e}")
        raise ErrorHandler.internal_error() from e


@router.delete(
    "/profiles/{profile_uuid}",
    response_model=ProfileDeleteAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        503: {
            "description": (
                "An avatar object could not be deleted (nothing was changed: repeat the "
                "request), or the profile is deleted but its purge could not be queued."
            )
        }
    },
)
def delete_speaker_profile(
    profile_uuid: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> ProfileDeleteAccepted:
    """Delete a speaker profile everywhere and queue the purge that proves it (202).

    The row, its links, its averaged embedding, the avatar objects and the voiceprint documents
    of every speaker that was linked to it all go; the profile's name and voice are taken back
    from everything it reached (``services/privacy/profile_lifecycle.delete_profile``). The
    body names the purge task: ``GET /api/privacy/purge/{purge_task_id}`` is the deletion
    report (counts per store, the residual measured afterwards). A profile that still has a
    speaker on a legal-hold file is refused (409) like any other write to that file's speakers.
    """
    try:
        profile = require_profile_in_scope(
            db, profile_uuid, current_user, organization_id=ctx.org_id
        )
        # Deleting the profile unlinks (and may rename) a held file's speaker: refused while
        # any member's file is held (legal-hold freeze).
        refuse_if_frozen(
            db,
            media_file_ids_linked_to(db, profile.id),
            actor=current_user,
            action="profile_delete",
        )
        source_ip, user_agent = _get_client_info(request)
        task_id = profile_lifecycle.delete_profile(
            db,
            profile,
            actor=current_user,
            request=request,
            source_ip=source_ip,
            user_agent=user_agent,
        )
        return ProfileDeleteAccepted(purge_task_id=task_id)
    except PurgeNotQueuedError as exc:
        # The profile is already deleted; only the proof could not be queued.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The profile is deleted, but its deletion report could not be queued.",
        ) from exc
    except (HTTPException, DomainError, StorageError):
        # A StorageError is the 503 the avatar's verified delete raises: nothing was changed.
        raise
    except Exception as e:
        logger.exception(f"Error deleting speaker profile: {e}")
        db.rollback()
        raise ErrorHandler.internal_error() from e


router.include_router(speaker_profiles_attributes.router)
router.include_router(speaker_profiles_collections.router)
