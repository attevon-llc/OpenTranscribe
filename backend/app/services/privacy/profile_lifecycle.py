"""A speaker profile's privacy lifecycle: withdraw consent, restrict, delete (issue #1132, plan 7.3).

Three actions, one rule: **the voiceprints go with the person's decision, and the report says so.**

* :func:`withdraw`: consent state -> ``withdrawn`` plus an append-only ``withdraw`` record in one
  transaction, then a ``profile`` purge (``purge_reason="withdrawal"``) of the profile's embedding
  and of the voiceprints of every speaker linked to it. The profile row, its name, avatar and the
  human-made links stay (a name is not biometric). If the purge cannot be queued the state is
  already saved, so a repeat call only re-queues the purge.
* :func:`set_restricted`: Art. 18. The profile is kept and no longer matched or updated.
* :func:`delete_profile`: the row-level delete the profile route always did (unlink the speakers,
  rebuild the clusters, erase the profile document), plus what it never did: every voiceprint
  document of the profile's speakers, the avatar objects (a failed object delete aborts BEFORE
  anything is deleted, 503), and a purge task whose status record is the deletion report
  (``GET /api/privacy/purge/{task_id}``: counts per store, residual, verified).

Nothing here commits for the caller's benefit that the caller did not ask for: each function
commits its own transaction exactly once, then queues the purge.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.core.privacy_defaults import PRIVACY_VOICEPRINT_LAWFUL_BASIS_KEY
from app.models.speaker import SpeakerProfile
from app.services.audit import audit_outbox
from app.services.audit.content_audit import AuditedResource
from app.services.audit.content_audit import stage_content_event
from app.services.holds.hold_guard import hold_states
from app.services.live import voiceprint_events
from app.services.privacy import consent_record_queries
from app.services.privacy import profile_privacy_queries
from app.services.privacy import purge_scope
from app.services.privacy.policy_admin import start_purge
from app.services.privacy.settings_registry import read_privacy_settings

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.core.request_scope import RequestScope
    from app.models.user import User

logger = logging.getLogger(__name__)

PURPOSE = "cross_recording_identification"


class ProfileOnHeldFileError(Exception):
    """A speaker of the profile is on a held file, so the sweep leaves the profile alone.

    A hold may have been placed between the sweep's selection and its action; a hold freezes
    that speaker.
    """


@dataclass(frozen=True)
class WithdrawOutcome:
    """The consent record written (or found, on a repeat) and the purge that follows it."""

    consent_record_uuid: str
    purge_task_id: str


def profile_purge_scope(
    db: Session, profile: SpeakerProfile, *, speaker_ids: list[int] | None = None
) -> purge_scope.PurgeScope:
    """The ``profile`` purge scope for ``profile``, with its speakers as they are now.

    Pass ``speaker_ids`` when the caller captured them before unlinking (a delete): the purge
    needs the snapshot because the link is gone by the time it runs.
    """
    ids = (
        profile_privacy_queries.profile_ids_linked_speakers(db, int(profile.id))
        if speaker_ids is None
        else speaker_ids
    )
    return purge_scope.PurgeScope(
        kind="profile",
        organization_id=profile.organization_id,
        user_id=int(profile.user_id),
        profile_ids=(int(profile.id),),
        profile_uuids=(str(profile.uuid),),
        speaker_ids=tuple(ids),
    )


def _publish_scope_change(db: Session, user_id: int, organization_id: int | None) -> None:
    """Tell open live sessions the matchable set changed (best effort: it logs its own failure)."""
    user_uuid, org_uuid = profile_privacy_queries.owner_and_org_uuids(db, user_id, organization_id)
    voiceprint_events.publish_scope_changed(user_uuid=user_uuid, org_uuid=org_uuid)


def _method_for(profile: SpeakerProfile, actor: User) -> str:
    return "subject_self" if int(actor.id) == int(profile.user_id) else "admin_recorded"


def _record_withdrawal(
    db: Session, profile: SpeakerProfile, *, method: str, actor_user_id: int | None
) -> str:
    """Append the ``withdraw`` record and move the profile to ``withdrawn``; returns its uuid."""
    lawful_basis = str(
        read_privacy_settings(db).get(PRIVACY_VOICEPRINT_LAWFUL_BASIS_KEY) or "consent"
    )
    record = consent_record_queries.insert_record(
        db,
        organization_id=profile.organization_id,
        subject_kind="profile",
        speaker_profile_id=int(profile.id),
        subject_uuid=profile.uuid,
        action="withdraw",
        purpose=PURPOSE,
        lawful_basis=lawful_basis,
        method=method,
        recorded_by_user_id=actor_user_id,
    )
    consent_record_queries.set_profile_consent(db, int(profile.id), "withdrawn", int(record.id))
    return str(record.uuid)


def withdraw(
    db: Session,
    profile: SpeakerProfile,
    *,
    actor: User,
    request: RequestScope | None = None,
    source_ip: str | None = None,
    user_agent: str | None = None,
) -> WithdrawOutcome:
    """Withdraw consent for ``profile`` and queue the purge of its voiceprints.

    Idempotent: a profile already ``withdrawn`` gets no second record, only a fresh purge (the
    retry of a purge that could not be queued, or of one a residual failed).

    Raises:
        PurgeNotQueuedError: The state and record are saved; the purge could not be queued.
    """
    existing = consent_record_queries.latest_for_profile(db, int(profile.id))
    if profile.consent_state == "withdrawn" and existing is not None:
        record_uuid = str(existing.uuid)
    else:
        record_uuid = _record_withdrawal(
            db, profile, method=_method_for(profile, actor), actor_user_id=int(actor.id)
        )
        stage_content_event(
            db,
            request,
            event=AuditEventType.PRIVACY_CONSENT_WITHDRAW,
            actor=actor,
            resource=AuditedResource.speaker_profile(profile),
            details={"consent_record_uuid": record_uuid, "purpose": PURPOSE},
        )
        db.commit()
        audit_outbox.deliver_staged(db)
    _publish_scope_change(db, int(profile.user_id), profile.organization_id)
    task_id = start_purge(
        db,
        profile_purge_scope(db, profile),
        [purge_scope.VOICEPRINTS],
        actor_user_id=int(actor.id),
        actor_username=str(actor.email),
        source_ip=source_ip,
        user_agent=user_agent,
        purge_reason=purge_scope.WITHDRAWAL,
    )
    return WithdrawOutcome(consent_record_uuid=record_uuid, purge_task_id=task_id)


def set_restricted(
    db: Session,
    profile: SpeakerProfile,
    *,
    restricted: bool,
    actor: User,
    request: RequestScope | None = None,
) -> datetime | None:
    """Restrict (Art. 18) or release ``profile``; returns ``restricted_at`` (None = released).

    The profile and its voiceprints are kept; matching and updating stop (the gate, lane L3).
    A repeat keeps the original time and writes no second audit event.
    """
    was_restricted = profile.restricted_at is not None
    restricted_at = consent_record_queries.set_profile_restricted(db, int(profile.id), restricted)
    if was_restricted != restricted:
        stage_content_event(
            db,
            request,
            event=AuditEventType.PRIVACY_PROFILE_RESTRICT,
            actor=actor,
            resource=AuditedResource.speaker_profile(profile),
            details={"restricted": restricted},
        )
    db.commit()
    if was_restricted != restricted:
        audit_outbox.deliver_staged(db)
        _publish_scope_change(db, int(profile.user_id), profile.organization_id)
    return restricted_at


def _remove_avatar_objects(profile: SpeakerProfile) -> None:
    """Delete the avatar and any older key of the profile's avatar directory, every version.

    Raises:
        StorageError: Something survived or the store did not answer (503). Nothing has been
            deleted from the database yet, so the caller can simply retry.
    """
    from app.services.storage.minio_service import delete_file
    from app.services.storage.minio_service import delete_prefix

    path = str(profile.avatar_path) if profile.avatar_path else None
    if path is None:
        return
    directory = f"/{profile.uuid}/"
    if directory in path:
        # ``avatars/<uid>/<profile uuid>/<random>.<ext>``: every upload made its own key.
        delete_prefix(path[: path.index(directory) + len(directory)])
    else:
        delete_file(path)


def delete_profile(
    db: Session,
    profile: SpeakerProfile,
    *,
    actor: User | None,
    request: RequestScope | None = None,
    source_ip: str | None = None,
    user_agent: str | None = None,
    reason: str = "owner",
) -> str:
    """Delete ``profile`` everywhere and queue the purge that proves it. Returns the task id.

    The caller has checked authority and the legal-hold freeze (``refuse_if_frozen``). ``actor``
    is None for the retention sweep, which then queues the purge without a person's task row.

    Raises:
        StorageError: An avatar object could not be deleted; nothing was changed.
    """
    from app.services.speakers.speaker_cleanup import capture_speaker_impact
    from app.services.speakers.speaker_identity_moves import unlink_from_profile
    from app.services.speakers.speaker_profile_queries import clusters_promoted_to
    from app.services.speakers.speaker_profile_queries import speakers_linked_to
    from app.services.speakers.speaker_rename_tracker import SpeakerRenameTracker

    profile_id = int(profile.id)
    profile_name = str(profile.name)
    owner_id = int(profile.user_id)
    organization_id = profile.organization_id
    speakers = speakers_linked_to(db, profile_id)
    speaker_ids = [int(s.id) for s in speakers]
    if actor is None and hold_states(db, {int(s.media_file_id) for s in speakers}):
        # The routes ask ``refuse_if_frozen``; the sweep has no request, and a hold may have been
        # placed since it selected the profile.
        raise ProfileOnHeldFileError
    # The avatar goes first and verified: a failure here leaves the profile fully intact.
    _remove_avatar_objects(profile)

    tracker = SpeakerRenameTracker()
    try:
        impact = capture_speaker_impact(db, speaker_ids, removed=False, reindex=False)
        impact.owner_ids.add(owner_id)
        for cluster in clusters_promoted_to(db, profile_id):
            impact.cluster_uuids.add(str(cluster.uuid))
            impact.owner_ids.add(int(cluster.user_id))
            if cluster.label == profile_name:
                cluster.label = None
        impact.relabel_speaker_ids |= unlink_from_profile(
            db, speakers, profile_id, tracker, user_id=int(actor.id) if actor else None
        )
        impact.erase_profile_uuids.add(str(profile.uuid))
        scope = profile_purge_scope(db, profile, speaker_ids=speaker_ids)
        if actor is None:
            # Evidence that the processing ended on the schedule; the guard pseudonymises it
            # when the row below goes (the record keeps the profile's uuid).
            _record_withdrawal(db, profile, method="retention", actor_user_id=None)
        else:
            stage_content_event(
                db,
                request,
                event=AuditEventType.SPEAKER_PROFILE_DELETE,
                actor=actor,
                resource=AuditedResource.speaker_profile(profile),
                details={"reason": reason, "speaker_count": len(speaker_ids)},
            )
        db.delete(profile)
        db.commit()
    except Exception:
        db.rollback()
        tracker.discard()
        raise
    if actor is not None:
        audit_outbox.deliver_staged(db)
    else:
        _log_system_delete(scope, reason, organization_id, owner_id)
    tracker.flush(db)

    from app.services.speakers.speaker_cleanup import reconcile_speaker_impact

    # Rebuilds the clusters and erases the profile document now; any residue is logged, and the
    # purge below measures it again and fails if a voiceprint is still there.
    reconcile_speaker_impact(db, impact)
    _publish_scope_change(db, owner_id, organization_id)
    return start_purge(
        db,
        scope,
        [purge_scope.VOICEPRINTS],
        actor_user_id=int(actor.id) if actor else None,
        actor_username=str(actor.email) if actor else None,
        source_ip=source_ip,
        user_agent=user_agent,
        purge_reason=purge_scope.PROFILE_DELETE if actor else purge_scope.RETENTION,
    )


def expire_profile_voiceprints(db: Session, profile: SpeakerProfile) -> str:
    """The retention sweep's ``erase_voiceprints`` action: record, purge, keep the profile.

    Returns the purge task id.

    Raises:
        PurgeNotQueuedError: The record is saved. The profile still counts its embeddings
            until a purge resets them, so the next sweep selects it again.
    """
    _record_withdrawal(db, profile, method="retention", actor_user_id=None)
    db.commit()
    _publish_scope_change(db, int(profile.user_id), profile.organization_id)
    return start_purge(
        db,
        profile_purge_scope(db, profile),
        [purge_scope.VOICEPRINTS],
        actor_user_id=None,
        actor_username=None,
        purge_reason=purge_scope.RETENTION,
    )


def _log_system_delete(
    scope: purge_scope.PurgeScope, reason: str, organization_id: int | None, owner_id: int
) -> None:
    audit_logger.log(
        event_type=AuditEventType.SPEAKER_PROFILE_DELETE,
        outcome=AuditOutcome.SUCCESS,
        organization_id=organization_id,
        target_user_id=owner_id,
        resource_type="speaker_profile",
        resource_uuid=scope.profile_uuids[0],
        details={"reason": reason, "speaker_count": len(scope.speaker_ids)},
    )


__all__ = [
    "PURPOSE",
    "ProfileOnHeldFileError",
    "WithdrawOutcome",
    "delete_profile",
    "expire_profile_voiceprints",
    "profile_purge_scope",
    "set_restricted",
    "withdraw",
]
