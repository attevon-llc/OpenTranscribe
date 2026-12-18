"""Directory I/O for LDAP / Active Directory sign-in: TLS, server, bind, search and groups.

Everything here talks to the directory through ldap3 (``ldap3`` 2.9, *Server*, *Connection*,
*Tls* and *Searching* in the ldap3 manual). ``ldap_auth`` builds the login on top of it and
``ldap_probe`` the read-only directory-sync probes.

Two rules shape the module:

* **No cleartext credentials.** A connection is refused unless the effective transport is
  TLS (``ldaps://`` or ``use_ssl``) or StartTLS is enabled, and a ``Tls`` object that
  *validates* the server certificate is always handed to the ``Server`` (ldap3's default
  ``Tls`` does not validate).
* **Filters are never built from raw input.** Anything a user typed goes through
  :func:`_escape_ldap_filter` (RFC 4515) before it reaches a search filter.
"""

from __future__ import annotations

import logging
import re
import ssl
from typing import TYPE_CHECKING
from typing import Any

from ldap3 import ALL
from ldap3 import BASE
from ldap3 import Connection
from ldap3 import Server
from ldap3 import Tls
from ldap3.core.exceptions import LDAPBindError
from ldap3.core.exceptions import LDAPConfigurationError
from ldap3.core.exceptions import LDAPException
from ldap3.core.exceptions import LDAPSocketReceiveError
from ldap3.core.exceptions import LDAPSSLConfigurationError
from ldap3.utils.conv import escape_filter_chars

if TYPE_CHECKING:
    from app.auth.ldap_auth import LdapConfig

logger = logging.getLogger(__name__)

#: LDAP_MATCHING_RULE_IN_CHAIN (Active Directory): transitive group membership in one query.
IN_CHAIN_MATCHING_RULE = "1.2.840.113556.1.4.1941"

CLEARTEXT_REFUSAL = (
    "ldap:// URL without StartTLS would send credentials in cleartext; "
    "use ldaps:// or enable StartTLS"
)

_CA_FILE_UNUSABLE = (
    "The configured LDAP CA certificate file is missing, unreadable or not a PEM bundle"
)


def _escape_ldap_filter(value: str) -> str:
    r"""Escape ``value`` as an RFC 4515 assertion value (``\\``, ``*``, ``(``, ``)``, NUL)."""
    return str(escape_filter_chars(value))


class LdapDirectoryUnavailableError(Exception):
    """The directory could not be asked, or answered with a server error.

    Says nothing about the account or its password, so a login must not count it as a failed
    attempt and a directory sweep must not read it as "gone" or "not entitled". The message is
    opaque; the full cause goes to the server log where it is raised.
    """


# --- TLS -------------------------------------------------------------------------------------


class LdapCaFileError(LDAPSSLConfigurationError):
    """The configured CA bundle cannot be used to verify the directory's certificate."""


class _HandshakeVerifiedTls(Tls):
    """A validating ``Tls`` whose handshake checks the certificate against the right identity.

    ldap3's own ``wrap_socket`` turns hostname checking off and verifies afterwards with a
    matcher that cannot match IP addresses on Python 3.12. This one builds a stdlib default
    client context (``CERT_REQUIRED`` plus ``check_hostname``) and passes the identity as
    ``server_hostname``, so IP literals verify against IP SANs and names against DNS SANs.
    ldap3 calls ``wrap_socket`` for both LDAPS and StartTLS.
    """

    def __init__(self, *, server_name: str = "", ca_certs_file: str | None = None) -> None:
        super().__init__(validate=ssl.CERT_REQUIRED, ca_certs_file=ca_certs_file)
        self.server_name = server_name

    def wrap_socket(self, connection: Any, do_handshake: bool = False) -> None:
        context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=self.ca_certs_file)
        connection.socket = context.wrap_socket(
            connection.socket,
            server_side=False,
            do_handshake_on_connect=do_handshake,
            server_hostname=self.server_name or connection.server.host,
        )


