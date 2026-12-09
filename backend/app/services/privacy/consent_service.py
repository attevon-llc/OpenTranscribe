"""Writing voiceprint consent: the record that is evidence and the state the gate reads (#1132).

The gate reads two columns (``media_file.voiceprint_consent``, ``speaker_profile.consent_state``);
every change of either also writes one append-only ``voiceprint_consent_record`` row in the SAME
transaction, naming who recorded it, when, for what purpose, on which lawful basis, by which
method and against which notice text (key, version, sha256). SQL is in
``consent_record_queries.py``; helpers here never commit, the caller does. Withdrawing a profile's
consent is ``profile_lifecycle.withdraw`` (it writes the ``withdraw`` record and queues the purge
that deletes the voiceprints); this module records the grants and the per-recording changes.

What a record claims, and what it does not. A per-recording ``granted`` is the UPLOADER's statement
that the participants agreed (method ``uploader_statement``); the product does not verify it. A
profile consent is recorded by the profile's owner or an administrator: ``subject_self`` (the
speaker is the person signed in), ``written_release_on_file`` (a signed release the operator holds;
the evidence reference names it) or ``admin_recorded``. Neither says the person was identified.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.core import constants
from app.core import privacy_defaults as d
from app.services.live import voiceprint_events
from app.services.privacy import consent_record_queries as queries
from app.services.privacy.notices import Notice
from app.services.privacy.notices import NoticeRef
from app.services.privacy.notices import effective_notice
from app.services.privacy.notices import require_current
from app.services.privacy.settings_registry import read_privacy_settings

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.models.media import MediaFile
    from app.models.speaker import SpeakerProfile
    from app.models.voiceprint_consent_record import VoiceprintConsentRecord

logger = logging.getLogger(__name__)

#: A grant for these purposes makes the profile ``granted``; ``profile_sharing`` is its own record.
IDENTIFICATION_PURPOSES = ("cross_recording_identification", "voiceprint_create")
#: Methods only an administrator may record: the signed-in owner cannot claim the operator did.
ADMIN_ONLY_METHODS = ("admin_recorded",)
#: Methods a person may name when recording a profile consent.
PROFILE_METHODS = ("subject_self", "written_release_on_file", "admin_recorded")


class ConsentError(Exception):
    """A consent change refused; ``code`` is the stable wire code, ``status`` the HTTP status."""

    status = 409
    code = "consent_error"


class ProfileRestrictedError(ConsentError):
    """A restricted profile (Art. 18) is kept as it is; lift the restriction first."""

    code = "profile_restricted"


class ConsentNoticeRequiredError(ConsentError):
    """A grant under a required-consent setting must say which notice the person saw."""

    code = "consent_notice_required"


class ConsentMethodError(ConsentError):
    """The method named is not one this actor may record, or lacks what it needs."""

    status = 422
    code = "invalid_consent_method"


def lawful_basis_default(db: Session) -> str:
    """The lawful basis written on a record when the caller names none (a registry setting)."""
    return str(read_privacy_settings(db).get(d.PRIVACY_VOICEPRINT_LAWFUL_BASIS_KEY))


def upload_notice(db: Session) -> Notice:
    """The notice in force for the per-recording consent (the settings name which one)."""
    key = str(read_privacy_settings(db).get(d.PRIVACY_UPLOAD_NOTICE_KEY_KEY))
    return effective_notice(db, key)


def notice_for_file_grant(db: Session, ref: NoticeRef | None) -> Notice | None:
    """Check the notice a client says the uploader saw, for a ``granted`` file consent.

    Returns the notice in force when ``ref`` names it, ``None`` when no ref was sent and consent is
    not required (the record is then written against the notice in force).

    Raises:
        NoticeOutdatedError: ``ref`` is not the notice in force (409 ``consent_notice_outdated``).
        ConsentNoticeRequiredError: no ``ref`` while ``privacy.voiceprint_upload_consent_required``
            is on.
    """
    settings = read_privacy_settings(db)
    if ref is not None:
        return require_current(db, str(settings.get(d.PRIVACY_UPLOAD_NOTICE_KEY_KEY)), ref)
    if settings.get(constants.PRIVACY_VOICEPRINT_UPLOAD_CONSENT_REQUIRED_KEY):
        raise ConsentNoticeRequiredError(d.PRIVACY_UPLOAD_NOTICE_KEY_KEY)
    return None


def record_file_consent(
    db: Session,
    media_file: MediaFile,
    state: str,
    *,
    notice: Notice | None,
    actor_user_id: int | None,
) -> VoiceprintConsentRecord:
    """Write the record of a per-recording consent change (``granted`` or ``declined``).

    The caller has already stamped ``media_file`` and commits afterwards. ``notice`` None records
    against the upload notice in force. A decline is recorded against the same notice: it names
    the text that was on offer, it does not claim the person read it.
    """
    if state not in ("granted", "declined"):
        raise ValueError(f"a file consent record is for granted or declined, not {state!r}")
    shown = notice or upload_notice(db)
    return queries.insert_record(
        db,
        subject_kind="file",
        media_file_id=int(media_file.id),
        subject_uuid=media_file.uuid,
        organization_id=media_file.organization_id,
        action="grant" if state == "granted" else "decline",
        purpose="voiceprint_create",
        lawful_basis=lawful_basis_default(db),
        method="uploader_statement",
        notice_key=shown.key,
        notice_version=shown.version,
        notice_sha256=shown.sha256,
        locale=shown.locale,
        recorded_by_user_id=actor_user_id,
    )


@dataclass(frozen=True)
class ProfileGrant:
    """What :func:`grant_profile_consent` wrote."""

    record: VoiceprintConsentRecord
    state_changed: bool


def grant_profile_consent(
    db: Session,
    profile: SpeakerProfile,
    *,
    purpose: str,
    method: str,
    notice_ref: NoticeRef,
    lawful_basis: str | None,
    evidence_reference: str | None,
    actor_user_id: int,
    actor_is_admin: bool,
) -> ProfileGrant:
    """Record a person's consent to be identified by voice, and mark the profile ``granted``.

    A ``profile_sharing`` grant is its own record and leaves the state alone. The caller commits,
    then calls :func:`publish_scope_changed` so open live sessions pick the profile up.

    Raises:
        ProfileRestrictedError: the profile is under restriction.
        NoticeOutdatedError: ``notice_ref`` is not the profile notice in force.
        ConsentMethodError: ``admin_recorded`` by a non-administrator, or a written release with no
            evidence reference.
    """
    if profile.restricted_at is not None:
        raise ProfileRestrictedError(str(profile.uuid))
    if method in ADMIN_ONLY_METHODS and not actor_is_admin:
        raise ConsentMethodError(method)
    evidence = (evidence_reference or "").strip() or None
    if method == "written_release_on_file" and evidence is None:
        raise ConsentMethodError(method)
    settings = read_privacy_settings(db, profile.organization_id)
    notice = require_current(db, str(settings.get(d.PRIVACY_PROFILE_NOTICE_KEY_KEY)), notice_ref)
    record = queries.insert_record(
        db,
        subject_kind="profile",
        speaker_profile_id=int(profile.id),
        subject_uuid=profile.uuid,
        organization_id=profile.organization_id,
        action="grant",
        purpose=purpose,
        lawful_basis=lawful_basis or str(settings.get(d.PRIVACY_VOICEPRINT_LAWFUL_BASIS_KEY)),
        method=method,
        notice_key=notice.key,
        notice_version=notice.version,
        notice_sha256=notice.sha256,
        locale=notice.locale,
        evidence_reference=evidence,
        recorded_by_user_id=actor_user_id,
    )
    sets_state = purpose in IDENTIFICATION_PURPOSES
    if sets_state:
        queries.set_profile_consent(db, int(profile.id), "granted", int(record.id))
        profile.consent_state = "granted"
        profile.consent_record_id = int(record.id)
    return ProfileGrant(record=record, state_changed=sets_state)


def publish_scope_changed(db: Session, profile: SpeakerProfile) -> None:
    """Tell open live sessions of the profile's owner and organization to refresh their scope.

    Call AFTER the commit that changed the profile's consent (the event makes engines re-read it).
    Best effort and never raises: a lost message delays the change, the 60 s re-validation heals it.
    """
    from app.models.user import User
    from app.services.privacy import policy_admin

    owner = db.get(User, int(profile.user_id))
    org_uuid = policy_admin.organization_uuid(db, profile.organization_id)
    voiceprint_events.publish_scope_changed(
        user_uuid=str(owner.uuid) if owner is not None else None,
        org_uuid=str(org_uuid) if org_uuid is not None else None,
    )
