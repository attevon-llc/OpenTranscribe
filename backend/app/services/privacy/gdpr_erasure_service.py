"""GDPR / right-to-erasure service — edition-neutral core capability.

The legacy ``user.deleted`` / ``organization.deleted`` paths only *deactivated*
(set ``is_active = False``), which is a data **freeze**, not the **erasure** GDPR
Art. 17 requires. This module provides the real cascade: object storage, the
relational rows, AND — critically — the **OpenSearch voiceprint indices**, which
hold biometric data (speaker embeddings) and are NOT reachable by a Postgres
``ON DELETE CASCADE``.

What gets erased
----------------
For a **user** (``erase_user``) or an **organization** (``erase_organization``):

1. **Object storage (S3 / MinIO):** every media file's original, thumbnail, and
   regenerable derived cache — via the canonical per-file destroy
   ``purge_media_file`` (the same single source of truth every delete path uses).
2. **Relational rows:** media files, transcript segments, speakers, speaker
   profiles, collections, comments, tags, prompts, user settings, etc. Per-file
   children go via ``purge_media_file``'s CASCADE; remaining owner-scoped rows
   (speaker profiles, collections) are deleted explicitly; for a *user* erasure
   the ``user`` row itself is finally deleted, whose FK CASCADEs sweep the rest.
3. **OpenSearch voiceprint / biometric indices:** a ``delete_by_query`` on the
   speaker indices (v3 + v4 + alias) scoped by ``user_id`` (user erasure) or
   ``organization_id`` (org erasure) removes any speaker/profile embedding doc
   not already swept by the per-file cleanup. This is the biometric-data
   guarantee the per-file path alone cannot make for orphaned docs.

The ledger (issue #442)
-----------------------
Every call opens a row in ``erasure_ledger`` **before** it destroys anything and
closes it afterwards (``services/erasure_ledger_service``). That row is what makes
three otherwise-invisible things work, and none of them existed before:

* **Art. 30 demonstrability.** The erasure used to leave a summary dict and a log
  line. The ledger entry is the durable record, and its ``uuid`` comes back in
  ``summary["ledger_uuid"]`` as a receipt.
* **Deferred work is finished.** A legal hold makes the erasure ``deferred``, and
  ``tasks/erasure_reconciliation`` re-runs it — on a schedule, and immediately when
  ``takedown_service.release_file`` lifts the hold. Before, the deferral was simply
  forgotten and the retention became permanent.
* **A restore cannot quietly undo an erasure.** The same sweep re-checks completed
  entries against the live schema and re-erases a subject that a restored dump
  brought back.

**What the ledger must never hold is the data it records the destruction of** —
see ``models/erasure``'s docstring. The table has no free-text column at all, and
this module passes it surrogate keys and integer counters only, never
``user.email``, never a filename, and never ``summary["errors"]``.

SLA
---
**30-day completion** (GDPR Art. 12(3) "without undue delay and in any event
within one month"). This service runs the erasure synchronously and is the
callable the cloud ``user.deleted`` / ``organization.deleted`` webhooks invoke;
the webhook handler is responsible only for *enqueueing* the call within the
window. The deadline is stamped on the ledger entry as ``sla_due_at``, so it is a
value something can be measured against rather than a constant echoed into a
response. The operation is **idempotent** (re-running on an already-erased subject
is a no-op that returns zeroed counters) and writes an ``admin.user.delete``
audit event on completion so the erasure itself is on the compliance trail.

Partial erasure
---------------
An erasure that could not destroy every copy is reported as one. One failing
store never aborts the others — the relational and storage deletions are the
legally-binding ones and must proceed — but every failure lands in
``summary["errors"]``, ``summary["complete"]`` goes False, and the audit event
is ``PARTIAL`` instead of ``SUCCESS``. This covers the object store, the
transcript document, the ``transcript_chunks`` RAG index, summaries, and the
voiceprint indices alike. Reporting a partial erasure as complete is worse than
a loud failure: the DB rows that identify *what* to re-delete are already gone.

Community-edition invariance
----------------------------
``erase_organization`` is only reachable with orgs present; in the
self-host/community edition ``organization_id`` is NULL everywhere, so the
org path never triggers. ``erase_user`` works in both editions (the speaker
``delete_by_query`` simply matches the user's personal docs).

Layout
------
The per-store steps live in ``gdpr_erasure_steps`` (relational rows, object storage, the
outcome rule) and ``gdpr_voiceprint_erasure`` (the OpenSearch speaker indices). They are
imported here by name and called through this module's globals, which is where tests patch
them; the ORDER of the steps is defined only by the ``erase_*`` functions below.
"""