def _require_loadable_ca_bundle(ca_file: str) -> None:
    """Fail early, and clearly, when the CA file cannot be loaded as a PEM bundle."""
    try:
        ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=ca_file)
    except OSError as exc:  # ssl.SSLError is an OSError: missing file, directory, bad PEM
        logger.error("LDAP CA certificate file %r could not be loaded: %s", ca_file, exc)
        raise LdapCaFileError(_CA_FILE_UNUSABLE) from exc


def _build_tls(cfg: LdapConfig) -> Tls:
    """The ``Tls`` for ``cfg``: skip-verify wins over a CA file; otherwise always validating."""
    if cfg.tls_skip_verify:
        return Tls(validate=ssl.CERT_NONE)
    ca_file = cfg.ca_cert_file.strip()
    if ca_file:
        _require_loadable_ca_bundle(ca_file)
    return _HandshakeVerifiedTls(
        server_name=cfg.tls_server_name.strip(), ca_certs_file=ca_file or None
    )


def _get_ldap_server(cfg: LdapConfig) -> Server:
    """Build the ldap3 ``Server`` for ``cfg`` (opens no socket).

    ldap3 lets a URL scheme override ``use_ssl``, so ``Server.ssl`` is the *effective*
    transport; callers must consult it (see :func:`transport_problem`).

    Raises:
        LdapCaFileError: the configured CA bundle is unusable.
    """
    return Server(
        cfg.server,
        port=cfg.port,
        use_ssl=cfg.use_ssl,
        get_info=ALL,
        connect_timeout=cfg.timeout,
        tls=_build_tls(cfg),
    )


def transport_problem(cfg: LdapConfig, server: Server) -> str | None:
    """Why this server/config pair must not be used, or ``None`` when credentials are safe."""
    if server.ssl or cfg.use_tls:
        return None
    if cfg.use_ssl:
        return (
            "ldap_use_ssl is enabled but the server address is not ldaps://. " + CLEARTEXT_REFUSAL
        )
    return CLEARTEXT_REFUSAL


# --- connections -----------------------------------------------------------------------------


def _close_connection(conn: Connection | None, name: str) -> None:
    """Unbind ``conn`` (in ldap3 that is what closes the socket), tolerating a dead one."""
    if conn is None:
        return
    try:
        conn.unbind()
    except (LDAPException, OSError) as exc:
        logger.debug(
            "Ignored an error while closing the %s LDAP connection: %s", name, exc, exc_info=True
        )


def _connect_and_bind(
    cfg: LdapConfig, server: Server, user: str, password: str
) -> Connection | None:
    """Open a connection to ``server`` and bind as ``user``.

    Returns the bound connection (the caller closes it), or ``None`` when the bind was
    refused: no TLS transport, StartTLS refused, or bad credentials. Empty
    ``user``/``password`` make an anonymous bind.

    Raises:
        LdapDirectoryUnavailableError: the server did not answer within the timeout.
        LDAPException: any other failure (for example the socket cannot be opened),
            after the connection is closed.
    """
    problem = transport_problem(cfg, server)
    if problem is not None:
        logger.error("Refusing to connect to the LDAP server: %s", problem)
        return None
    if cfg.tls_skip_verify:
        logger.warning(
            "LDAP TLS certificate verification is DISABLED (ldap_tls_skip_verify): "
            "the directory server's identity is not checked"
        )

    conn = Connection(
        server,
        user=user,
        password=password,
        auto_bind=False,
        receive_timeout=cfg.timeout,
        auto_referrals=False,
    )
    bound = False
    try:
        if not server.ssl:
            # The transport gate guarantees StartTLS is enabled here. open() returns None
            # on success and raises on failure, so its result is not a verdict.
            conn.open()
            if not conn.start_tls():
                logger.error(
                    "LDAP StartTLS was refused by the server; not binding "
                    "(no cleartext fallback is attempted)"
                )
                return None
        bound = bool(conn.bind())
    except LDAPSocketReceiveError as exc:
        logger.error("The LDAP server did not answer within %s s; bind refused", cfg.timeout)
        raise LdapDirectoryUnavailableError("LDAP server did not answer in time") from exc
    except LDAPBindError:
        pass
    finally:
        if not bound:
            _close_connection(conn, "refused")
    return conn if bound else None


