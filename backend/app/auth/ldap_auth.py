"""LDAP / Active Directory sign-in: configuration, the login itself and account provisioning.

The directory I/O (TLS, binds, searches, group checks) lives in ``ldap_directory``; the
read-only probes the directory-sync sweep uses live in ``ldap_probe``. This module owns what
a login *means*: which settings apply, the order of the checks, who counts as an
administrator, and how a verified directory identity becomes a ``User`` row.

``ldap_authenticate`` fails closed and tells the two kinds of refusal apart. A credential or
account outcome (no such user, no required group, a wrong password) returns ``None``. A
failure to ask the directory (unreachable, a server error, unusable settings, any unexpected
error) is logged server-side and raised as ``LdapDirectoryUnavailableError``, so the login
layer can answer 503 without counting a failed attempt. Reading the settings happens before
that guard, so a database overload still propagates and the login layer answers it 503.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any
from typing import TypedDict

from sqlalchemy.exc import IntegrityError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth import account_linking
from app.auth.account_linking import emails_agree
from app.auth.account_queries import find_user_by_column
from app.auth.approval import initial_approval_status
from app.auth.constants import EXTERNAL_AUTH_NO_PASSWORD
from app.auth.identity_email_queries import find_user_by_identity_email
from app.auth.ldap_directory import LdapDirectoryUnavailableError
from app.auth.ldap_directory import _bind_service_account
from app.auth.ldap_directory import _check_group_access
from app.auth.ldap_directory import _close_connection
from app.auth.ldap_directory import _connect_and_bind
from app.auth.ldap_directory import _get_ldap_server
from app.auth.ldap_directory import _get_user_groups
from app.auth.ldap_directory import _is_member_of_groups
from app.auth.ldap_directory import _parse_group_list
from app.auth.ldap_directory import _search_ldap_user
from app.auth.ldap_directory import _search_recursive_group_membership
from app.auth.roles import role_implies_superuser
from app.core import auth_settings as auth_settings_module
from app.core.auth_types import AUTH_TYPE_LDAP
from app.core.auth_types import AUTH_TYPE_LOCAL
from app.core.config import resolve_ldap_search_filter
from app.core.config import settings
from app.core.db_overload import reraise_db_overload
from app.core.env import is_truthy
from app.core.role_names import ROLE_ADMIN
from app.core.role_names import ROLE_USER
from app.models.user import User
from app.utils.identity_email import normalize_identity_email

logger = logging.getLogger(__name__)

#: A directory cannot vouch that an address is verified, so an email-only match never links.
LDAP_ASSERTS_EMAIL_VERIFIED = False

_LOGIN_REFUSAL = "Incorrect username or password"
_LOGIN_REFUSAL_HEADERS = {"WWW-Authenticate": "Bearer"}

_EMAIL_SHAPE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


# --- configuration ---------------------------------------------------------------------------

_BOOL_FIELDS = frozenset({"enabled", "use_ssl", "use_tls", "tls_skip_verify", "recursive_groups"})
_INT_FIELDS = frozenset({"port", "timeout"})
#: What a string setting becomes when it is stored (or inherited) empty. Every other string
#: field stays empty, so a blank ``group_attr`` deliberately turns group reads off.
_EMPTY_STRING_DEFAULTS = {
    "username_attr": "uid",
    "user_search_filter": "(uid={username})",
    "email_attr": "mail",
    "name_attr": "cn",
}


@dataclass(frozen=True)
class LdapConfig:
    """One immutable snapshot of the LDAP settings a login or probe runs against."""

    enabled: bool = False
    server: str = ""
    port: int = 636
    use_ssl: bool = True
    use_tls: bool = False
    ca_cert_file: str = ""
    tls_server_name: str = ""
    tls_skip_verify: bool = False
    bind_dn: str = ""
    bind_password: str = ""
    search_base: str = ""
    username_attr: str = "uid"
    email_attr: str = "mail"
    name_attr: str = "cn"
    group_attr: str = "memberOf"
    user_search_filter: str = "(uid={username})"
    admin_users: str = ""
    admin_groups: str = ""
    user_groups: str = ""
    recursive_groups: bool = False
    timeout: int = 10

    @classmethod
    def from_env(cls) -> LdapConfig:
        """The configuration the ``LDAP_*`` environment settings describe."""
        return cls(
            enabled=settings.LDAP_ENABLED,
            server=settings.LDAP_SERVER,
            port=settings.LDAP_PORT,
            use_ssl=settings.LDAP_USE_SSL,
            use_tls=settings.LDAP_USE_TLS,
            ca_cert_file=settings.LDAP_CA_CERT_FILE,
            tls_server_name=settings.LDAP_TLS_SERVER_NAME,
            tls_skip_verify=settings.LDAP_TLS_SKIP_VERIFY,
            bind_dn=settings.LDAP_BIND_DN,
            bind_password=settings.LDAP_BIND_PASSWORD,
            search_base=settings.LDAP_SEARCH_BASE,
            username_attr=settings.LDAP_USERNAME_ATTR,
            email_attr=settings.LDAP_EMAIL_ATTR,
            name_attr=settings.LDAP_NAME_ATTR,
            group_attr=settings.LDAP_GROUP_ATTR,
            user_search_filter=settings.LDAP_USER_SEARCH_FILTER,
            admin_users=settings.LDAP_ADMIN_USERS,
            admin_groups=settings.LDAP_ADMIN_GROUPS,
            user_groups=settings.LDAP_USER_GROUPS,
            recursive_groups=settings.LDAP_RECURSIVE_GROUPS,
            timeout=settings.LDAP_TIMEOUT,
        )

    @classmethod
    def from_db(cls, db: Session) -> LdapConfig:
        """The configuration stored in the admin UI, with the environment filling the gaps.

        The settings service already orders cache, database and environment; an unset key
        (``None``) takes the environment value here. Stored values are coerced to the field's
        type, and a stored integer that does not parse falls back to the environment.
        """
        stored = auth_settings_module.get_auth_settings(db)
        env = cls.from_env()

        def read(key: str) -> Any:
            name = key.removeprefix("ldap_")
            return _coerce_setting(name, stored.get(key), getattr(env, name))

        username_attr = read("ldap_username_attr")
        return cls(
            enabled=read("ldap_enabled"),
            server=read("ldap_server"),
            port=read("ldap_port"),
            use_ssl=read("ldap_use_ssl"),
            use_tls=read("ldap_use_tls"),
            ca_cert_file=read("ldap_ca_cert_file"),
            tls_server_name=read("ldap_tls_server_name"),
            tls_skip_verify=read("ldap_tls_skip_verify"),
            bind_dn=read("ldap_bind_dn"),
            bind_password=read("ldap_bind_password"),
            search_base=read("ldap_search_base"),
            username_attr=username_attr,
            email_attr=read("ldap_email_attr"),
            name_attr=read("ldap_name_attr"),
            group_attr=read("ldap_group_attr"),
            user_search_filter=resolve_ldap_search_filter(
                read("ldap_user_search_filter"), username_attr
            ),
            admin_users=read("ldap_admin_users"),
            admin_groups=read("ldap_admin_groups"),
            user_groups=read("ldap_user_groups"),
            recursive_groups=read("ldap_recursive_groups"),
            timeout=read("ldap_timeout"),
        )


def _coerce_setting(name: str, raw: Any, env_value: Any) -> Any:
    """One stored setting as the field's type (``raw`` is ``None`` when it is not stored)."""
    if name in _BOOL_FIELDS:
        if raw is None:
            return env_value
        if isinstance(raw, bool):
            return raw
        return is_truthy(raw) if isinstance(raw, str) else bool(raw)
    if name in _INT_FIELDS:
        if raw is None:
            return env_value
        try:
            return int(raw)
        except (TypeError, ValueError):
            return env_value
    text = env_value if raw is None else str(raw)
    return text or _EMPTY_STRING_DEFAULTS.get(name, "")