import logging
from datetime import datetime
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.token_service import token_service
from app.models.chat import ChatConversation
from app.models.collection import Collection
from app.models.custom_vocabulary import CustomVocabulary
from app.models.erasure import ErasureLedgerEntry
from app.models.hidden_media import UserHiddenMedia
from app.models.media import Comment
from app.models.media import MediaFile
from app.models.media import Task
from app.models.organization import Organization
from app.models.organization import OrganizationMembership
from app.models.prompt import SummaryPrompt
from app.models.prompt import UserSetting
from app.models.speaker import SpeakerCollection
from app.models.speaker import SpeakerProfile
from app.models.tag import Tag
from app.models.user import User
from app.models.watch_source import WatchSource
from app.services.erasure_receipt import flow as receipt_flow
from app.services.erasure_receipt.capture_queries import held_voices
from app.services.erasure_receipt.destroy_extras import erase_extras
from app.services.erasure_receipt.measure import Measurement
from app.services.erasure_receipt.types import Captured
from app.services.erasure_receipt.types import ErasureScope
from app.services.privacy import erasure_ledger_service as ledger
from app.services.privacy.erasure_org_member_rerun import acquired_after
from app.services.privacy.erasure_org_member_rerun import owned_since
from app.services.privacy.gdpr_erasure_steps import _actor_kind
from app.services.privacy.gdpr_erasure_steps import _deletable_profiles
from app.services.privacy.gdpr_erasure_steps import _delete_comments_deferring_held
from app.services.privacy.gdpr_erasure_steps import _delete_owner_scoped_rows
from app.services.privacy.gdpr_erasure_steps import _delete_profiles
from app.services.privacy.gdpr_erasure_steps import _erase_avatar_objects
from app.services.privacy.gdpr_erasure_steps import _purge_files
from app.services.privacy.gdpr_erasure_steps import _resolve_outcome
from app.services.privacy.gdpr_voiceprint_erasure import _erase_speaker_voiceprints

logger = logging.getLogger(__name__)

# GDPR Art. 12(3): erasure must complete within one month of the request. Re-exported
# from the ledger service, which stamps every entry's `sla_due_at` with it — two
# independent copies of the deadline is how the reported SLA and the measured one drift.
ERASURE_SLA_DAYS = ledger.ERASURE_SLA_DAYS


def _void_upgrade_reviews(
    db: Session,
    summary: dict[str, Any],
    *,
    user_id: int | None = None,
    organization_id: int | None = None,
) -> None:
    """Close the subject's open voiceprint-upgrade reviews, so none can re-embed an erased voice.

    Its own commit; a failure is recorded in ``summary["errors"]`` (a fixed text) and never
    raised, like every other step of an erasure. The receipt counts the open reviews left
    (``pg.speaker_identity_review.open``), so a failed close, or a review written after it,
    is a residual: the ledger entry stays deferred and the reconciliation sweep runs the
    erasure, and this step, again.
    """
    from sqlalchemy.exc import SQLAlchemyError

    from app.services.voiceprint_upgrade import repository as upgrade_repo

    try:
        summary["upgrade_reviews_voided"] = upgrade_repo.void_open_reviews_of_owner(
            db, user_id=user_id, organization_id=organization_id
        )
        db.commit()
    except SQLAlchemyError as e:
        db.rollback()
        summary["errors"].append(
            {
                "stage": "upgrade_reviews",
                "error": f"upgrade review void failed ({type(e).__name__})",
            }
        )
        logger.exception("erasure: voiding voiceprint-upgrade reviews failed")


def _count_legal_acceptances(db: Session, user_id: int) -> int:
    """Acceptance rows the user delete will pseudonymise rather than remove (v451)."""
    from app.models.legal_acceptance import LegalAcceptance

    return int(
        db.query(func.count(LegalAcceptance.id)).filter(LegalAcceptance.user_id == user_id).scalar()
        or 0
    )


def _new_summary(subject: str, subject_id: int) -> dict[str, Any]:
    return {
        "subject": subject,
        "subject_id": subject_id,
        "media_files_deleted": 0,
        "speaker_profiles_deleted": 0,
        "speaker_collections_deleted": 0,
        "collections_deleted": 0,
        "tags_deleted": 0,
        "comments_deleted": 0,
        "tasks_deleted": 0,
        "hidden_media_deleted": 0,
        "chat_conversations_deleted": 0,
        # Assistant answers in ANY account's chat emptied because they drew on an erased file.
        "chat_messages_withdrawn": 0,
        # Only the org-member path fills these: the account-wide path reaches the same
        # rows through the `user` row's FK CASCADE, so they legitimately stay 0 there.
        "prompts_deleted": 0,
        "user_settings_deleted": 0,
        "custom_vocabularies_deleted": 0,
        "watch_sources_deleted": 0,
        "voiceprints_deleted": 0,
        # Open voiceprint-upgrade reviews closed so none can re-embed an erased voice.
        "upgrade_reviews_voided": 0,
        "users_deleted": 0,
        # Legal acceptance records are KEPT, pseudonymised by the database (v451,
        # trg_legal_acceptance_guard), under Art. 17(3)(e). Counted, never deleted here.
        "legal_acceptances_pseudonymised": 0,
        "legal_holds_skipped": 0,
        "errors": [],
        "complete": True,
        "sla_days": ERASURE_SLA_DAYS,
        "already_erased": False,
        # The receipt. A caller that scripts against the API gets a reference it can
        # quote back — and, more to the point, the erasure now has an identity that
        # outlives the request, which is what Art. 30 demonstrability needs.
        "ledger_uuid": None,
    }