def _bind_service_account(cfg: LdapConfig, server: Server) -> Connection | None:
    """Bind the configured service account, or log why that failed and return ``None``."""
    conn = _connect_and_bind(cfg, server, cfg.bind_dn, cfg.bind_password)
    if conn is None:
        logger.error(
            "LDAP service account bind failed: check the bind DN, its password and the TLS settings"
        )
        return None
    logger.debug("Bound to LDAP as service account %s", cfg.bind_dn)
    return conn


# --- user search -----------------------------------------------------------------------------


class LdapFilterTemplateError(LDAPConfigurationError):
    """The configured user search filter names a placeholder other than ``{username}``."""


#: ``{{`` and ``}}`` are literal braces; ``{name}`` is a placeholder. Matched in one pass, so
#: text substituted for a placeholder is never scanned again.
_TEMPLATE_TOKEN = re.compile(r"\{\{|\}\}|\{([^{}]*)\}")


def _render_search_filter(template: str, username: str) -> str:
    """Substitute the login name into the configured search filter template.

    The name is escaped (RFC 4515) and inserted as data: braces in it, or in anything else a
    user controls, are never interpreted. Only ``{username}`` is a placeholder and doubled
    braces are literal braces.

    Raises:
        LdapFilterTemplateError: the template contains any other placeholder.
    """
    escaped = _escape_ldap_filter(username)

    def substitute(match: re.Match[str]) -> str:
        piece = match.group(0)
        if piece == "{{":
            return "{"
        if piece == "}}":
            return "}"
        if match.group(1) == "username":
            return escaped
        raise LdapFilterTemplateError(f"The LDAP user search filter contains {piece}")

    return _TEMPLATE_TOKEN.sub(substitute, template)


def _search_entries(
    bind_conn: Connection, cfg: LdapConfig, search_filter: str, attributes: list[str]
) -> list[Any]:
    """Run one search and return its entries."""
    bind_conn.search(
        search_base=cfg.search_base, search_filter=search_filter, attributes=attributes
    )
    return list(bind_conn.entries)


def _search_ldap_user(
    cfg: LdapConfig,
    bind_conn: Connection,
    username: str,
    ldap_username: str,
    extra_attributes: list[str] | None = None,
) -> Any | None:
    """Find the single directory entry for a login name.

    Tries ``cfg.user_search_filter`` with ``ldap_username`` (escaped) first, then an email
    match on the whole ``username``; see :func:`_render_search_filter` for the template rules.
    An ambiguous match (more than one entry) is refused outright, with no further lookup.
    A directory that rejects the group attribute is retried once with the base attributes.

    Returns:
        The entry, or ``None`` when there is no match or the match is ambiguous.
    """
    base_attributes = [cfg.username_attr, cfg.email_attr, cfg.name_attr]
    attributes = list(base_attributes)
    if cfg.group_attr:
        attributes.append(cfg.group_attr)
    attributes.extend(extra_attributes or [])

    primary = _render_search_filter(cfg.user_search_filter, ldap_username)
    by_email = f"({cfg.email_attr}={_escape_ldap_filter(username)})"

    for search_filter in (primary, by_email):
        try:
            entries = _search_entries(bind_conn, cfg, search_filter, attributes)
        except LDAPException as exc:
            if "memberOf" not in str(exc) and "invalid attribute" not in str(exc).lower():
                raise
            logger.info("Directory rejected an attribute (%s); retrying with the base set", exc)
            entries = _search_entries(bind_conn, cfg, search_filter, base_attributes)
        if len(entries) > 1:
            logger.error(
                "LDAP filter %s matched %d entries; refusing an ambiguous login",
                search_filter,
                len(entries),
            )
            return None
        if entries:
            return entries[0]
    return None


# --- groups ----------------------------------------------------------------------------------


def _get_user_groups(cfg: LdapConfig, user_entry: Any) -> list[str]:
    """The group values on ``user_entry`` (empty when group reads are off or none are set)."""
    attr = cfg.group_attr
    if not attr or attr not in user_entry:
        return []
    value = user_entry[attr].value
    if value is None:
        return []
    if isinstance(value, list | tuple):
        return [str(item) for item in value]
    return [str(value)]


