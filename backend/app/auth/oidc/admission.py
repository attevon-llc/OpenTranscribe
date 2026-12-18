"""Group-based admission control for OIDC logins.

The gap this closes
-------------------
``provisioning.sync_oidc_user_to_db`` created an account for **any** identity that
completed the flow. Point a deployment at a corporate identity provider — which is
the entire reason someone configures OIDC — and every person in that tenant
got an OpenTranscribe account, active and GPU-capable, on first sign-in. Whether the
identity provider authenticated them was never the same question as whether this
deployment wanted them.

LDAP has had the equivalent guard since it shipped (``ldap_user_groups`` ->
``ldap_directory._check_group_access``), so this is the missing half of a rule the product
already had, not a new policy. The vocabulary matches deliberately: semicolon
delimiter (:func:`app.auth.ldap_directory._parse_group_list`), case-insensitive
whitespace-stripped exact match, empty allow-list means "no requirement".

The rules
---------
1. **Blocked wins.** A value in ``blocked_groups`` denies access, whatever else the
   token carries. "Blocked" means *refused*, not "exempt from the allow-list" — a
   deployment that admits a whole tenant still needs a way to keep one group out.
2. **An empty allow-list admits everyone.** This preserves today's behaviour on
   upgrade. Reading empty as "admit nobody" would lock out every existing OIDC
   deployment the moment it took the update, which is the sort of fix that gets
   reverted rather than adopted.
3. **Only a non-empty allow-list restricts**, and then membership of at least one
   listed value is required.

Where it runs
-------------
At the very top of ``provisioning.find_oidc_account`` (the first step of
``services/auth/idp_login_sync.sync_oidc_user_to_db``): before an account is created, and
before an existing account is linked. Both matter. Creating first and checking
afterwards would leave a row behind for an identity that was refused, and linking
first would hand a refused identity a foothold on somebody's existing account.

The refusal
-----------
A single generic 401 — byte-identical to the one the callback returns for an
unusable token (:data:`app.auth.oidc.provisioning.LINK_REFUSED_DETAIL`). A distinct
message would answer "does this deployment know about me?" for anyone who can reach
the IdP, which is an account-existence oracle. The reason is recorded in the audit
log instead, where an operator can read it and an attacker cannot.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING

from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.core.auth_types import AUTH_TYPE_OIDC
from app.core.exceptions import AuthenticationError

if TYPE_CHECKING:
    from app.auth.oidc.claims import OIDCUserData
    from app.auth.oidc.config import OIDCConfig

logger = logging.getLogger(__name__)

#: Audit ``error_code`` for a refused admission. Distinct from
#: ``ACCOUNT_LINK_REFUSED`` (``auth/account_linking.py``) so the two reasons a
#: well-formed OIDC token still fails are separable in the audit index.
ADMISSION_REFUSED_ERROR_CODE = "OIDC_ADMISSION_REFUSED"

#: ``reason`` recorded when the identity holds a blocked group.
REASON_BLOCKED = "blocked_group"
#: ``reason`` recorded when the identity holds none of the required groups.
REASON_NOT_ALLOWED = "not_in_allowed_groups"
#: ``reason`` recorded when the provider withheld (Entra overage) or never
#: emits (Google) a groups claim, and this deployment has a group-based
#: allow/deny list configured. Distinct from ``REASON_NOT_ALLOWED``: this
#: identity's actual group membership is unknown, not empty — admitting it
#: would silently bypass the allow-list, and denying it under
#: ``REASON_NOT_ALLOWED`` would misreport a config/provider problem as an
#: ordinary access decision.
REASON_GROUPS_UNKNOWN = "provider_withheld_groups"


def parse_group_list(value: str | None) -> list[str]:
    """Split a semicolon-delimited group list into its entries.

    Semicolons, not commas: an LDAP/AD distinguished name contains commas as
    component separators, and providers that broker such a directory emit the DN
    verbatim in the groups claim. Sharing the delimiter with
    ``ldap_directory._parse_group_list`` means an operator configuring both methods
    writes one syntax, not two.

    Args:
        value: Raw configuration string, possibly ``None`` or blank.

    Returns:
        Entries with surrounding whitespace stripped and blanks dropped.
    """
    if not value:
        return []
    return [entry.strip() for entry in value.split(";") if entry.strip()]


def _normalized(values: Iterable[str]) -> set[str]:
    """Case-folded, whitespace-stripped set, for exact-match comparison."""
    return {str(value).strip().lower() for value in values if str(value).strip()}


def check_group_admission(
    claim_values: Iterable[str],
    *,
    allowed_groups: str | None,
    blocked_groups: str | None,
) -> str | None:
    """Decide whether an identity asserting *claim_values* may be admitted.

    Args:
        claim_values: Group/role names read from the configured roles claim.
        allowed_groups: Semicolon-delimited allow-list. Empty admits everyone.
        blocked_groups: Semicolon-delimited deny-list, evaluated first.

    Returns:
        ``None`` when the identity is admitted, otherwise the machine-readable
        refusal reason (:data:`REASON_BLOCKED` or :data:`REASON_NOT_ALLOWED`).
    """
    present = _normalized(claim_values)

    blocked = _normalized(parse_group_list(blocked_groups))
    if blocked & present:
        return REASON_BLOCKED

    allowed = _normalized(parse_group_list(allowed_groups))
    if not allowed:
        # The upgrade-safe default, and the documented one: an allow-list is only
        # a restriction once an operator writes something in it.
        return None

    if allowed & present:
        return None
    return REASON_NOT_ALLOWED


def assert_oidc_admission_permitted(
    oidc_data: OIDCUserData,
    cfg: OIDCConfig,
    *,
    failure_detail: str,
) -> None:
    """Refuse an OIDC identity this deployment does not admit.

    Runs before any row is created or linked. Audited as an ordinary login failure
    so it lands in the same place an operator already looks, carrying the reason
    the response deliberately withholds.

    Args:
        oidc_data: Verified claims (``OIDCUserData``); ``roles`` is the configured
            claim's contents and ``oidc_subject`` identifies the caller.
        cfg: Resolved :class:`~app.auth.oidc.config.OIDCConfig`.
        failure_detail: The ``AuthenticationError`` detail to raise. Must be identical to
            what this path returns for an ordinary credential failure.

    Raises:
        AuthenticationError: 401, when the identity is not admitted.
    """
    allowed_groups = getattr(cfg, "allowed_groups", "")
    blocked_groups = getattr(cfg, "blocked_groups", "")
    subject = str(oidc_data.get("oidc_subject") or "unknown")

    # A group-based allow/deny list is configured, but this login's groups are
    # not known — not empty, unknown (Entra overage or Google's total absence
    # of a groups claim). Falling through to check_group_admission would treat
    # "unknown" as "empty," which admits everyone when only blocked_groups is
    # set (present ∩ blocked can never match nothing) and denies everyone when
    # allowed_groups is set — either way, silently, on every single login from
    # this provider, not just the ones that would genuinely be refused.
    if (parse_group_list(allowed_groups) or parse_group_list(blocked_groups)) and (
        oidc_data.get("groups_overage") or oidc_data.get("groupless_provider")
    ):
        logger.error(
            "SECURITY: refusing OIDC admission for subject %s — allowed_groups/"
            "blocked_groups is configured but this provider could not supply "
            "group membership for this login (%s). Admitting would silently "
            "bypass the allow-list; denying would silently lock out every user "
            "from this provider while looking like an ordinary access refusal. "
            "See app/auth/oidc/claims.py's groups_overage/groupless_provider "
            "docstrings.",
            subject,
            "groups overage" if oidc_data.get("groups_overage") else "no groups claim",
        )
        audit_logger.log(
            event_type=AuditEventType.AUTH_LOGIN_FAILURE,
            outcome=AuditOutcome.FAILURE,
            username=str(oidc_data.get("email") or subject),
            error_code=ADMISSION_REFUSED_ERROR_CODE,
            details={
                "auth_method": AUTH_TYPE_OIDC,
                "reason": REASON_GROUPS_UNKNOWN,
                "oidc_subject": subject,
                "groups_overage": bool(oidc_data.get("groups_overage")),
                "groupless_provider": bool(oidc_data.get("groupless_provider")),
            },
        )
        raise AuthenticationError(failure_detail)

    reason = check_group_admission(
        oidc_data.get("roles") or [],
        allowed_groups=allowed_groups,
        blocked_groups=blocked_groups,
    )
    if reason is None:
        return

    logger.warning(
        "SECURITY: refusing OIDC admission for subject %s (%s). Claim values: %s",
        subject,
        reason,
        list(oidc_data.get("roles") or []),
    )
    audit_logger.log(
        event_type=AuditEventType.AUTH_LOGIN_FAILURE,
        outcome=AuditOutcome.FAILURE,
        username=str(oidc_data.get("email") or subject),
        error_code=ADMISSION_REFUSED_ERROR_CODE,
        details={
            "auth_method": AUTH_TYPE_OIDC,
            "reason": reason,
            "oidc_subject": subject,
            "claim_values": list(oidc_data.get("roles") or []),
        },
    )
    raise AuthenticationError(failure_detail)
