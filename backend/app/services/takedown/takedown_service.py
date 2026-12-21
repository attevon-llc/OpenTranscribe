"""Abuse / DMCA / safe-harbor takedown service — the one place quarantine lives.

This is the enforcement mechanism behind the abuse-intake / DMCA policy (see
``docs/security/abuse-and-takedown.md``). A **quarantine** (takedown) hides a ``MediaFile``
from every read surface for non-admins while keeping the row, the media, and the
transcript intact (so the action is reversible and leaves an audit + appeal
trail). It is deliberately INDEPENDENT of the processing ``status`` so a fully
``COMPLETED`` file can be taken down and later released back to exactly its prior
state. Note: toxicity/PII redaction masks *text* — it is NOT a takedown; this
service is the takedown.

The module is a facade over four, split by concern (issue #1253):

  * :mod:`app.services.takedown.takedown_predicates` — review reach: ``quarantine_exempt`` and
    ``is_review_admin`` (re-exported here). The read rule itself, quarantine and trash, is
    :mod:`app.services.files.file_availability`.
  * :mod:`app.services.takedown.takedown_authority` — who may take a file down or release it
    (``platform`` or ``organization``, "platform wins").
  * :mod:`app.services.takedown.takedown_notices` — the §512(g) owner notices and the audit
    events.
  * **this module** — :func:`quarantine_file` / :func:`release_file`, the only code
    that mutates takedown state, and :func:`apply_processing_status` /
    :func:`stamp_completion_time`, the two helpers every PIPELINE writer (never the
    actions above) must route a ``status``/``completed_at`` write through, so a file
    mid-transcription when it gets taken down is neither stranded at a stale status
    nor has a held file's retention clock restarted (issue #824).

Community-edition invariance: nothing quarantines automatically, the columns
default to the not-quarantined state, and the ``file_availability`` read rule is a
behavior-preserving no-op for files that were never taken down.
"""

import logging
from collections.abc import Callable
from datetime import UTC
from datetime import datetime

from sqlalchemy.orm import Session

from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.core.enums import FileStatus
from app.core.enums import TakedownOrigin
from app.models.media import MediaFile
from app.models.takedown import TakedownNotice
from app.services.files.file_availability import index_availability
from app.services.holds.hold_guard import is_held
from app.services.playback.purge_service import queue_purge as queue_playback_purge
from app.services.search.availability_stamp import restamp
from app.services.takedown.media_revocation import MediaRevocationReport
from app.services.takedown.media_revocation import MediaSnapshot
from app.services.takedown.media_revocation import settle_file
from app.services.takedown.takedown_authority import TakedownActor
from app.services.takedown.takedown_authority import TakedownRefusedError
from app.services.takedown.takedown_authority import assert_may_quarantine
from app.services.takedown.takedown_authority import assert_may_release
from app.services.takedown.takedown_authority import current_origin
from app.services.takedown.takedown_authority import origin_after_release
from app.services.takedown.takedown_notice_service import close_links_on_release
from app.services.takedown.takedown_notice_service import record_quarantine
from app.services.takedown.takedown_notices import OWNER_RELEASE_EVENT
from app.services.takedown.takedown_notices import OWNER_TAKEDOWN_EVENT
from app.services.takedown.takedown_notices import audit_takedown
from app.services.takedown.takedown_notices import notify_owner_release
from app.services.takedown.takedown_notices import notify_owner_takedown
from app.services.takedown.takedown_predicates import is_review_admin
from app.services.takedown.takedown_predicates import quarantine_exempt
from app.services.takedown.takedown_processing_hold import is_under_takedown
from app.services.takedown.takedown_record_queries import is_quarantined

__all__ = [
    "OWNER_RELEASE_EVENT",
    "OWNER_TAKEDOWN_EVENT",
    "TakedownActor",
    "TakedownRefusedError",
    "apply_processing_status",
    "is_review_admin",
    "lock_and_authorize",
    "quarantine_exempt",
    "quarantine_file",
    "release_file",
    "restore_quarantined_display",
    "stamp_completion_time",
]

logger = logging.getLogger(__name__)