def erase_user(
    db: Session,
    user_id: int,
    *,
    actor_user_id: int | None = None,
    actor_email: str | None = None,
    ledger_entry: ErasureLedgerEntry | None = None,
) -> dict[str, Any]:
    """Permanently erase ALL of a user's personal data (GDPR Art. 17).

    Account-wide: cascades object storage, OpenSearch transcript + voiceprint
    docs, and the relational rows across EVERY scope the user owns (personal
    and all orgs), then deletes the ``user`` row (FK CASCADEs sweep settings,
    comments, MFA, refresh tokens, memberships, etc.). Because the blast
    radius crosses tenant boundaries, this callable is reserved for the data
    subject's own deletion flow (the cloud ``user.deleted`` webhook — the user
    deleted their IdP account) and platform super-admins. Org admins get the
    org-scoped :func:`erase_org_member_data` instead.

    ``actor_*`` identifies WHO invoked the erasure for the audit trail
    (``None`` = the data subject via the deletion webhook). Idempotent: a
    missing user returns ``already_erased=True`` with zeroed counters. Never
    raises — errors are collected in ``summary["errors"]``, and anything left in
    that list makes ``summary["complete"]`` False and audits PARTIAL. Files under
    an active legal hold are skipped (Art. 17(3)(e)) and reported. SLA: data
    erased within :data:`ERASURE_SLA_DAYS` days of the request, measured against
    the ledger entry's ``sla_due_at``.

    ``ledger_entry`` is passed by ``tasks/erasure_reconciliation`` when it retries a
    deferred erasure, so the retry UPDATES the original entry instead of opening a
    second one — an SLA clock that restarted on every sweep tick would never expire.
    A first-time caller leaves it ``None`` and one is opened here.

    **The ledger row is committed before anything is destroyed.** A worker that dies
    part-way leaves a ``pending`` entry the sweep picks up; recording only on the way
    out would leave the crash — the case that most needs a record — with none.
    """
    summary = _new_summary("user", user_id)

    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        summary["already_erased"] = True
        logger.info(f"erase_user: user {user_id} not present — idempotent no-op")
        if ledger_entry is not None:
            ledger.record_outcome(db, ledger_entry, summary)
            summary["ledger_uuid"] = str(ledger_entry.uuid)
        return summary

    email = str(user.email)

    if ledger_entry is None:
        ledger_entry = ledger.record_request(
            db,
            subject_type="user",
            subject_user_id=user_id,
            subject_user_uuid=user.uuid,
            actor_kind=_actor_kind(actor_user_id, staff_role="super_admin"),
            actor_user_id=actor_user_id,
        )

    scope = ErasureScope("user", user_id=user_id)
    captured, before = receipt_flow.begin(db, scope)

    files = db.query(MediaFile).filter(MediaFile.user_id == user_id).all()
    _purge_files(db, files, summary)
    avatar_paths = _delete_owner_scoped_rows(db, user_id, summary)
    _erase_avatar_objects(avatar_paths, summary["errors"])
    _void_upgrade_reviews(db, summary, user_id=user_id)

    summary["voiceprints_deleted"] = _erase_speaker_voiceprints(
        user_id=user_id, keep_ids=held_voices(db, scope).doc_ids(), errors=summary["errors"]
    )

    if summary["legal_holds_skipped"]:
        # The account row survives because it HAS to: ``media_file.user_id`` is a plain
        # NO ACTION foreign key, so `DELETE FROM "user"` raises while a held file
        # exists. Art. 17(3)(e) justifies retaining the FILE; retaining the account
        # (credentials, MFA secrets, tokens) is a side effect of the FK, not of the
        # exemption — see the ledger note in this module's docstring for what is and
        # is not covered. The ledger entry below is what makes it temporary.
        logger.warning(
            f"erase_user({user_id}): {summary['legal_holds_skipped']} file(s) under "
            "legal hold were preserved; user row retained until holds release."
        )
    else:
        ledger_entry_id = ledger_entry.id if ledger_entry is not None else None
        try:
            subject_uuid = str(user.uuid)
            pseudonymised = _count_legal_acceptances(db, user.id)
            db.delete(user)
            db.commit()
            summary["users_deleted"] = 1
            # An erased account's open sockets would otherwise outlive it.
            token_service.stamp_user_revocation_epoch(subject_uuid)
            summary["legal_acceptances_pseudonymised"] = pseudonymised
        except Exception as e:  # record, don't raise
            db.rollback()
            # `summary` is returned straight out of this function and becomes the
            # response body of POST /admin/gdpr/erase-user/{uuid} (admin.py:2527), so
            # only authored facts may go in it. A SQLAlchemy error here quotes the whole
            # failing statement, the bound parameters, and the constraint/table names
            # (`Key (user_id)=(42) is still referenced from table "media_file"`) — SQL
            # fragments are exactly the class #914 exists to keep out of a response. The
            # subject id, which is what makes the failure actionable, is kept.
            summary["errors"].append(
                {"user_id": user_id, "error": f"user row delete failed ({type(e).__name__})"}
            )
            logger.exception(f"erase_user: failed to delete user row {user_id}")
            # db.rollback() expires every object the session was tracking, including
            # `ledger_entry` — opened and COMMITTED independently by record_request
            # before anything was destroyed, so this rollback cannot have undone it,
            # but the in-memory instance is now stale. Without re-fetching it,
            # `ledger.record_outcome` below raises ObjectDeletedError on its first
            # attribute read, turning a PARTIAL erasure into an unhandled exception —
            # breaking this function's own "never raises" docstring promise, exactly
            # the class of bug this module exists to not have (see its own "Partial
            # erasure" section).
            if ledger_entry_id is not None:
                ledger_entry = (
                    db.query(ErasureLedgerEntry)
                    .filter(ErasureLedgerEntry.id == ledger_entry_id)
                    .first()
                )

    erase_extras(scope, captured, summary["errors"])
    receipt_flow.finish(db, ledger_entry, scope, captured, before, summary)

    audit_logger.log(
        event_type=AuditEventType.ADMIN_USER_DELETE,
        outcome=_resolve_outcome(summary),
        # issue #443, closed by the decision recorded on #828: ``user_id``/
        # ``username`` are ALWAYS the ACTOR and ``target_user_id``/
        # ``target_username`` are ALWAYS the ERASED SUBJECT, top-level and typed,
        # across every ``ADMIN_USER_DELETE`` emitter — this one, its two siblings
        # below, and the ledger's bracketing pair. This record used to key
        # ``user_id``/``username`` on the TARGET specifically because it survives
        # the account, which gave one event type two opposite meanings for one
        # field across a single three-record sequence (the ledger's two records
        # kept the subject there too, so within THIS sequence the fields agreed —
        # but ``erase_org_member_data``'s sequence disagreed, because its own
        # record already put the actor there). ``user_id`` is ``None`` for the
        # data-controller webhook path, which genuinely has no human actor; it is
        # never backfilled with the subject or a placeholder.
        user_id=actor_user_id,
        username=actor_email,
        target_user_id=user_id,
        target_username=email,
        details={
            "action": "gdpr_erasure",
            # A NARRATIVE marker, not an attribution field — the attribution is the
            # top-level fields above. This distinguishes "no operator, the data
            # subject deleted their own IdP account" from a staff action that
            # merely omitted its actor.
            "actor_email": actor_email or "data-subject-webhook",
            **{
                k: summary[k]
                for k in (
                    "media_files_deleted",
                    "speaker_profiles_deleted",
                    "voiceprints_deleted",
                    "users_deleted",
                    "legal_acceptances_pseudonymised",
                    "legal_holds_skipped",
                )
            },
        },
    )
    ledger.record_outcome(db, ledger_entry, summary)
    if ledger_entry is not None:
        summary["ledger_uuid"] = str(ledger_entry.uuid)
    logger.info(f"erase_user({user_id}) complete: {summary}")
    return summary