def _resolve_login_config(db: Session | None) -> LdapConfig:
    """The configuration for a login: stored settings when a session is given, else the env.

    An unreadable database falls back to the environment, except that a database overload
    propagates so the login answers 503 rather than silently using other settings.
    """
    if db is None:
        return LdapConfig.from_env()
    try:
        return LdapConfig.from_db(db)
    except SQLAlchemyError as exc:
        reraise_db_overload(exc)
        logger.warning(
            "LDAP settings could not be read from the database (%s); using the environment",
            type(exc).__name__,
            exc_info=True,
        )
        return LdapConfig.from_env()


# --- login -----------------------------------------------------------------------------------


class LdapUserData(TypedDict):
    """What a successful directory login asserts about the person."""

    username: str
    email: str
    full_name: str
    is_admin: bool
    groups: list[str]


def _is_valid_email(email: str) -> bool:
    """Whether ``email`` is one ``@``, no whitespace, and a dot inside the domain."""
    return bool(email) and _EMAIL_SHAPE.fullmatch(email) is not None


def _attribute_text(entry: Any, attr: str) -> str:
    """``entry[attr]`` as text, or ``""`` when the attribute is unnamed, absent or empty."""
    if not attr or attr not in entry:
        return ""
    value = entry[attr].value
    return "" if value is None else str(value)