def apply_processing_status(file: MediaFile, new_status: FileStatus) -> None:
    """Record a PIPELINE status transition on a file that may be under takedown.

    Every writer of ``MediaFile.status`` that runs as part of the transcription
    pipeline (not an admin takedown/release action) must route the write through
    here instead of assigning ``file.status`` directly. A file that is quarantined
    -- or whose ``status`` is already ``QUARANTINED`` -- must keep displaying
    ``QUARANTINED`` for as long as the takedown is in effect; the pipeline's real
    verdict is instead recorded into ``pre_quarantine_status``, which is exactly
    the column :func:`release_file` reads to restore the file's true state on
    release. Skipping this and writing ``file.status`` directly was issue #824's
    bug: a second, unguarded writer (``app/utils/task_utils.py``) clobbered
    ``QUARANTINED`` with ``PROCESSING`` or ``COMPLETED`` seconds after the first
    guard declined to write, and because ``release_file`` only restores from
    ``pre_quarantine_status`` when ``status == QUARANTINED``, a file caught that
    way was stranded -- not just display-wrong, permanently unreachable by the
    one release path that exists.

    Args:
        file: The media file the pipeline just reached a new status for.
        new_status: The status the pipeline would write if the file were not
            under takedown.
    """
    if file.is_quarantined or file.status == FileStatus.QUARANTINED:
        file.pre_quarantine_status = new_status.value
        return
    file.status = new_status


def _show_quarantined(file: MediaFile) -> None:
    """The one write of ``QUARANTINED`` for display: the takedown and the drift repair."""
    file.status = FileStatus.QUARANTINED


def restore_quarantined_display(file: MediaFile) -> None:
    """Show ``QUARANTINED`` again on a quarantined file an older direct write knocked out of it.

    The D-047 repair (``quarantine_status_repair``). A recorded ``pre_quarantine_status`` wins
    (the takedown wrote it, or a later guarded write did); a row with none records the status
    it showed, so :func:`release_file` restores something real instead of its ``COMPLETED``
    fallback. Writes no takedown flag; a file that is not quarantined is left as it is.
    """
    if not is_under_takedown(file) or file.status == FileStatus.QUARANTINED:
        return
    if file.pre_quarantine_status is None:
        file.pre_quarantine_status = FileStatus(file.status).value
    _show_quarantined(file)


def stamp_completion_time(file: MediaFile, when: datetime) -> None:
    """Set ``completed_at`` without restarting a held file's retention clock.

    ``completed_at`` is the column the retention sweep (``cleanup._select_expired_files``,
    issue #664) measures its window from -- but that predicate already excludes any row
    held by the platform or an organization, or quarantined, so writing this column while a file is
    held is inert until release, not a live hazard. The one real hazard is narrower: a
    file that ALREADY completed before takedown (so ``completed_at`` already holds a real
    timestamp) getting that timestamp MOVED FORWARD by a re-process while held, which
    would extend retention after release. So the rule is: write a currently-NULL
    ``completed_at`` unconditionally (a file must be able to finish and be released with a
    real timestamp -- see :func:`apply_processing_status`'s docstring for what happens
    when it can't), but never move an EXISTING timestamp forward while the file is held.

    Args:
        file: The media file to stamp.
        when: The real completion time (``datetime.now(UTC)`` at the call site).
    """
    if file.completed_at is None or not (file.is_quarantined or is_held(file)):
        file.completed_at = when


def _quarantined_reader(db: Session, file_id: int) -> Callable[[], bool]:
    """Read the file's committed ``is_quarantined`` afresh.

    READ COMMITTED: each call sees the latest commit. ``media_revocation.settle_file`` converges
    on it.

    Each read ends its transaction before returning: ``settle_file`` makes storage calls
    between reads, and the request's connection must not sit idle in a transaction across
    them (nothing is pending on the session at this point, so the commit writes nothing).
    """

    def _read() -> bool:
        try:
            return is_quarantined(db, file_id)
        finally:
            db.commit()

    return _read


def _audit_revocation(
    report: MediaRevocationReport, *, tenant_visible: bool
) -> tuple[dict, str | None]:
    """The ``media_revocation`` audit details and error code for one takedown or release.

    An event on an organization's file is readable by that organization's admins, so it
    carries only the tenant subset and a generic error code; storage detail stays in the
    server log and on the platform route's response.
    """
    error_code = report.tenant_reason() if tenant_visible else report.reason
    return report.to_audit(tenant_visible=tenant_visible), error_code


def _revocation_outcome(report: MediaRevocationReport) -> AuditOutcome:
    """Audit outcome of a takedown/release, given what happened to the media URLs.

    The action itself succeeded (the database row is the source of truth every read surface
    gates on), so it is never ``FAILURE``. An incomplete revocation or restore is
    ``PARTIAL``, with ``report.reason`` as the error code, so it is never counted among the
    clean successes.
    """
    return AuditOutcome.SUCCESS if report.complete else AuditOutcome.PARTIAL