def erase_org_member_data(
    db: Session,
    user_id: int,
    org_id: int,
    *,
    actor_user_id: int | None = None,
    actor_email: str | None = None,
    ledger_entry: ErasureLedgerEntry | None = None,
    created_before: datetime | None = None,
) -> dict[str, Any]:
    """Erase ONE member's data WITHIN ONE organization (org-admin scope).

    The org-admin variant of erasure: destroys only the target's rows stamped
    with ``org_id`` — org media files, org-scoped speaker profiles and speaker
    collections, prompts, settings, vocabulary and watch sources, the comments and
    tasks they authored on the tenant's files, and the (user, org) voiceprint docs.
    The org's media collections and tags they created are the tenant's, so they
    stay, de-attributed (v420/v422). The
    target's personal-scope data, other orgs' data, and the ``user`` row itself
    are untouched: an org admin has authority over their tenant's data, never
    over the person's account. Full account erasure remains :func:`erase_user`
    (data subject / platform super-admin only).

    Four of those row types were missing until issue #442 — ``SummaryPrompt``,
    ``UserSetting``, ``CustomVocabulary`` and ``WatchSource`` all carry an
    ``organization_id`` and were swept by the account-wide path but not by this
    one. ``WatchSource`` is the one that mattered: it stores **SMB/S3
    credentials**, so an org-scoped erasure left the tenant holding the erased
    member's encrypted secrets.

    Idempotent and never raises; legal-hold files are skipped and reported, and
    the request is recorded in the erasure ledger (``ledger_entry`` is passed by
    the reconciliation sweep when retrying — see :func:`erase_user`).

    ``created_before`` makes this the automatic re-run after a restore: only rows (and
    voiceprint documents) created at or before that instant are erased, so what the member
    legitimately created after the original erasure is untouched. A restore can only bring back
    rows that existed before the erasure, so the cutoff loses nothing. ``None`` is the direct
    request and erases everything. A time-bounded run takes no erasure receipt: the receipt
    measures the whole scope, which rightly still holds the newer rows. "Created" is when the
    member got the row (``erasure_org_member_rerun.owned_since``): content an organization handed
    to them after the erasure is theirs since then, and its voiceprint documents are kept by id.
    """
    summary = _new_summary("org_member", user_id)
    summary["organization_id"] = org_id

    user = db.query(User).filter(User.id == user_id).first()
    email = str(user.email) if user else None
    org = db.query(Organization).filter(Organization.id == org_id).first()

    if ledger_entry is None:
        ledger_entry = ledger.record_request(
            db,
            subject_type="org_member",
            subject_user_id=user_id,
            subject_user_uuid=user.uuid if user else None,
            subject_organization_id=org_id,
            subject_organization_uuid=org.uuid if org else None,
            actor_kind=_actor_kind(actor_user_id, staff_role="org_admin"),
            actor_user_id=actor_user_id,
        )

    scope = ErasureScope("org_member", user_id=user_id, organization_id=org_id)
    captured: Captured | None = None
    before: Measurement | None = None
    if created_before is None:
        captured, before = receipt_flow.begin(db, scope)

    file_query = db.query(MediaFile).filter(
        MediaFile.user_id == user_id, MediaFile.organization_id == org_id
    )
    if created_before is not None:
        file_query = file_query.filter(owned_since(MediaFile, "upload_time") <= created_before)
    files = file_query.all()
    _purge_files(db, files, summary)

    profile_query = db.query(SpeakerProfile).filter(
        SpeakerProfile.user_id == user_id, SpeakerProfile.organization_id == org_id
    )
    if created_before is not None:
        profile_query = profile_query.filter(
            owned_since(SpeakerProfile, "created_at") <= created_before
        )
    profiles = _deletable_profiles(db, profile_query, summary)
    avatar_paths = _delete_profiles(db, profiles, summary)

    # The member's collections in this org are the TENANT's, shared by every
    # member and holding colleagues' files (v422): they stay, de-attributed.
    collection_query = db.query(Collection).filter(
        Collection.user_id == user_id, Collection.organization_id == org_id
    )
    if created_before is not None:
        collection_query = collection_query.filter(
            owned_since(Collection, "created_at") <= created_before
        )
    collection_query.update({Collection.user_id: None}, synchronize_session=False)

    for model, key in (
        (SpeakerCollection, "speaker_collections_deleted"),
        # Only this member's conversations stamped with THIS org — their
        # personal-scope chats stay, exactly like their personal files.
        (ChatConversation, "chat_conversations_deleted"),
        # Added in #442. All four are org-stamped and were only ever reached by the
        # account-wide path's FK CASCADE off the `user` row — which this path never
        # deletes, by design. WatchSource carries the encrypted SMB/S3 credentials,
        # SummaryPrompt and CustomVocabulary are user-authored free text, and
        # UserSetting is a key/value store the user fills in.
        (SummaryPrompt, "prompts_deleted"),
        (UserSetting, "user_settings_deleted"),
        (CustomVocabulary, "custom_vocabularies_deleted"),
        (WatchSource, "watch_sources_deleted"),
    ):
        row_query = db.query(model).filter(
            model.user_id == user_id, model.organization_id == org_id
        )
        if created_before is not None:
            row_query = row_query.filter(owned_since(model, "created_at") <= created_before)
        for row in row_query.all():
            db.delete(row)
            summary[key] += 1

    # Comments and tasks the member authored on the TENANT's files. Neither table has
    # an `organization_id` of its own, so the tenant boundary is the file's — a
    # subquery, not a column. Rows on the member's own org files are already gone with
    # those files (MediaFile's delete-orphan cascade); what is left is what they wrote
    # on other members' org files, which no per-file pass can see.
    # The member's organization tags are the TENANT's vocabulary, on colleagues'
    # files (v420), so they stay — but no longer name the erased member.
    tag_query = db.query(Tag).filter(Tag.user_id == user_id, Tag.organization_id == org_id)
    if created_before is not None:
        tag_query = tag_query.filter(owned_since(Tag, "created_at") <= created_before)
    tag_query.update({Tag.user_id: None}, synchronize_session=False)

    org_file_ids = db.query(MediaFile.id).filter(MediaFile.organization_id == org_id).subquery()
    comment_query = db.query(Comment).filter(
        Comment.user_id == user_id, Comment.media_file_id.in_(org_file_ids.select())
    )
    task_query = db.query(Task).filter(
        Task.user_id == user_id, Task.media_file_id.in_(org_file_ids.select())
    )
    if created_before is not None:
        comment_query = comment_query.filter(Comment.created_at <= created_before)
        task_query = task_query.filter(owned_since(Task, "created_at") <= created_before)
    summary["comments_deleted"] = _delete_comments_deferring_held(db, comment_query, summary)
    summary["tasks_deleted"] = task_query.delete(synchronize_session=False)
    # The member's hide rows on the tenant's files (v465): which of the organization's
    # recordings they chose not to see is data about them, and their account outlives this.
    hidden_query = db.query(UserHiddenMedia).filter(
        UserHiddenMedia.user_id == user_id,
        UserHiddenMedia.media_file_id.in_(org_file_ids.select()),
    )
    if created_before is not None:
        hidden_query = hidden_query.filter(UserHiddenMedia.hidden_at <= created_before)
    summary["hidden_media_deleted"] = hidden_query.delete(synchronize_session=False)
    db.commit()
    _void_upgrade_reviews(db, summary, user_id=user_id, organization_id=org_id)
    _erase_avatar_objects(avatar_paths, summary["errors"])

    handed_over = (
        acquired_after(db, user_id, org_id, created_before) if created_before is not None else None
    )
    summary["voiceprints_deleted"] = _erase_speaker_voiceprints(
        user_id=user_id,
        organization_id=org_id,
        created_before=created_before,
        keep=handed_over.must_not("os.speakers") if handed_over else None,
        keep_ids=held_voices(db, scope).doc_ids(),
        errors=summary["errors"],
    )
    if captured is not None and before is not None:
        erase_extras(scope, captured, summary["errors"])
        receipt_flow.finish(db, ledger_entry, scope, captured, before, summary)

    audit_logger.log(
        event_type=AuditEventType.ADMIN_USER_DELETE,
        # Audit as the ACTING org admin (a member — visible in the org's audit
        # read); the erased member is the top-level ``target_user_id``/
        # ``target_username``, not buried in ``details`` — issue #443/#828's
        # convention, which this call already got half right (the actor was
        # always here) but the subject was not queryable on its own until now.
        # Org-stamped (#262a).
        user_id=actor_user_id,
        username=actor_email,
        target_user_id=user_id,
        target_username=email,
        organization_id=org_id,
        outcome=_resolve_outcome(summary),
        details={
            "action": "gdpr_erasure_org_member",
            "organization_id": org_id,
            **{
                k: summary[k]
                for k in (
                    "media_files_deleted",
                    "speaker_profiles_deleted",
                    "voiceprints_deleted",
                    "legal_holds_skipped",
                )
            },
        },
    )
    ledger.record_outcome(db, ledger_entry, summary)
    if ledger_entry is not None:
        summary["ledger_uuid"] = str(ledger_entry.uuid)
    logger.info(f"erase_org_member_data(user={user_id}, org={org_id}) complete: {summary}")
    return summary