def _parse_group_list(value: str) -> list[str]:
    """Split a ``;``-delimited group list (full DNs contain commas); blanks are dropped."""
    if not value or not value.strip():
        return []
    return [part.strip() for part in value.split(";") if part.strip()]


def _is_member_of_groups(user_groups: list[str], required_groups: list[str]) -> bool:
    """Whether the user holds any required group (whole-string, case-insensitive).

    An empty requirement list means "no requirement" and is satisfied.
    """
    if not required_groups:
        return True
    held = {group.strip().lower() for group in user_groups}
    return any(group.strip().lower() in held for group in required_groups)


def _require_search_answered(bind_conn: Connection, what: str) -> None:
    """Raise unless the last search got a verdict the caller may act on.

    ldap3 does not raise for a server-side error unless the connection asks it to
    (``raise_exceptions``); it leaves the code in ``conn.result``. ``success`` and
    ``noSuchObject`` are answers, anything else is "could not ask".

    Raises:
        LdapDirectoryUnavailableError: the server answered with an error result.
    """
    description = (getattr(bind_conn, "result", None) or {}).get("description", "success")
    if description in ("success", "noSuchObject"):
        return
    logger.error("LDAP %s failed: the server answered %s", what, description)
    raise LdapDirectoryUnavailableError(f"LDAP {what} failed")


def _search_recursive_group_membership(
    bind_conn: Connection, user_dn: str, group_dns: list[str]
) -> bool:
    """Active Directory nested membership: is ``user_dn`` in any of ``group_dns``, transitively.

    Uses the in-chain matching rule against each group entry. A group that does not exist
    counts as no membership. A group the directory cannot answer for does not stop the
    others from being checked, and a membership found anywhere still wins; but when no group
    matched and any check failed, the answer is "could not ask", never "not a member".

    Raises:
        LdapDirectoryUnavailableError: the server answered a search with an error result.
        LDAPException: the search could not be sent or answered (socket, TLS, timeout).
    """
    escaped_user = _escape_ldap_filter(user_dn)
    failure: LDAPException | LdapDirectoryUnavailableError | None = None
    for group_dn in group_dns:
        try:
            bind_conn.search(
                search_base=group_dn,
                search_filter="(objectClass=*)",
                search_scope=BASE,
                attributes=["distinguishedName"],
            )
            _require_search_answered(bind_conn, "nested group search")
            if not bind_conn.entries:
                continue
            bind_conn.search(
                search_base=group_dn,
                search_filter=(
                    f"(&(distinguishedName={_escape_ldap_filter(group_dn)})"
                    f"(member:{IN_CHAIN_MATCHING_RULE}:={escaped_user}))"
                ),
                search_scope=BASE,
            )
            _require_search_answered(bind_conn, "nested group search")
        except (LDAPException, LdapDirectoryUnavailableError) as exc:
            logger.warning("Nested group check against %s failed: %s", group_dn, exc)
            failure = exc
            continue
        if bind_conn.entries:
            logger.debug("User %s is a nested member of %s", user_dn, group_dn)
            return True
    if failure is not None:
        raise failure
    return False


def _check_group_access(
    cfg: LdapConfig, bind_conn: Connection, user_dn: str, user_groups: list[str], username: str
) -> bool:
    """Whether the user holds a group the deployment requires for sign-in.

    No requirement admits everyone with no directory call. A failing nested search
    propagates (see :func:`_search_recursive_group_membership`), so "could not ask" is never
    reported as "not a member".
    """
    required = _parse_group_list(cfg.user_groups)
    if not required:
        return True
    if _is_member_of_groups(user_groups, required):
        return True
    if cfg.recursive_groups:
        if _search_recursive_group_membership(bind_conn, user_dn, required):
            return True
        logger.warning("LDAP user %s is not a (nested) member of any required group", username)
        return False
    logger.warning(
        "LDAP user %s is not in a required group (user groups: %s; required: %s)",
        username,
        user_groups,
        required,
    )
    return False
