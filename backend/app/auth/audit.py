"""Structured audit logging for FedRAMP AU-2/AU-3: what an event is and where its line goes.

Builds the AU-3 event (actor, target, outcome, request id), writes its line as JSON or
CEF to the named logger ``"audit"``, and hands it to the OpenSearch sink
(``auth/audit_sink.py``: clients, mapping, bulk delivery, the fallback file). Covers
authentication, security and administrative events. ``AuditLogger`` and the
``audit_logger`` singleton are extension surface (``tests/fixtures/extension_surface.txt``)
and stay importable from here; the event enums live in ``auth/audit_events.py``.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable
from collections.abc import Collection
from datetime import UTC
from datetime import datetime
from typing import Any
from typing import TypedDict
from typing import Unpack

from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.auth.audit_sink import AuditSink
from app.auth.audit_sink import DeliveryResult
from app.core.config import settings
from app.core.metrics import audit_spool_total
from app.core.request_context import request_id_var
from app.utils.client_ip import parse_ip


class AuditEventFields(TypedDict, total=False):
    """The optional fields of one audit event; ``log`` and ``build_event`` take exactly these."""

    user_id: int | None
    username: str | None
    source_ip: str | None
    user_agent: str | None
    error_code: str | None
    details: dict[str, Any] | None
    organization_id: int | None
    target_user_id: int | None
    target_username: str | None
    resource_type: str | None
    resource_uuid: str | None
    tenant_scope: str | None


#: Fields written to the event only when set, never as null (they are top-level, so a sparse
#: null on every self-service event would bloat the index for no query value).
_OPTIONAL_TOP_LEVEL_FIELDS = (
    "target_user_id",
    "target_username",
    "resource_type",
    "resource_uuid",
    "tenant_scope",
)


class AuditLogger:
    """Structured audit logging service.

    Provides JSON-formatted audit logs compliant with FedRAMP AU-2/AU-3 requirements.
    """

    def __init__(self) -> None:
        """Initialize the audit logger."""
        self._logger = logging.getLogger("audit")
        #: Where events are indexed: OpenSearch, with the fallback file behind it.
        self.sink = AuditSink()
        # Commits an event to the audit outbox and returns True, or returns False when it could
        # not. ``services/audit_spool.install`` sets it (``app.auth`` sits below ``app.services``
        # and cannot import it); until it is set, in a script or a bare import, ``log`` indexes
        # synchronously, which is correct, just slower.
        self.async_recorder: Callable[[dict[str, Any]], bool] | None = None

        # Configure audit logger if not already configured
        if not self._logger.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(message)s"))
            self._logger.addHandler(handler)
            self._logger.setLevel(logging.INFO)
            self._logger.propagate = False

    def _format_json(self, event: dict) -> str:
        """Format event as JSON string."""
        return json.dumps(event, default=str, ensure_ascii=False)

    def _format_cef(self, event: dict) -> str:
        """Format event as CEF (Common Event Format) string.

        CEF Format: CEF:Version|Device Vendor|Device Product|Device Version|Signature ID|Name|Severity|Extension
        """
        severity_map = {
            AuditOutcome.SUCCESS: 3,
            AuditOutcome.FAILURE: 7,
            AuditOutcome.PARTIAL: 5,
        }

        outcome = event.get("outcome")
        severity = severity_map.get(outcome, 5) if outcome in severity_map else 5

        # Build extension fields
        extensions = []
        if event.get("source_ip"):
            extensions.append(f"src={event['source_ip']}")
        if event.get("user_id"):
            extensions.append(f"duid={event['user_id']}")
        if event.get("username"):
            extensions.append(f"suser={event['username']}")
        if event.get("request_id"):
            extensions.append(f"externalId={event['request_id']}")

        extension_str = " ".join(extensions)

        return (
            f"CEF:0|OpenTranscribe|AuthService|1.0|"
            f"{event.get('event_type', 'unknown')}|"
            f"{event.get('event_type', 'unknown')}|"
            f"{severity}|{extension_str}"
        )

    def log(
        self,
        event_type: AuditEventType,
        outcome: AuditOutcome,
        **fields: Unpack[AuditEventFields],
    ) -> None:
        """Log an audit event.

        ``user_id`` is the ACTOR — who performed the action. ``target_user_id``
        is who it was performed ON. For a self-service action they are the same
        person and only ``user_id`` need be set; for an administrative action
        they differ and BOTH are required (issue #443).

        Why this is not a convention but a field: ``user_id`` is not a display
        value. ``query_audit_logs`` filters on it, and ``build_org_scope_clause``
        attributes un-stamped events to an org by member user-id — so whether an
        emitter keyed it on the actor or the subject changed **who could see the
        record**. Five emitters of ``auth.account.disabled`` disagreed three
        ways (actor, subject, NULL), which meant "actions Bob performed" returned
        Bob's own privilege escalation while "what the admin did" missed every
        IdP-driven promotion.

        The `details` dict was the previous workaround and it failed: the target
        appears as ``details.target_user`` (a UUID string) in one place,
        ``details.target_user_id`` (an int) in another, ``details.target_email``
        in a third. ``details`` is a dynamic object mapping, so no single query
        can answer "everything done TO user X" — which is the field's whole
        purpose. These are top-level and typed instead.

        Back-compatible: pre-existing documents simply lack the keys, and the
        fields are omitted from the event entirely when unset rather than written
        as null, so the OpenSearch mapping does not gain sparse nulls.

        Args:
            event_type: The type of audit event
            outcome: The outcome of the event (success/failure/partial)
            user_id: The ACTOR's database ID (if known)
            username: The username or email (for failed logins where user_id unknown)
            source_ip: The client's IP address
            user_agent: The client's User-Agent header
            error_code: Error code if applicable
            details: Additional event-specific details
            organization_id: Tenant the event occurred in (issue #262a). Call
                sites pass it when they have context — the request's resolved
                org (``ctx.org_id`` / ``request.state.org_id``) or the affected
                resource's org stamp. ``None`` (community, personal scope, or
                no-context writers like local login) omits the field; those
                events are attributed to an org at READ time via the member-id
                legacy fallback in :func:`query_audit_logs`.
            target_user_id: The database ID of the user the action was performed
                ON, when that differs from the actor. Omitted for self-service
                actions.
            target_username: The target's username/email, for the same reason
                ``username`` exists alongside ``user_id`` — it survives the
                account being deleted, which is exactly when an administrative
                audit record matters most.
            resource_type: What the event is about (``media_file``, ``collection``,
                ``conversation``, ``content_hold``), as a top-level keyword so "everything
                that happened to this file" is one filter (issue #1277). Omitted when unset.
            resource_uuid: The resource's uuid, never its name or title.
            tenant_scope: ``org`` or ``personal``: whose tenant the RESOURCE belongs to,
                regardless of who acted. ``build_org_scope_clause`` refuses to attribute a
                ``personal`` event to an organization through its actor's membership (issue
                #1277): a member's own-file view must not be readable by every
                admin of every organization the member belongs to.
        """
        event = self.build_event(event_type, outcome, **fields)
        if event is None:
            return
        self._write_line(event)
        if settings.AUDIT_LOG_TO_OPENSEARCH:
            self._record_in_sink(event)

    def _record_in_sink(self, event: dict[str, Any]) -> None:
        """Get ``event`` to OpenSearch without making the request wait for it.

        With ``AUDIT_LOG_ASYNC_INDEXING`` the event is committed to the audit outbox first
        (``async_recorder``, installed by ``services/audit_spool``: one INSERT on a pool of its
        own) and indexed by the relay in
        the background, so a slow or down OpenSearch costs the request nothing and loses
        nothing. When the outbox write fails (PostgreSQL down, spool pool exhausted) or the
        setting is off, the event is indexed here, with the fallback file behind it.
        """
        recorder = self.async_recorder if settings.AUDIT_LOG_ASYNC_INDEXING else None
        if recorder is not None:
            spooled = recorder(event)
            audit_spool_total.labels(result="spooled" if spooled else "degraded").inc()
            if spooled:
                return
        self.sink._index_to_opensearch(event)

    def build_event(
        self,
        event_type: AuditEventType,
        outcome: AuditOutcome,
        **fields: Unpack[AuditEventFields],
    ) -> dict[str, Any] | None:
        """The event document :meth:`log` writes, or ``None`` while audit logging is off.

        Takes exactly :meth:`log`'s arguments. The timestamp and request id are taken NOW, so an
        event built inside a request and delivered later (``services/audit_outbox``) still
        carries the time and request of the change it describes.
        """
        if not settings.AUDIT_LOG_ENABLED:
            return None

        user_id = fields.get("user_id")
        username = fields.get("username")
        source_ip = fields.get("source_ip")
        details = fields.get("details")

        # ``source_ip`` is mapped as an ``ip``: a value that is not one ("unknown" from a proxy,
        # a hostname, a test client's name) makes OpenSearch reject the WHOLE event, which then
        # never reaches the searchable trail. Keep the raw value in ``details`` instead.
        unparsed_source: str | None = None
        if source_ip is not None:
            parsed_ip = parse_ip(source_ip)
            if parsed_ip is None:
                unparsed_source, source_ip = str(source_ip)[:255], None
            else:
                source_ip = parsed_ip

        event = {
            "timestamp": datetime.now(UTC).isoformat(),
            "request_id": request_id_var.get() or str(uuid.uuid4()),
            "event_type": event_type.value
            if isinstance(event_type, AuditEventType)
            else event_type,
            "outcome": outcome.value if isinstance(outcome, AuditOutcome) else outcome,
            "user_id": user_id,
            "organization_id": fields.get("organization_id"),
            "username": username,
            "source_ip": source_ip,
            "user_agent": fields.get("user_agent"),
            "error_code": fields.get("error_code"),
            "details": (
                {**(details or {}), "source_unparsed": unparsed_source}
                if unparsed_source is not None
                else details or {}
            ),
        }

        # Omitted rather than written as null when unset: `details` is a dynamic
        # mapping but these are top-level, and a sparse null on every
        # self-service event would bloat the index for no query value.
        given: dict[str, Any] = dict(fields)
        for key in _OPTIONAL_TOP_LEVEL_FIELDS:
            if given.get(key) is not None:
                event[key] = given[key]
        return event

    def _write_line(self, event: dict) -> None:
        """Write the event to the audit log stream in the configured format."""
        if settings.AUDIT_LOG_FORMAT.lower() == "cef":
            self._logger.info(self._format_cef(event))
        else:
            self._logger.info(self._format_json(event))

    def deliver_many(
        self,
        items: list[tuple[str, dict[str, Any]]],
        line_written: Collection[str] = (),
    ) -> dict[str, DeliveryResult]:
        """Deliver outbox events to the sink in one bulk request; raise when the sink is down.

        ``items`` is ``(event_id, event)`` in delivery order. The OpenSearch document id is
        ``event_id`` and the action is ``create``, so a resend of an event the index already
        holds (the relay crashed after the write and before marking the row sent) comes back
        409 and indexes nothing. The index is the month of the event's own timestamp, so a
        resend after a month boundary finds the same index. Nothing goes to the fallback file:
        the outbox row is the durable copy until the row is marked sent.

        The audit line is written once, for each event this call put in the index, unless its id
        is in ``line_written`` (``log()`` wrote it when it spooled the event; the row's
        ``line_written`` column).

        Returns:
            ``event_id -> DeliveryResult``: ``sent`` (this call wrote it), ``exists`` (the
            index already held it), ``rejected`` (the sink refused the document; retrying
            cannot succeed) or ``retry`` (the sink answered that item with a busy or server
            error).

        Raises:
            AuditSinkUnavailableError: no client, or the whole request failed; retry all later.
        """
        docs = dict(items)
        if not settings.AUDIT_LOG_TO_OPENSEARCH:
            results = {event_id: DeliveryResult("sent") for event_id in docs}
        else:
            results = self.sink._bulk_create(docs)
        for event_id, event in items:
            if results[event_id].outcome == "sent" and event_id not in line_written:
                self._write_line(event)
        return results

    def log_login_success(
        self,
        user_id: int,
        username: str,
        source_ip: str,
        user_agent: str,
        auth_method: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Log a successful login.

        Args:
            user_id: The authenticated user's id.
            username: The login name used.
            source_ip: The client address the login came from.
            user_agent: The client's user agent.
            auth_method: How the user authenticated (``password``, ``oidc``, ...).
            details: Extra method-specific diagnostics merged alongside
                ``auth_method`` — e.g. OIDC's ``claim_keys`` (P1.2), so an admin
                can see what an IdP actually sent without this becoming a second
                place claim *values* are logged. ``auth_method`` always wins the
                key if a caller's dict happens to carry one.
        """
        self.log(
            **self.login_success_event(
                user_id, username, source_ip, user_agent, auth_method, details=details
            )
        )

    @staticmethod
    def login_success_event(
        user_id: int,
        username: str,
        source_ip: str,
        user_agent: str,
        auth_method: str,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """The :meth:`log` arguments of a successful login.

        Serves :meth:`log_login_success` and a caller that stages the event in the outbox
        (``services/audit_outbox``).
        """
        return {
            "event_type": AuditEventType.AUTH_LOGIN_SUCCESS,
            "outcome": AuditOutcome.SUCCESS,
            "user_id": user_id,
            "username": username,
            "source_ip": source_ip,
            "user_agent": user_agent,
            "details": {**(details or {}), "auth_method": auth_method},
        }

    def log_login_failure(
        self,
        username: str,
        source_ip: str,
        user_agent: str,
        error_code: str,
        auth_method: str,
        lockout_count: int = 0,
    ) -> None:
        """Log a failed login attempt."""
        self.log(
            event_type=AuditEventType.AUTH_LOGIN_FAILURE,
            outcome=AuditOutcome.FAILURE,
            username=username,
            source_ip=source_ip,
            user_agent=user_agent,
            error_code=error_code,
            details={"auth_method": auth_method, "lockout_count": lockout_count},
        )

    def log_logout(
        self,
        user_id: int,
        username: str,
        source_ip: str,
        user_agent: str,
        all_sessions: bool = False,
    ) -> None:
        """Log a logout event."""
        event_type = AuditEventType.AUTH_LOGOUT_ALL if all_sessions else AuditEventType.AUTH_LOGOUT
        self.log(
            event_type=event_type,
            outcome=AuditOutcome.SUCCESS,
            user_id=user_id,
            username=username,
            source_ip=source_ip,
            user_agent=user_agent,
            details={"all_sessions": all_sessions},
        )

    def log_mfa_event(
        self,
        event_type: AuditEventType,
        outcome: AuditOutcome,
        user_id: int,
        username: str,
        source_ip: str,
        user_agent: str,
        error_code: str | None = None,
    ) -> None:
        """Log an MFA-related event."""
        self.log(
            event_type=event_type,
            outcome=outcome,
            user_id=user_id,
            username=username,
            source_ip=source_ip,
            user_agent=user_agent,
            error_code=error_code,
        )

    def log_password_change(
        self,
        user_id: int,
        username: str,
        source_ip: str,
        user_agent: str,
        forced: bool = False,
    ) -> None:
        """Log a password change event."""
        self.log(
            event_type=AuditEventType.AUTH_PASSWORD_CHANGE,
            outcome=AuditOutcome.SUCCESS,
            user_id=user_id,
            username=username,
            source_ip=source_ip,
            user_agent=user_agent,
            details={"forced": forced},
        )

    def log_account_lockout(
        self,
        username: str,
        source_ip: str,
        user_agent: str,
        lockout_duration_minutes: int,
        failed_attempts: int,
    ) -> None:
        """Log an account lockout event.

        This is a SYSTEM-initiated event (the progressive lockout threshold was
        crossed by a login attempt, not by an administrator), so there is no
        actor: ``user_id``/``username`` stay unset and the locked account is the
        TARGET (issue #443's contract — the subject always goes in
        ``target_user_id``/``target_username``, never in the actor fields, even
        when there is no human actor to distinguish it from). This was
        previously the exact pre-#443 shape: the locked account named in
        ``username`` with no target at all, invisible to "everything done TO
        this identifier" queries.
        """
        self.log(
            event_type=AuditEventType.AUTH_ACCOUNT_LOCKOUT,
            outcome=AuditOutcome.SUCCESS,
            source_ip=source_ip,
            user_agent=user_agent,
            target_username=username,
            details={
                "lockout_duration_minutes": lockout_duration_minutes,
                "failed_attempts": failed_attempts,
            },
        )

    def log_token_refresh(
        self,
        user_id: int,
        username: str,
        source_ip: str,
        user_agent: str,
    ) -> None:
        """Log a token refresh event."""
        self.log(
            event_type=AuditEventType.AUTH_TOKEN_REFRESH,
            outcome=AuditOutcome.SUCCESS,
            user_id=user_id,
            username=username,
            source_ip=source_ip,
            user_agent=user_agent,
        )

    def log_admin_action(
        self,
        event_type: AuditEventType,
        admin_user_id: int,
        admin_username: str,
        source_ip: str,
        user_agent: str,
        target_user_id: int | None = None,
        details: dict | None = None,
    ) -> None:
        """Log an administrative action."""
        event_details = details or {}
        if target_user_id:
            event_details["target_user_id"] = target_user_id

        self.log(
            event_type=event_type,
            outcome=AuditOutcome.SUCCESS,
            user_id=admin_user_id,
            username=admin_username,
            source_ip=source_ip,
            user_agent=user_agent,
            details=event_details,
        )


# Global audit logger instance
audit_logger = AuditLogger()


def request_org_id(request: Any) -> int | None:
    """Return the request's resolved LOCAL org id for audit stamping, or None.

    ``request.state.org_id`` transiently holds the provider's RAW external org
    string (stashed by ``get_current_user`` for access logging) until
    ``resolve_org_context`` refines it to our integer ``Organization.id``. Only
    the refined integer is a valid audit stamp — a raw string means org context
    was never confirmed against the membership mirror, so it is treated as
    no-context (None) rather than trusted.
    """
    value = getattr(getattr(request, "state", None), "org_id", None)
    return value if isinstance(value, int) else None
