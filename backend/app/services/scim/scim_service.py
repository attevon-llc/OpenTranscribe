"""Every write the SCIM surface performs, and the rules it may not bypass.

The endpoints in ``api/endpoints/scim/`` are transport: they parse, they page, they
render. Everything that changes a row is here, because provisioning must be subject
to exactly the same rules as the admin UI:

* **Deactivation revokes sessions.** ``active: false`` goes through
  ``account_security_service.revoke_all_sessions`` — the same helper the admin user
  list uses. Disabling an account while its refresh token keeps rotating is the
  failure mode that helper exists to prevent.
* **``super_admin`` is untouchable.** No SCIM call may create one, promote to one, or
  deactivate one. The last of those mirrors ``directory_sync_service`` rule 2 and is
  the reason a compromised provisioning token cannot lock the deployment's owner out.
* **Roles are never written at all.** The SCIM core schema has no role attribute, and
  this module does not invent one; the only privilege path from an external system
  remains ``group_mapping`` + ``idp_group_mapping_service``, whose cap is enforced by
  ``assert_grantable_role`` and by ``ck_group_mapping_role_capped``.
* **Deletion is deactivation.** ``DELETE /Users/{id}`` disables. Real erasure is
  ``gdpr_erasure_service`` behind a deliberate administrator action, never a
  provisioning connector's idea of "remove from scope".

Every mutation is audited with the issuing token's name as the actor, the same way
``idp_group_mapping_service`` audits a directory as the actor rather than inventing a
``User`` to hang the event on.

Group writes live in the sibling :mod:`app.services.scim.scim_group_service`, which imports
the shared helpers from here; the two split only because one file was outgrowing the
~300-line rule.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.account_linking import emails_agree
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.auth.constants import EXTERNAL_AUTH_NO_PASSWORD
from app.auth.roles import role_implies_superuser
from app.core.auth_types import AUTH_TYPE_LOCAL
from app.core.role_names import ROLE_SUPER_ADMIN
from app.core.role_names import ROLE_USER
from app.models.user import User
from app.services.accounts.account_security_service import notify_email_changed
from app.services.accounts.account_security_service import revoke_all_sessions
from app.utils.identity_email import normalize_identity_email

logger = logging.getLogger(__name__)


class SCIMConflictError(ValueError):
    """A uniqueness constraint refused the write (409)."""


class SCIMForbiddenError(ValueError):
    """A rule refuses this write outright (403)."""


def _audit(
    event: AuditEventType,
    *,
    actor: str,
    target: str,
    target_user_id: int | None = None,
    **details: Any,
) -> None:
    """Record a provisioning mutation with the token as the actor.

    `user_id` stays None: the actor is a SCIM token, not a person, and inventing
    a user id for it would attribute the change to whoever the connector happened
    to touch. The subject goes in `target_username` / `target_user_id` (issue
    #443) rather than only in `username`, which read as the actor.
    """
    audit_logger.log(
        event_type=event,
        outcome=AuditOutcome.SUCCESS,
        username=target,
        target_user_id=target_user_id,
        target_username=target,
        details={"actor": f"scim:{actor}", "source": "scim", **details},
    )


def _assert_not_super_admin(user: User, action: str) -> None:
    """Refuse any SCIM write that would touch a platform owner."""
    if str(user.role) == ROLE_SUPER_ADMIN:
        raise SCIMForbiddenError(
            f"Refusing to {action} a super_admin account through SCIM. "
            "The platform owner is managed locally by design."
        )


def create_user(
    db: Session,
    *,
    email: str,
    display_name: str | None,
    external_id: str | None,
    active: bool,
    actor: str,
) -> User:
    """Create an account from a SCIM ``POST /Users``.

    The account is created with ``auth_type='local'`` and **no usable password**: it
    is pre-provisioned, not sign-in-ready. The user's first sign-in through whichever
    external method the deployment runs converts it, subject to the one account
    linking rule in ``auth/account_linking.py``. Inventing an ``auth_type`` here
    would be guessing which IdP the SCIM client speaks for.

    ``approval_status`` is left at the column default (``approved``): an identity
    provider provisioning an account into this deployment *is* the admission
    decision, exactly as an administrator creating one in the admin UI is. The
    approval queue exists for self-service and JIT paths where nobody decided.

    Raises:
        SCIMConflictError: The address already belongs to an account.
    """
    user = User(
        email=normalize_identity_email(email),
        full_name=display_name or email.split("@")[0],
        hashed_password=EXTERNAL_AUTH_NO_PASSWORD,
        auth_type=AUTH_TYPE_LOCAL,
        external_id=external_id,
        role=ROLE_USER,
        is_active=active,
        is_superuser=role_implies_superuser(ROLE_USER),
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise SCIMConflictError(f"A user with userName {email!r} already exists") from exc
    db.refresh(user)
    _audit(
        AuditEventType.ADMIN_USER_CREATE,
        actor=actor,
        target=email,
        target_user_id=int(user.id),
        user_uuid=str(user.uuid),
    )
    logger.info("SCIM created user %s", email)
    return user


def update_user(
    db: Session,
    user: User,
    *,
    email: str | None = None,
    display_name: str | None = None,
    external_id: str | None = None,
    active: bool | None = None,
    actor: str,
    full_replace: bool = False,
) -> User:
    """Apply a SCIM update to *user*, revoking sessions if it deactivates.

    Two distinct wire semantics share this function, selected by *full_replace*:

    * ``full_replace=False`` (the default, used by ``PATCH``) is a **merge**: only
      attributes the caller actually supplied are written, and ``None`` means "not
      mentioned" for every field. This is the historical behavior and is what
      ``PATCH`` — which is inherently an incremental operation — must keep doing.
    * ``full_replace=True`` (used by ``PUT``) is RFC 7644 §3.5.1's genuine resource
      replacement: every attribute is set to exactly what the caller supplied, and
      an attribute the request omitted is **cleared to its default**, not left as
      whatever the resource already held. Concretely: ``external_id`` omitted means
      ``None`` (cleared), ``display_name`` omitted means ``None`` (cleared — unlike
      ``create_user``, there is no email-local-part fallback here: fabricating a
      display name on every un-annotated PUT overwrote a real one with a guess),
      and ``active`` omitted means ``True`` ("absent means active", the same
      default RFC 7643 §4.1.1 and ``create_user``'s docstring already apply on
      create) — **except** when the account is currently disabled
      (``user.is_active`` is already ``False``): then an omitted ``active`` leaves
      it disabled rather than reactivating it. A PUT reflects the IdP's view of the
      world, and the IdP does not know about — and did not ask for — a deactivation
      that happened locally (the AC-2 inactivity sweep, or an admin acting outside
      SCIM); a field the request never mentioned must not silently undo that.
      Explicitly sending ``active: true`` still reactivates — that is real,
      expressed intent, not an omission. ``email`` has no "cleared" value — it is
      the account's SCIM identifier and a NOT NULL, unique column — so the caller
      (``replace_user``) must resolve and pass a real address before calling this;
      there is nothing here to fall back to.

    Raises:
        SCIMForbiddenError: The target is a ``super_admin`` and the write would disable
            it, or would change the address it authenticates with.
        SCIMConflictError: The new address already belongs to another account.
    """
    changed: dict[str, object] = {}
    old_email: str | None = None

    if email and not emails_agree(email, str(user.email)):
        _assert_not_super_admin(user, "change the userName of")
        old_email = str(user.email)
        changed["email"] = email
        user.email = normalize_identity_email(email)

    if full_replace:
        if display_name != str(user.full_name or ""):
            changed["full_name"] = display_name
            user.full_name = display_name
        if external_id != user.external_id:
            changed["external_id"] = external_id
            user.external_id = external_id
        if active is None and not user.is_active:
            # Omitted `active` on a PUT normally defaults to True (RFC 7643
            # §4.1.1's "absent means active"), but the account is currently
            # disabled for a reason this IdP-driven PUT doesn't know about (the
            # AC-2 inactivity sweep, or an admin acting outside SCIM). Silently
            # reactivating it via a field the request never mentioned is the
            # wrong default even though "omitted means true" is otherwise
            # correct — so leave it disabled. Explicit `active: true` still wins.
            logger.warning(
                "SCIM PUT for %s omitted `active`; refusing implicit reactivation "
                "of an already-disabled account (actor=%s)",
                user.email,
                actor,
            )
            active_value: bool | None = None
        else:
            active_value = True if active is None else bool(active)
    else:
        if display_name is not None and display_name != str(user.full_name or ""):
            changed["full_name"] = display_name
            user.full_name = display_name
        if external_id is not None and external_id != user.external_id:
            changed["external_id"] = external_id
            user.external_id = external_id
        active_value = active  # None means "not mentioned" under a merge

    deactivating = active_value is not None and bool(active_value) != bool(user.is_active)
    if deactivating:
        if not active_value:
            _assert_not_super_admin(user, "deactivate")
        changed["is_active"] = bool(active_value)
        user.is_active = bool(active_value)

    if not changed:
        return user

    revoked = 0
    if changed.get("is_active") is False:
        # The whole point of `active: false`. Open WebUI's SCIM sets a role to
        # 'pending' instead and leaves the session alive; we have a real flag and a
        # real revocation path, so both are used.
        revoked += revoke_all_sessions(db, user, reason="scim_deactivate")
    if old_email is not None:
        # The address is what a local account authenticates as — same rule the
        # self-service change in `users.py` and the admin external-email remedy
        # both apply. In-transaction so a commit failure rolls the revocation
        # back with it.
        revoked += revoke_all_sessions(db, user, reason="scim_email_change")

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise SCIMConflictError("That userName already belongs to another user") from exc
    db.refresh(user)

    event = (
        AuditEventType.AUTH_ACCOUNT_DISABLED
        if changed.get("is_active") is False
        else AuditEventType.ADMIN_USER_UPDATE
    )
    _audit(
        event,
        actor=actor,
        target=str(user.email),
        target_user_id=int(user.id),
        user_uuid=str(user.uuid),
        changed=sorted(changed),
        sessions_revoked=revoked,
    )
    logger.info("SCIM updated user %s (%s)", user.email, ", ".join(sorted(changed)))
    if old_email is not None:
        # Best-effort, and it may bounce (a dead domain is one of the triggers) — but
        # a silent address change is the first half of an account takeover, so the
        # previous address is told, matching the self-service and admin remedy paths.
        notify_email_changed(old_email, str(user.email))
    return user