def lock_and_authorize(
    db: Session,
    file: MediaFile,
    *,
    actor: TakedownActor,
    event_type: AuditEventType,
    check: Callable[[TakedownActor, MediaFile], None],
    source_ip: str,
    user_agent: str,
) -> TakedownOrigin | None:
    """Lock ``file``'s row, then decide whether ``actor`` may act on it.

    The lock makes the authority decision and the write one atomic step: two actors
    racing to escalate or to release see each other's committed state, not a stale
    copy. The check runs BEFORE any mutation or storage side effect, so a refusal
    leaves the row, the object tags, the corpus version and the owner untouched; the
    only trace is one ``FAILURE`` audit event.

    Returns:
        The origin that held the file before this action (``None`` if nobody did).

    Raises:
        TakedownRefusedError: The actor's authority does not cover the action.
    """
    db.refresh(file, with_for_update=True)
    try:
        check(actor, file)
    except TakedownRefusedError as refusal:
        audit_takedown(
            event_type,
            actor=actor,
            file=file,
            source_ip=source_ip,
            user_agent=user_agent,
            extra={"refused": True},
            outcome=AuditOutcome.FAILURE,
            error_code=refusal.code,
        )
        raise
    return current_origin(file)


def quarantine_file(
    db: Session,
    file: MediaFile,
    *,
    actor: TakedownActor,
    reason: str,
    notice: TakedownNotice | None = None,
    operator_action_reason: str | None = None,
    legal_hold: bool = True,
    source_ip: str = "",
    user_agent: str = "",
) -> MediaFile:
    """Take a file down: mark it quarantined, set the legal-hold, and audit.

    Idempotent — re-quarantining an already-held file just refreshes the reason
    and timestamp. The processing ``status`` is overwritten with
    ``QUARANTINED`` for display, but the authoritative ``is_quarantined`` flag is
    what gates access; ``release_file`` restores the file to a servable state.
    The owner gets a best-effort §512(g) notice (:func:`notify_owner_takedown`).

    **Authority (issue #1253):** ``actor.authority`` is recorded in
    ``takedown_origin``. A platform actor may always act, and taking down a file an
    organization holds escalates it to ``platform``; an organization actor is
    refused (:class:`TakedownRefusedError`, nothing changed) on a file the operator
    holds. See :mod:`app.services.takedown.takedown_authority` for the full table.

    **Notice record (issue #1254):** every takedown is linked to a ``takedown_notice``,
    in the same transaction as the flags. Pass either ``notice`` (a recorded legal notice)
    or ``operator_action_reason`` (the explicit "no notice" reason, which creates an
    ``operator_action`` notice); neither or both is a ``ValueError`` before anything is
    touched. If the link cannot be written the flags are rolled back, so a quarantined
    file without a record cannot exist.

    **Presigned-URL revocation (issue #907, FIXED):** browser-facing GET presigns
    (``GET /api/files/{uuid}/stream-url`` and the thumbnail/download equivalents) are
    signed by a dedicated, least-privilege MinIO service-account identity
    (``storage_presign_identity``) whose policy Denies ``s3:GetObject`` on any object
    carrying the ``STORAGE_QUARANTINE_TAG_KEY`` tag this function sets. A URL minted
    BEFORE this call 403s the instant the tag lands — same URL, no re-mint needed.
    On native S3 the enforcer is the operator-attached bucket-policy Deny instead. The
    takedown never fails because revocation did: if a tag write is refused (on S3, an app
    identity without ``s3:GetObjectTagging``/``s3:PutObjectTagging``) or nothing enforces
    the tag (no presign identity, no bucket policy), the file is still quarantined and
    ``file.media_revocation`` says what did not happen and why (``media_revocation``
    module). It also cannot un-download bytes a client already fetched before the tag
    landed. See ``docs/security/abuse-and-takedown.md`` for the full writeup, the admin-review 403
    consequence, and the S3-operator bucket-policy equivalent.

    Args:
        db: Database session.
        file: The media file to take down.
        actor: Who is acting and with which authority (``quarantined_by`` + audit).
        reason: Free-text takedown reason shown to the owner (DMCA notice ref, AUP clause).
        notice: The recorded notice this takedown acts on (XOR ``operator_action_reason``).
        operator_action_reason: Why the operator acted with no notice (XOR ``notice``).
        legal_hold: Also place a legal-hold on the row + S3 object (default True).
        source_ip / user_agent: Request metadata for the audit event.
        source_ip: Client IP address, recorded on the audit event.
        user_agent: Client user agent, recorded on the audit event.

    Returns:
        The updated (committed) media file. Carries two non-persisted attributes (not DB
        columns — storage-plane side effects, not app state): ``media_revocation`` (the
        :class:`MediaRevocationReport`) and ``presign_revoked`` (its ``complete``: every
        object tagged AND an enforcer in place).

    Raises:
        TakedownRefusedError: The actor may not take this file down.
        ValueError: Neither or both of ``notice`` / ``operator_action_reason`` were given.
        TakedownNoticeError: The notice was already closed for this file.
    """
    if (notice is None) == (operator_action_reason is None):
        raise ValueError("quarantine needs exactly one of notice or operator_action_reason")
    previous_origin = lock_and_authorize(
        db,
        file,
        actor=actor,
        event_type=AuditEventType.ADMIN_FILE_QUARANTINE,
        check=assert_may_quarantine,
        source_ip=source_ip,
        user_agent=user_agent,
    )
    previous_reason = file.quarantine_reason
    file.is_quarantined = True
    file.quarantine_reason = reason
    quarantined_at = datetime.now(UTC)
    file.quarantined_at = quarantined_at
    file.quarantined_by = actor.user.id
    file.takedown_origin = actor.authority.value
    # Preserve the true prior status ONCE (re-quarantine must not overwrite it
    # with QUARANTINED) so release can restore the file's actual state.
    if file.status != FileStatus.QUARANTINED:
        file.pre_quarantine_status = (
            file.status.value if hasattr(file.status, "value") else str(file.status)
        )
    _show_quarantined(file)
    if legal_hold:
        file.legal_hold = True

    # The record goes in BEFORE the first commit: written afterwards it could fail alone
    # and leave a quarantined file with no notice, which is what the record exists to forbid.
    try:
        link = record_quarantine(
            db,
            file,
            actor=actor,
            notice=notice,
            operator_action_reason=operator_action_reason,
            reason=reason,
            legal_hold=legal_hold,
            when=quarantined_at,
        )
        link_uuid, notice_uuid = str(link.uuid), str(link.notice.uuid)
    except Exception:
        db.rollback()
        raise

    db.commit()
    db.refresh(file)
    media = MediaSnapshot.of(file)
    file_id = int(file.id)
    availability = index_availability(file)
    tenant_visible = file.organization_id is not None
    # End the transaction ``refresh`` opened: storage round trips follow, and they read the
    # snapshot rather than the (now expired) row.
    db.commit()

    # The index learns the takedown in place (``availability: quarantined``), so search,
    # facets, chat retrieval and speaker matching drop the file inside the query itself. Never
    # raises: a failed stamp dispatches a reconcile, and the takedown stays committed.
    restamp({file_id: availability})

    # A takedown changes what the searchable/chat-retrievable corpus may serve —
    # exactly the event `bump_corpus_version` exists for (its own docstring names
    # this scenario). The index stamp above and the per-request post-filters
    # (`exclude_unavailable`, `_drop_quarantined_search_hits`, chat's quarantine
    # visibility rule) are the actual enforcement; this only stops a cached page/retrieval from outliving
    # them for the rest of its TTL. Never raises by construction — no try/except.
    from app.services.chat.retrieval_cache import bump_corpus_version

    bump_corpus_version()

    # Best-effort storage legal-hold (DB flag is the source of truth).
    if legal_hold and media.storage_path:
        from app.services.storage.object_controls import set_object_legal_hold

        # Advisory and never raises; it logs its own failure and returns False.
        set_object_legal_hold(media.storage_path, True)

    # Presigned-URL revocation (issue #907): every object a URL can be minted for (the
    # original, thumbnail and playback rendition; the rendition is not under legal hold, it
    # is a regenerable copy), independent of `legal_hold`. A failure does not undo the
    # takedown (`media_revocation`'s module docstring has that decision); it is reported on
    # the response, in the audit event and as an ERROR, never as a clean success.
    revocation = settle_file(media, _quarantined_reader(db, file_id))
    revocation_audit, revocation_error = _audit_revocation(
        revocation, tenant_visible=tenant_visible
    )
    # The engine's playback cache holds the original and transcoded segments; the request path is
    # already closed by the per-request availability check, this removes the bytes.
    queue_playback_purge(media.uuid)

    # Non-persisted (not DB columns — see the TYPE_CHECKING-only declaration on MediaFile):
    # the quarantine endpoints read these off the returned object.
    file.media_revocation = revocation
    file.presign_revoked = revocation.complete

    extra: dict = {
        "reason": reason,
        "legal_hold": bool(legal_hold),
        "presign_revoked": revocation.complete,
        "media_revocation": revocation_audit,
        "previous_origin": previous_origin.value if previous_origin else None,
        "notice_uuid": notice_uuid,
        "link_uuid": link_uuid,
    }
    if previous_reason is not None:
        # An escalation or refresh overwrites the reason; the earlier one survives here.
        extra["previous_reason"] = previous_reason
    audit_takedown(
        AuditEventType.ADMIN_FILE_QUARANTINE,
        actor=actor,
        file=file,
        source_ip=source_ip,
        user_agent=user_agent,
        extra=extra,
        outcome=_revocation_outcome(revocation),
        error_code=revocation_error,
    )
    # The reason is recorded in the audit event and the notice record, not in the log.
    logger.info(f"File {file.id} ({file.uuid}) quarantined by {actor.role_label} {actor.user.id}")
    notify_owner_takedown(file, reason=reason, origin=actor.authority, link_uuid=link_uuid, db=db)
    return file