def _directory_username(cfg: LdapConfig, user_entry: Any, fallback: str) -> str:
    """The username the directory reports for the entry, else ``fallback``."""
    if cfg.username_attr and cfg.username_attr in user_entry:
        value = getattr(user_entry, cfg.username_attr, None)
        if value is not None:
            return str(value)
    return fallback


def _is_ldap_admin(
    cfg: LdapConfig,
    username: str,
    user_groups: list[str],
    bind_conn: Any = None,
    user_dn: str | None = None,
) -> bool:
    """Whether the directory marks this user as an administrator.

    Either ``admin_users`` lists the (directory) username, or the user holds one of
    ``admin_groups`` (nested membership only when recursion is on and there is a connection
    and a DN to ask with).
    """
    candidate = username.strip().lower()
    listed = {item.strip().lower() for item in cfg.admin_users.split(",") if item.strip()}
    if candidate and candidate in listed:
        logger.debug("LDAP user %s is listed in admin_users", username)
        return True

    admin_groups = _parse_group_list(cfg.admin_groups)
    if not admin_groups:
        # An empty list must never reach _is_member_of_groups, where it means "no requirement".
        return False
    if _is_member_of_groups(user_groups, admin_groups):
        return True
    if cfg.recursive_groups and bind_conn is not None and user_dn:
        return _search_recursive_group_membership(bind_conn, user_dn, admin_groups)
    return False