def erase_organization(
    db: Session,
    org_id: int,
    *,
    actor_user_id: int | None = None,
    actor_email: str | None = None,
    ledger_entry: ErasureLedgerEntry | None = None,
) -> dict[str, Any]:
    """Permanently erase an organization's data and all member-owned org data.

    Erases every org-stamped media file, the org's voiceprint docs (by
    ``organization_id``), then each member's org-scoped profiles/collections,
    and finally deletes the ``organization`` row (membership rows CASCADE).

    Member **users are NOT deleted** — a user may belong to multiple orgs and
    retains a personal account; only the org's data and the membership links go.
    The cloud ``organization.deleted`` webhook invokes this (``actor_*`` =
    ``None``); the org-admin endpoint passes the acting admin for the audit
    trail. Idempotent and never raises; legal-hold files are skipped and
    reported. SLA: :data:`ERASURE_SLA_DAYS` days.
    """
    summary = _new_summary("organization", org_id)

    org = db.query(Organization).filter(Organization.id == org_id).first()
    if org is None:
        summary["already_erased"] = True
        logger.info(f"erase_organization: org {org_id} not present — idempotent no-op")
        if ledger_entry is not None:
            ledger.record_outcome(db, ledger_entry, summary)
            summary["ledger_uuid"] = str(ledger_entry.uuid)
        return summary

    org_name = str(org.name)

    if ledger_entry is None:
        ledger_entry = ledger.record_request(
            db,
            subject_type="organization",
            subject_organization_id=org_id,
            subject_organization_uuid=org.uuid,
            actor_kind=_actor_kind(actor_user_id, staff_role="org_admin"),
            actor_user_id=actor_user_id,
        )

    scope = ErasureScope("organization", organization_id=org_id)
    captured, before = receipt_flow.begin(db, scope)

    files = db.query(MediaFile).filter(MediaFile.organization_id == org_id).all()
    _purge_files(db, files, summary)

    # Every document stamped with this org, across ALL members (v399/lane C3/C4).
    # Org-scoped speaker profiles (clear their profile embedding first), then
    # the org's collections — across ALL members of the org.
    profiles = _deletable_profiles(
        db, db.query(SpeakerProfile).filter(SpeakerProfile.organization_id == org_id), summary
    )
    avatar_paths = _delete_profiles(db, profiles, summary)

    speaker_collections = (
        db.query(SpeakerCollection).filter(SpeakerCollection.organization_id == org_id).all()
    )
    for sc in speaker_collections:
        db.delete(sc)
        summary["speaker_collections_deleted"] += 1

    collections = db.query(Collection).filter(Collection.organization_id == org_id).all()
    for coll in collections:
        db.delete(coll)
        summary["collections_deleted"] += 1

    # The org's tag vocabulary (v420). tag.organization_id is a plain FK — the org
    # row delete below fails while any remain. file_tag and tag_share rows CASCADE.
    summary["tags_deleted"] = (
        db.query(Tag).filter(Tag.organization_id == org_id).delete(synchronize_session=False)
    )
    db.commit()
    _erase_avatar_objects(avatar_paths, summary["errors"])
    _void_upgrade_reviews(db, summary, organization_id=org_id)

    summary["voiceprints_deleted"] = _erase_speaker_voiceprints(
        organization_id=org_id, keep_ids=held_voices(db, scope).doc_ids(), errors=summary["errors"]
    )

    # Drop the org row (organization_membership rows CASCADE on delete).
    member_count = (
        db.query(OrganizationMembership)
        .filter(OrganizationMembership.organization_id == org_id)
        .count()
    )
    ledger_entry_id = ledger_entry.id if ledger_entry is not None else None
    # An active organization hold means the organization's data is retained for a legal claim
    # (issue #1276). The row delete would cascade the hold's own record away and, on a hold with
    # no file left, nothing else would stop it. Keep the organization and defer the erasure: the
    # sweep retries once the hold is released.
    from app.models.content_hold import ContentHold

    active_holds = (
        db.query(ContentHold)
        .filter(ContentHold.organization_id == org_id, ContentHold.released_at.is_(None))
        .count()
    )
    if active_holds:
        summary["legal_holds_skipped"] = max(int(summary["legal_holds_skipped"]), active_holds)
        summary["errors"].append(
            {
                "org_id": org_id,
                "error": f"organization row kept: {active_holds} active legal hold(s)",
            }
        )
    try:
        if not active_holds:
            db.delete(org)
            db.commit()
    except Exception as e:
        db.rollback()
        # Same contract as erase_user's twin above: `summary` is returned verbatim as the
        # body of POST /org-admin/gdpr/erase-organization (org_admin.py:186), and the raw
        # SQLAlchemy text would carry the failing statement, its bound parameters and the
        # referencing table/constraint names (#914). The org id is kept.
        summary["errors"].append(
            {"org_id": org_id, "error": f"organization row delete failed ({type(e).__name__})"}
        )
        logger.exception(f"erase_organization: failed to delete org row {org_id}")
        # See the identical comment in erase_user: db.rollback() expires every object
        # in the session, including ledger_entry — committed independently by
        # record_request before anything was destroyed, so this rollback cannot have
        # undone the row, only the in-memory instance. A held document (v399) or a
        # held media file both reach this branch, and until this re-fetch,
        # ledger.record_outcome below raised ObjectDeletedError on its first
        # attribute read every time — an unhandled exception from a function whose
        # docstring promises it never raises.
        if ledger_entry_id is not None:
            ledger_entry = (
                db.query(ErasureLedgerEntry)
                .filter(ErasureLedgerEntry.id == ledger_entry_id)
                .first()
            )

    summary["memberships_removed"] = member_count
    erase_extras(scope, captured, summary["errors"])
    receipt_flow.finish(db, ledger_entry, scope, captured, before, summary)

    audit_logger.log(
        event_type=AuditEventType.ADMIN_USER_DELETE,
        # Audit as the ACTING admin when invoked from the org-admin endpoint
        # (a member user-id — visible in the org-scoped audit read); ``None``
        # for the data-controller webhook path — that is now correct and
        # intentional, not a gap: the webhook genuinely has no human actor, and
        # issue #443/#828's convention is to leave ``user_id`` unset rather than
        # invent one. There is no ``target_user_id`` here on purpose — the
        # erased SUBJECT of this event is the organization, not a person, and
        # ``organization_id`` already names it. Org-stamped (#262a) — the org
        # row is gone but the event stays attributed to the erased tenant's id.
        user_id=actor_user_id,
        username=actor_email,
        organization_id=org_id,
        outcome=_resolve_outcome(summary),
        details={
            "action": "gdpr_erasure_organization",
            "organization_id": org_id,
            "organization_name": org_name,
            "memberships_removed": member_count,
            **{
                k: summary[k]
                for k in (
                    "media_files_deleted",
                    "speaker_profiles_deleted",
                    "voiceprints_deleted",
                    "legal_holds_skipped",
                )
            },
        },
    )
    ledger.record_outcome(db, ledger_entry, summary)
    if ledger_entry is not None:
        summary["ledger_uuid"] = str(ledger_entry.uuid)
    logger.info(f"erase_organization({org_id}) complete: {summary}")
    return summary