def release_file(
    db: Session,
    file: MediaFile,
    *,
    actor: TakedownActor,
    restore_status: FileStatus | None = None,
    clear_legal_hold: bool = True,
    reason: str | None = None,
    source_ip: str = "",
    user_agent: str = "",
) -> MediaFile:
    """Release a quarantined file: clear the flag, optionally lift the hold, audit.

    Restores access for normal users. The display status goes back to the
    file's recorded ``pre_quarantine_status`` (captured at takedown time);
    ``restore_status`` overrides it when the caller knows better, and
    ``COMPLETED`` is the last-resort fallback for rows quarantined before the
    prior status was recorded (pre-v371). The owner gets a best-effort
    access-restored notice (:func:`notify_owner_release`).

    **Authority (issue #1253):** a platform actor may release anything; an
    organization actor may release only what an organization holds and is refused
    (:class:`TakedownRefusedError`, nothing changed) on a platform takedown. The
    recorded origin survives a release that keeps the legal hold and is cleared once
    nothing holds the file.

    **Presigned-URL revocation (issue #907):** this is the dangerous edge of that
    mechanism. Clearing the ``STORAGE_QUARANTINE_TAG_KEY`` tag is what restores the
    file's ALREADY-MINTED presigned URL to working — but also what a BRAND NEW
    presigned URL needs: a still-tagged object 403s a freshly signed URL too
    (measured). So the untag is retried (``media_revocation.restore_media``) before
    giving up, and a final failure logs at ERROR (not the legal-hold sibling's
    WARNING) and is surfaced as ``file.presign_tag_cleared = False`` — a file released
    in the DB but left permanently unplayable until the tag is cleared.

    Args:
        db: Database session.
        file: The quarantined media file.
        actor: Who is acting and with which authority (for the audit trail).
        restore_status: Explicit status override (default: the recorded prior status).
        clear_legal_hold: Also lift the DB + S3 legal-hold (default True).
        reason: Optional free-text release reason, recorded in the audit event and as the
            outcome note on every notice link the release closes.
        source_ip / user_agent: Request metadata for the audit event.
        source_ip: Client IP address, recorded on the audit event.
        user_agent: Client user agent, recorded on the audit event.

    Returns:
        The updated (committed) media file. Carries two non-persisted attributes (not DB
        columns): ``media_revocation`` (the :class:`MediaRevocationReport`) and
        ``presign_tag_cleared`` (its ``complete``: the tag is gone from every object).

    Raises:
        TakedownRefusedError: The actor may not release this file.
    """
    previous_origin = lock_and_authorize(
        db,
        file,
        actor=actor,
        event_type=AuditEventType.ADMIN_FILE_RELEASE,
        check=assert_may_release,
        source_ip=source_ip,
        user_agent=user_agent,
    )
    # Close the notice links in the same commit as the flags, copying nothing from the live
    # columns (they are wiped just below; the link already holds the reason it was shown).
    closed_links = close_links_on_release(db, file, note=reason, when=datetime.now(UTC))
    file.is_quarantined = False
    file.quarantine_reason = None
    file.quarantined_at = None
    file.quarantined_by = None
    if file.status == FileStatus.QUARANTINED:
        if restore_status is not None:
            file.status = restore_status
        else:
            try:
                file.status = FileStatus(file.pre_quarantine_status)
            except ValueError:
                file.status = FileStatus.COMPLETED
    file.pre_quarantine_status = None
    if clear_legal_hold:
        file.legal_hold = False
    elif any(link.legal_hold_placed for link in closed_links):
        # "Keep the hold" is the operator's explicit choice; a removal in progress may have lifted
        # the takedown's flag a moment ago (takedown_removal), and the release must not turn that
        # into losing the hold. A takedown that placed none gets none.
        file.legal_hold = True
    remaining_origin = origin_after_release(file)
    file.takedown_origin = remaining_origin.value if remaining_origin else None

    db.commit()
    db.refresh(file)
    media = MediaSnapshot.of(file)
    file_id = int(file.id)
    availability = index_availability(file)
    tenant_visible = file.organization_id is not None
    lift_object_lock = bool(clear_legal_hold and media.storage_path and not is_held(file))
    # End the read transaction before the storage round trips below (see quarantine_file).
    db.commit()

    # Un-stamp the index from the row (``available``, or ``trashed`` for a file released while
    # in the trash); see quarantine_file.
    restamp({file_id: availability})

    # Release also changes what the corpus may serve (the file is servable
    # again) — same reasoning as the bump in `quarantine_file`. Never raises.
    from app.services.chat.retrieval_cache import bump_corpus_version

    bump_corpus_version()

    # The object lock mirrors "held by ANYONE": releasing the platform's hold must not lift it
    # while an organization hold still covers the file (issue #1276).
    if lift_object_lock and media.storage_path:
        from app.services.storage.object_controls import set_object_legal_hold

        # Advisory and never raises; it logs its own failure and returns False.
        set_object_legal_hold(media.storage_path, False)

    # Presigned-URL untag (issue #907), retried — see this function's docstring for why a
    # failure here is worse than the legal-hold sibling's. Independent of
    # `clear_legal_hold`, mirroring quarantine_file's tag-on being independent of `legal_hold`.
    restoration = settle_file(media, _quarantined_reader(db, file_id))
    restoration_audit, restoration_error = _audit_revocation(
        restoration, tenant_visible=tenant_visible
    )

    # Non-persisted (not DB columns — see the TYPE_CHECKING-only declaration on MediaFile):
    # the release endpoints read these off the returned object.
    file.media_revocation = restoration
    file.presign_tag_cleared = restoration.complete

    extra: dict = {
        "cleared_legal_hold": bool(clear_legal_hold),
        "presign_tag_cleared": restoration.complete,
        "media_revocation": restoration_audit,
        "previous_origin": previous_origin.value if previous_origin else None,
    }
    if reason:
        extra["reason"] = reason
    if closed_links:
        extra["link_uuids"] = [str(link.uuid) for link in closed_links]
    audit_takedown(
        AuditEventType.ADMIN_FILE_RELEASE,
        actor=actor,
        file=file,
        source_ip=source_ip,
        user_agent=user_agent,
        extra=extra,
        outcome=_revocation_outcome(restoration),
        error_code=restoration_error,
    )
    logger.info(
        f"File {file.id} ({file.uuid}) released from quarantine by "
        f"{actor.role_label} {actor.user.id}"
    )
    notify_owner_release(file, link_uuid=str(closed_links[0].uuid) if closed_links else None, db=db)

    # Lifting a hold can UNBLOCK a GDPR erasure (issue #442). An Art. 17 request that
    # hit this file was deferred, not abandoned — ``_purge_files`` skipped it under
    # Art. 17(3)(e) and, because ``media_file.user_id`` is a NO ACTION FK, the whole
    # account survived with it. Until this call existed, releasing the hold ended the
    # only justification for that retention and nothing noticed: the deferral became
    # permanent non-compliance. Dispatch only — the sweep decides which entries are now
    # finishable, and it runs on a schedule regardless, so a failed dispatch delays the
    # completion rather than losing it.
    if clear_legal_hold:
        from app.tasks.privacy.erasure_reconciliation import notify_hold_released

        notify_hold_released(file)

    # Work held back while the file was quarantined restarts now (D-046): see release_restart.
    from app.services.takedown.release_restart import restart_if_left_pending
    from app.services.takedown.release_restart import restart_released_content

    if not restart_if_left_pending(db, file):
        restart_released_content(file)
    return file