def ldap_authenticate(
    username: str, password: str, db: Session | None = None
) -> LdapUserData | None:
    """Verify a username and password against the directory.

    The password is checked by binding as the DN the search found, never as the typed name,
    and only after the account passed the email and required-group checks.

    Args:
        username: The typed login name (a ``user@domain`` form is searched by its local part
            and, failing that, by email).
        password: The typed password. Empty is refused without contacting the directory.
        db: Session for the stored settings; ``None`` uses the environment.

    Returns:
        The asserted identity, or ``None`` when the credentials or the account are refused:
        LDAP disabled, empty input, no unique match, an invalid directory email, a missing
        required group, a refused user bind.

    Raises:
        LdapDirectoryUnavailableError: the directory could not give an answer (unreachable,
            timed out, refused the service account or TLS, answered a search with an error)
            or the directory settings are unusable (CA file, filter template). Nothing is
            known about the credentials, so the login must neither count it as a failed
            attempt nor report it as one. Unexpected errors from the directory work are
            mapped to it too, with the cause in the server log only.
        Exception: whatever reading the settings raises (a database overload propagates so
            the login answers 503).
    """
    cfg = _resolve_login_config(db)
    if not cfg.enabled:
        logger.warning("LDAP login attempted for %s but LDAP is disabled", username)
        return None
    if not username or not password:
        logger.warning("LDAP login refused for %r: empty username or password", username)
        return None

    ldap_username = username.split("@", 1)[0]
    service_conn = None
    user_conn = None
    try:
        server = _get_ldap_server(cfg)
        service_conn = _bind_service_account(cfg, server)
        if service_conn is None:
            raise LdapDirectoryUnavailableError("LDAP service account bind refused")

        entry = _search_ldap_user(cfg, service_conn, username, ldap_username)
        if entry is None:
            logger.warning("LDAP login for %s: user not found", username)
            return None

        directory_name = _directory_username(cfg, entry, ldap_username)
        email = _attribute_text(entry, cfg.email_attr)
        full_name = _attribute_text(entry, cfg.name_attr)
        groups = _get_user_groups(cfg, entry)

        if not _is_valid_email(email):
            logger.warning(
                "LDAP login for %s refused: invalid email %r in the directory", username, email
            )
            return None
        if not _check_group_access(cfg, service_conn, entry.entry_dn, groups, directory_name):
            return None

        user_conn = _connect_and_bind(cfg, server, entry.entry_dn, password)
        if user_conn is None:
            logger.warning("LDAP login for %s: password check failed", username)
            return None

        logger.info("LDAP login succeeded for %s", username)
        return LdapUserData(
            username=directory_name,
            email=email,
            full_name=full_name,
            is_admin=_is_ldap_admin(
                cfg, directory_name, groups, bind_conn=service_conn, user_dn=entry.entry_dn
            ),
            groups=groups,
        )
    except LdapDirectoryUnavailableError:
        raise
    except Exception as exc:
        # Fail closed without blaming the user: whatever broke (directory, TLS, a
        # misconfigured filter, a bug), the login is refused as "unavailable" and the cause
        # stays in the server log, never in the response.
        logger.error(
            "LDAP login for %s failed with %s: %s",
            username,
            type(exc).__name__,
            exc,
            exc_info=True,
        )
        raise LdapDirectoryUnavailableError(f"LDAP login failed ({type(exc).__name__})") from exc
    finally:
        _close_connection(user_conn, "user")
        _close_connection(service_conn, "service")


# --- provisioning ----------------------------------------------------------------------------


def _account_by_ldap_uid(db: Session, ldap_uid: str) -> User | None:
    return find_user_by_column(db, "ldap_uid", ldap_uid)


def _account_by_email(db: Session, email: str) -> User | None:
    return find_user_by_identity_email(db, email)


def _apply_directory_profile(user: User, username: str, email: str, full_name: str) -> None:
    """Copy the directory's email and display name onto the account (never blanking either)."""
    if email and not emails_agree(email, str(user.email)):
        logger.warning(
            "SECURITY: LDAP login %s changes the email of an account from %s to %s",
            username,
            user.email,
            email,
        )
        user.email = normalize_identity_email(email)
    if full_name:
        user.full_name = full_name


