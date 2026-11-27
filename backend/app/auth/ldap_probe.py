"""Read-only directory probes for the directory-sync sweep and the group-mapping test.

A probe answers "what does the directory say about this account now" without logging
anyone in. The answer drives deprovisioning, so the one rule is: **failing to ask is never
a verdict**. Any problem reaching or querying the directory raises
:class:`LdapDirectoryUnavailableError` (never ``absent``, ``disabled`` or ``not_entitled``).
Its text is only ``LDAP <what> (<ExceptionType>)``; the full cause, which may quote the
directory URL and bind DN, goes to the server log.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from ldap3.core.exceptions import LDAPException

from app.auth.ldap_auth import LdapConfig
from app.auth.ldap_auth import _directory_username
from app.auth.ldap_auth import _is_ldap_admin
from app.auth.ldap_directory import LdapDirectoryUnavailableError
from app.auth.ldap_directory import _bind_service_account
from app.auth.ldap_directory import _check_group_access
from app.auth.ldap_directory import _close_connection
from app.auth.ldap_directory import _get_ldap_server
from app.auth.ldap_directory import _get_user_groups
from app.auth.ldap_directory import _search_ldap_user

logger = logging.getLogger(__name__)

DIRECTORY_PRESENT = "present"
DIRECTORY_ABSENT = "absent"
DIRECTORY_DISABLED = "disabled"
DIRECTORY_NOT_ENTITLED = "not_entitled"
#: The directory is reachable but answered an error while checking this account's groups.
#: Like a failure to ask, it is never grounds to act on the account.
DIRECTORY_UNDETERMINED = "undetermined"

#: ACCOUNTDISABLE in Active Directory's ``userAccountControl`` bit field.
AD_UF_ACCOUNT_DISABLE = 0x0002


@dataclass(frozen=True)
class LdapProbe:
    """The directory's current verdict on one account."""

    status: str
    groups: tuple[str, ...] = ()
    is_admin: bool = False


def _unavailable(what: str, cause: BaseException) -> LdapDirectoryUnavailableError:
    """The opaque error for ``cause``, after logging the full cause once."""
    logger.error("LDAP %s: %s: %s", what, type(cause).__name__, cause, exc_info=cause)
    return LdapDirectoryUnavailableError(f"LDAP {what} ({type(cause).__name__})")


@contextmanager
def ldap_directory_session(cfg: LdapConfig) -> Iterator[Any]:
    """Yield a bound service-account connection, closed on exit.

    Raises:
        LdapDirectoryUnavailableError: the server could not be built or reached, or the
            service account could not bind.
    """
    try:
        server = _get_ldap_server(cfg)
        conn = _bind_service_account(cfg, server)
    except LdapDirectoryUnavailableError:
        raise
    except LDAPException as exc:
        raise _unavailable("bind failed", exc) from exc
    except Exception as exc:
        raise _unavailable("connection failed", exc) from exc
    if conn is None:
        raise LdapDirectoryUnavailableError("LDAP service account bind returned no connection")
    try:
        yield conn
    finally:
        _close_connection(conn, "directory-sync")


def _is_ad_disabled(entry: Any) -> bool:
    """Whether the entry carries the Active Directory ACCOUNTDISABLE flag."""
    if "userAccountControl" not in entry:
        return False
    value = entry["userAccountControl"].value
    if value is None:
        return False
    try:
        return bool(int(value) & AD_UF_ACCOUNT_DISABLE)
    except (TypeError, ValueError):
        logger.debug("Ignoring an unparseable userAccountControl value %r", value)
        return False


def probe_ldap_user(cfg: LdapConfig, bind_conn: Any, ldap_uid: str, email: str = "") -> LdapProbe:
    """Ask the directory about one stored LDAP account.

    Args:
        cfg: The login configuration.
        bind_conn: A bound connection from :func:`ldap_directory_session`.
        ldap_uid: The stored directory username.
        email: The stored email, used as the lookup when set.

    Returns:
        The verdict. ``DIRECTORY_UNDETERMINED`` when the server answered an error result
        while the groups were checked (for example a nested group search it refused): the
        caller must leave the account as it is.

    Raises:
        LdapDirectoryUnavailableError: the search or the group check could not be sent or
            answered at all.
    """
    try:
        entry = _search_ldap_user(
            cfg,
            bind_conn,
            email or ldap_uid,
            ldap_uid.split("@", 1)[0],
            extra_attributes=["userAccountControl"],
        )
    except LDAPException as exc:
        raise _unavailable("search failed", exc) from exc
    if entry is None:
        return LdapProbe(DIRECTORY_ABSENT)
    if _is_ad_disabled(entry):
        return LdapProbe(DIRECTORY_DISABLED)

    groups = _get_user_groups(cfg, entry)
    try:
        entitled = _check_group_access(cfg, bind_conn, entry.entry_dn, groups, ldap_uid)
        if not entitled:
            return LdapProbe(DIRECTORY_NOT_ENTITLED)
        is_admin = _is_ldap_admin(
            cfg,
            _directory_username(cfg, entry, ldap_uid),
            groups,
            bind_conn=bind_conn,
            user_dn=entry.entry_dn,
        )
    except LdapDirectoryUnavailableError as exc:
        logger.error("LDAP group check for %s gave no verdict: %s", ldap_uid, exc)
        return LdapProbe(DIRECTORY_UNDETERMINED)
    except LDAPException as exc:
        raise _unavailable("group check failed", exc) from exc
    return LdapProbe(DIRECTORY_PRESENT, tuple(groups), is_admin)
