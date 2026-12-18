"""External-IdP login: write the account, then reconcile its groups and privilege.

One flow per provider (LDAP, OIDC, reverse-proxy headers). The account half (linking
guards, admission, create / convert / refresh) is in ``app.auth`` (``ldap_auth``,
``oidc/provisioning``, ``proxy/provisioning``); the group and privilege half is
``idp_group_mapping_service``, the one reconciler the login paths and the periodic
directory sweep share. ``app.auth`` sits below ``app.services`` in the layers contract, so
the flow that needs both lives here and the login endpoints call it.

The reconciler is called through its module object, so a test that replaces
``resolve_grants`` or ``reconcile_user`` there reaches these flows.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.auth import ldap_auth
from app.auth.oidc import provisioning as oidc_provisioning
from app.auth.proxy import provisioning as proxy_provisioning
from app.models.group import MAPPING_SOURCE_LDAP
from app.models.group import MAPPING_SOURCE_OIDC
from app.models.group import MAPPING_SOURCE_PROXY
from app.services.auth import idp_group_mapping_service

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.auth.ldap_auth import LdapUserData
    from app.auth.oidc.claims import OIDCUserData
    from app.auth.oidc.config import OIDCConfig
    from app.auth.proxy.assertion import ProxyAssertion
    from app.auth.proxy.config import ProxyConfig
    from app.models.user import User


def sync_ldap_user_to_db(db: Session, ldap_data: LdapUserData) -> User:
    """Turn a verified directory identity into its ``User`` row, creating or refreshing it.

    An existing account is matched by ``ldap_uid`` first, then by email; both matches go
    through the account-linking guards, and since a directory never asserts a verified
    address, an email-only match is refused. Group mappings are applied last.

    Raises:
        AuthenticationError: the account-linking guard refused the match.
    """
    groups = ldap_data["groups"] or []
    account = ldap_auth.find_ldap_account(db, ldap_data)
    grants = idp_group_mapping_service.resolve_grants(db, MAPPING_SOURCE_LDAP, groups)
    effective_admin = bool(ldap_data["is_admin"]) or bool(grants.grants_admin)
    account = ldap_auth.write_ldap_account(db, account, ldap_data, is_admin=effective_admin)
    idp_group_mapping_service.reconcile_user(
        db,
        account,
        MAPPING_SOURCE_LDAP,
        groups,
        legacy_admin=bool(ldap_data["is_admin"]),
        reason="idp_login",
    )
    db.refresh(account)
    return account


def sync_oidc_user_to_db(
    db: Session, oidc_data: OIDCUserData, cfg: OIDCConfig | None = None
) -> User:
    """Create or update a user in the database from verified OIDC claims.

    Handles creating new users, updating existing OIDC users, converting local users
    to OIDC, and race conditions — and then reconciles group membership and privilege
    against the configured ``group_mapping`` rows (``v378``).
    ``oidc_data["roles"]`` is the full list read from the configurable roles claim
    (``realm_access.roles`` by default, or the provider's ``groups`` claim); until
    v378 only ``is_admin`` survived it.

    **Admission is decided first**, against ``oidc_allowed_groups`` /
    ``oidc_blocked_groups`` (:mod:`app.auth.oidc.admission`). Before that check
    existed, completing the OIDC flow was sufficient to get an account here — so a
    deployment pointed at a corporate tenant provisioned every identity in it. The
    check runs ahead of both the create and the link branches on purpose: creating
    first would leave a row behind for a refused identity, and linking first would
    hand one a foothold on somebody's existing account.

    Lookup is ``oidc_subject`` first, then email. The email fallback links this
    identity to a **pre-existing** account, so it goes through
    ``account_linking.assert_email_link_permitted`` — the same single rule LDAP and
    PKI use. See that module for why a refusal fails the login rather than creating a
    second account, and for the operator remedy.

    With no mappings and no group lists configured this behaves exactly as before:
    everyone is admitted, no membership changes, and ``oidc_admin_role`` alone
    decides ``admin``.

    Args:
        db: Database session.
        oidc_data: Claims from the verified ID token.
        cfg: Resolved :class:`~app.auth.oidc.config.OIDCConfig`. Optional so the
            signature stays additive for the cloud seam; resolved from the database
            when omitted, which costs one extra read on a path that already does
            several.

    Raises:
        AuthenticationError: 401, when admission is refused or an email-matched link is.
            Both are the *same* response an unusable token gets — a distinct one
            would be an account-existence oracle.
    """
    from app.auth.oidc.config import OIDCConfig

    if cfg is None:
        cfg = OIDCConfig.from_db(db)
    roles = oidc_data.get("roles") or []
    user = oidc_provisioning.find_oidc_account(db, oidc_data, cfg)
    # Resolved before the row is written so a brand-new account is created at the
    # right role instead of being created and then immediately promoted.
    grants = idp_group_mapping_service.resolve_grants(db, MAPPING_SOURCE_OIDC, roles)
    is_admin = bool(oidc_data["is_admin"]) or grants.grants_admin
    user = oidc_provisioning.write_oidc_account(db, user, oidc_data, is_admin=is_admin)
    idp_group_mapping_service.reconcile_user(
        db,
        user,
        MAPPING_SOURCE_OIDC,
        roles,
        legacy_admin=bool(oidc_data["is_admin"]),
        reason="idp_login",
    )
    db.refresh(user)
    return user


def sync_proxy_user_to_db(db: Session, assertion: ProxyAssertion, cfg: ProxyConfig) -> User:
    """Create or update the account a proxy assertion names, then reconcile it.

    The account half, and the contract of the two reconcile flags, is
    :func:`app.auth.proxy.provisioning.provision_proxy_account`.

    Raises:
        AuthenticationError: 401 when JIT provisioning is off and no account exists, or
            when linking to an existing account is refused.
    """
    user = proxy_provisioning.provision_proxy_account(db, assertion, cfg)
    idp_group_mapping_service.reconcile_user(
        db,
        user,
        MAPPING_SOURCE_PROXY,
        list(assertion.groups),
        legacy_admin=assertion.is_admin,
        reason="proxy_login",
        reconcile_memberships=assertion.groups_asserted,
        apply_role=bool(assertion.role) or assertion.groups_asserted,
    )
    db.refresh(user)
    return user