def _create_ldap_user(
    db: Session, username: str, email: str, ldap_data: LdapUserData, *, is_admin: bool
) -> User:
    """Create the account for a first directory login (never above ``admin``).

    A concurrent first login that wins the unique constraint is returned instead.

    Raises:
        ValueError: the insert conflicted but no row can be found afterwards.
    """
    role = ROLE_ADMIN if is_admin else ROLE_USER
    account = User(
        email=normalize_identity_email(email),
        full_name=ldap_data["full_name"] or email.split("@")[0],
        hashed_password=EXTERNAL_AUTH_NO_PASSWORD,
        auth_type=AUTH_TYPE_LDAP,
        ldap_uid=username,
        role=role,
        is_active=True,
        is_superuser=role_implies_superuser(role),
        approval_status=initial_approval_status(db),
    )
    db.add(account)
    logger.info("Creating LDAP user %s with role %s", username, role)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.info("LDAP user %s was created concurrently; using that account", username)
        existing = _account_by_ldap_uid(db, username) or _account_by_email(db, email)
        if existing is None:
            raise ValueError(
                f"LDAP user {username} conflicted on insert but no row was found"
            ) from None
        return existing
    return account


def _update_ldap_user(
    db: Session, user: User, username: str, email: str, ldap_data: LdapUserData
) -> User:
    """Refresh an account that already signs in through the directory (role untouched)."""
    _apply_directory_profile(user, username, email, ldap_data["full_name"])
    user.ldap_uid = username
    user.auth_type = AUTH_TYPE_LDAP
    db.commit()
    return user


def _convert_local_user_to_ldap(
    db: Session, user: User, username: str, email: str, ldap_data: LdapUserData
) -> User:
    """Move a local-password account to directory sign-in (role untouched)."""
    _apply_directory_profile(user, username, email, ldap_data["full_name"])
    user.auth_type = AUTH_TYPE_LDAP
    user.ldap_uid = username
    user.hashed_password = EXTERNAL_AUTH_NO_PASSWORD
    db.commit()
    return user


def find_ldap_account(db: Session, ldap_data: LdapUserData) -> User | None:
    """The existing account a verified directory identity names, after the linking guards.

    Matched by ``ldap_uid`` first, then by email; both matches go through the
    account-linking guards, and since a directory never asserts a verified address, an
    email-only match is refused. ``None`` means no account exists yet. The login flow
    (group resolution, the write, then reconciliation) is
    ``services/auth/idp_login_sync.sync_ldap_user_to_db``.

    Raises:
        AuthenticationError: the account-linking guard refused the match.
    """
    username = ldap_data["username"]
    email = ldap_data["email"]

    account = _account_by_ldap_uid(db, username)
    if account is not None:
        account_linking.assert_provider_id_link_permitted(
            account,
            provider=AUTH_TYPE_LDAP,
            source_identifier=username,
            asserted_email=email,
            failure_detail=_LOGIN_REFUSAL,
            failure_headers=_LOGIN_REFUSAL_HEADERS,
        )
        return account
    account = _account_by_email(db, email)
    if account is not None:
        account_linking.assert_email_link_permitted(
            account,
            provider=AUTH_TYPE_LDAP,
            source_identifier=username,
            email_verified=LDAP_ASSERTS_EMAIL_VERIFIED,
            failure_detail=_LOGIN_REFUSAL,
            failure_headers=_LOGIN_REFUSAL_HEADERS,
        )
    return account


def write_ldap_account(
    db: Session, account: User | None, ldap_data: LdapUserData, *, is_admin: bool
) -> User:
    """Create, convert or refresh the account for a directory identity.

    Args:
        db: Database session.
        account: What :func:`find_ldap_account` returned.
        ldap_data: The verified directory identity.
        is_admin: The effective admin signal (directory flag or a mapped grant), used only
            when the account is created.

    Returns:
        The written ``User`` row; group mappings are applied after this by the caller.
    """
    username = ldap_data["username"]
    email = ldap_data["email"]
    if account is None:
        return _create_ldap_user(db, username, email, ldap_data, is_admin=is_admin)
    if account.auth_type == AUTH_TYPE_LOCAL:
        logger.warning(
            "SECURITY: converting local account %s to LDAP sign-in; its local password is cleared",
            account.email,
        )
        return _convert_local_user_to_ldap(db, account, username, email, ldap_data)
    return _update_ldap_user(db, account, username, email, ldap_data)