def erase_file(
    db: Session,
    file_uuid: Any,
    *,
    actor_user_id: int | None = None,
    actor_email: str | None = None,
    actor_role: str = "super_admin",
    ledger_entry: ErasureLedgerEntry | None = None,
) -> dict[str, Any]:
    """Erase ONE recording on request (Art. 17 for a single file) and issue its receipt.

    The canonical per-file destroy (:func:`purge_media_file`) run through the ledger, so the
    request has the same evidence as an account erasure: a ledger entry (subject ``file``, the
    file's surrogate uuid and its organization) and a measured receipt. A file under a legal hold
    is skipped, reported, and retried by the sweep. Idempotent and never raises.
    ``DELETE /files/{uuid}`` is unchanged; this is the erasure-request path.
    """
    media_file = db.query(MediaFile).filter(MediaFile.uuid == file_uuid).first()
    summary = _new_summary("file", int(media_file.id) if media_file is not None else 0)
    if media_file is None:
        summary["already_erased"] = True
        if ledger_entry is not None:
            ledger.record_outcome(db, ledger_entry, summary)
            summary["ledger_uuid"] = str(ledger_entry.uuid)
        return summary

    file_id = int(media_file.id)
    owner_id = int(media_file.user_id)
    org_id = int(media_file.organization_id) if media_file.organization_id is not None else None
    org = db.query(Organization).filter(Organization.id == org_id).first() if org_id else None
    if ledger_entry is None:
        ledger_entry = ledger.record_request(
            db,
            subject_type="file",
            subject_file_uuid=media_file.uuid,
            subject_organization_id=org_id,
            subject_organization_uuid=org.uuid if org else None,
            actor_kind=_actor_kind(actor_user_id, staff_role=actor_role),
            actor_user_id=actor_user_id,
        )

    scope = ErasureScope("file", file_ids=(file_id,))
    captured, before = receipt_flow.begin(db, scope)
    _purge_files(db, [media_file], summary)
    erase_extras(scope, captured, summary["errors"])
    receipt_flow.finish(db, ledger_entry, scope, captured, before, summary)

    audit_logger.log(
        event_type=AuditEventType.ADMIN_USER_DELETE,
        outcome=_resolve_outcome(summary),
        user_id=actor_user_id,
        username=actor_email,
        target_user_id=owner_id,
        organization_id=org_id,
        details={
            "action": "gdpr_erasure_file",
            **{k: summary[k] for k in ("media_files_deleted", "legal_holds_skipped")},
        },
    )
    ledger.record_outcome(db, ledger_entry, summary)
    if ledger_entry is not None:
        summary["ledger_uuid"] = str(ledger_entry.uuid)
    logger.info(f"erase_file({file_id}) complete")
    return summary
