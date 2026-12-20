"""Export a conversation (issue #52), under the reader's export redaction policy (#863).

Chat answers frequently end up in a meeting note, a ticket or an email, so
getting one out of the app without copy-pasting message by message is table
stakes — both ChatGPT and Open WebUI offer it.

Markdown is the default because that is what the answers already are; JSON is
offered for anyone piping conversations into their own tooling. Citations are
rendered as a source list per answer so the export stays verifiable away from
the app, with deep links back to the exact moment in each recording.

⚠️ **Whose redaction policy applies, and why ``citations[].snippet`` is the only
field this module masks, is argued in ``export_redaction.py``.** Read it before
adding a field, a format, or a reveal parameter here.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from dataclasses import dataclass
from datetime import datetime

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Query
from fastapi import Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.chat.common import get_owned_conversation
from app.api.endpoints.chat.export_redaction import mask_citations
from app.api.endpoints.chat.export_redaction import resolve_export_policy
from app.api.response_docs import body_response
from app.auth.audit_events import AuditEventType
from app.db.base import get_db
from app.models.chat import ROLE_USER
from app.models.chat import SOURCE_STATE_DELETED
from app.models.chat import SOURCE_STATE_WITHDRAWN
from app.models.chat import ChatMessage
from app.services.access.request_context import RequestContext
from app.services.audit.content_audit import AuditedResource
from app.services.audit.content_audit import record_content_event
from app.services.chat.conversation_queries import visible_messages
from app.services.chat.derived_message_policy import read_view
from app.services.chat.message_source_queries import quarantined_source_message_ids
from app.utils.content_disposition import attachment_header
from app.utils.time_format import format_timestamp_simple

logger = logging.getLogger(__name__)

router = APIRouter()


@dataclass(frozen=True)
class _ExportMessage:
    """One message as PLAIN DATA — never an ORM instance.

    The masking below runs live detectors, and no DB transaction may be open
    across one (``services/chat/CLAUDE.md``: gather → close → mask). Handing the
    renderers ORM rows would re-open a session on the first attribute read after
    the close, silently undoing that; a frozen dataclass cannot.
    """

    uuid: str
    role: str
    content: str
    reasoning_content: str | None
    citations: list[dict]
    provider: str | None
    model: str | None
    created_at: datetime | None
    #: ``source_deleted`` / ``withdrawn`` / None, as ``derived_message_policy.read_view`` gives it.
    source_state: str | None = None


@dataclass(frozen=True)
class _ExportConversation:
    """The conversation header, likewise as plain data."""

    uuid: str
    title: str | None
    created_at: datetime | None
    scope: dict


#: Export is a server-rendered English document (like its "Sources" heading); the UI renders
#: its own localized text from ``source_state`` instead.
_WITHDRAWN_NOTE = "This answer was removed because a recording it used was erased."
_SOURCE_DELETED_NOTE = "Based on a recording that has since been deleted."


def _export_message(row: ChatMessage, *, hidden_by_takedown: bool) -> _ExportMessage:
    content, reasoning, state, _metadata = read_view(
        row.content,
        row.reasoning_content,
        row.source_state,
        row.msg_metadata,
        hidden_by_takedown=hidden_by_takedown,
    )
    return _ExportMessage(
        uuid=str(row.uuid),
        role=row.role,
        content=content,
        reasoning_content=reasoning,
        citations=list(row.citations or []),
        provider=row.provider,
        model=row.model,
        created_at=row.created_at,
        source_state=state,
    )


def _safe_filename(title: str | None, extension: str) -> str:
    """Build a tidy download filename from a conversation title.

    Header-safe via ``attachment_header``.
    """
    base = (title or "conversation").strip() or "conversation"
    cleaned = "".join(ch if ch.isalnum() or ch in " -_" else "-" for ch in base)[:60]
    cleaned = cleaned.strip() or "conversation"
    return f"{cleaned}.{extension}"


def _render_citation(citation: dict) -> list[str]:
    """One citation's Markdown lines, kind-aware (issue #464 amendment b).

    Before this, every citation rendered identically — a speaker quote at a
    timestamp — which is wrong for anything that is not a transcript chunk:

    * ``summary``: LLM-generated prose ABOUT the recording, not a quote from
      it. No timestamp (there is no single moment it corresponds to), no
      speaker, and a deep link to the file's summary view rather than a
      player position — the same distinction ``ChatSources.svelte`` draws for
      the live-stream rendering of the same citation shape.
    * everything else (``chunk``, ``digest``, and an absent ``kind`` for
      messages persisted before the field existed): the original rendering,
      unchanged.
    """
    kind = citation.get("kind") or "chunk"
    title = citation.get("title") or "Untitled recording"
    cid = citation.get("id")
    snippet = (citation.get("snippet") or "").strip()
    file_uuid = citation.get("file_uuid")

    if kind == "summary":
        section = citation.get("digest_section")
        link = f"/files/{file_uuid}?view=summary"
        if section is not None:
            link += f"&section={section}"
        lines = [f"- `[{cid}]` **{title}** — AI-generated summary", f"  {link}"]
        if snippet:
            # Italicized, never blockquoted: a blockquote reads as "these were
            # the words", which is exactly what a summary citation is not.
            lines.append(f"  *{snippet}*")
        return lines

    speaker = citation.get("speaker") or "Unknown speaker"
    stamp = format_timestamp_simple(max(0.0, citation.get("start_time") or 0))
    link = f"/files/{file_uuid}?t={int(citation.get('start_time') or 0)}"
    lines = [f"- `[{cid}]` **{title}** — {speaker} at {stamp}", f"  {link}"]
    if snippet:
        lines.append(f"  > {snippet}")
    return lines


def _render_markdown(conversation: _ExportConversation, messages: list[_ExportMessage]) -> str:
    lines: list[str] = [f"# {conversation.title or 'Chat'}", ""]

    created = conversation.created_at
    if isinstance(created, datetime):
        lines.append(f"*Exported from OpenTranscribe — started {created:%Y-%m-%d %H:%M}*")
        lines.append("")

    scope = conversation.scope
    scope_bits = []
    if scope.get("file_uuids"):
        scope_bits.append(f"{len(scope['file_uuids'])} recording(s)")
    if scope.get("collection_uuids"):
        scope_bits.append(f"{len(scope['collection_uuids'])} collection(s)")
    if scope.get("tag_names"):
        scope_bits.append(f"tags: {', '.join(scope['tag_names'])}")
    if scope.get("speakers"):
        scope_bits.append(f"speakers: {', '.join(scope['speakers'])}")
    if scope_bits:
        lines.extend([f"**Context:** {' · '.join(scope_bits)}", ""])

    for message in messages:
        if message.role == ROLE_USER:
            lines.extend(["---", "", f"## {message.content}", ""])
            continue

        if message.source_state == SOURCE_STATE_WITHDRAWN:
            lines.extend([f"*{_WITHDRAWN_NOTE}*", ""])
            continue
        lines.extend([message.content or "", ""])
        if message.source_state == SOURCE_STATE_DELETED:
            lines.extend([f"*{_SOURCE_DELETED_NOTE}*", ""])

        citations = message.citations
        if citations:
            lines.append("**Sources**")
            lines.append("")
            for citation in citations:
                lines.extend(_render_citation(citation))
            lines.append("")

        if message.model:
            provider = f"{message.provider}/" if message.provider else ""
            lines.extend([f"<sub>{provider}{message.model}</sub>", ""])

    return "\n".join(lines).rstrip() + "\n"


def _render_json(conversation: _ExportConversation, messages: list[_ExportMessage]) -> str:
    payload = {
        "uuid": str(conversation.uuid),
        "title": conversation.title,
        "created_at": conversation.created_at.isoformat() if conversation.created_at else None,
        "scope": conversation.scope,
        "messages": [
            {
                "uuid": str(m.uuid),
                "role": m.role,
                "content": m.content,
                "reasoning_content": m.reasoning_content,
                "citations": m.citations,
                "source_state": m.source_state,
                "provider": m.provider,
                "model": m.model,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in messages
        ],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


@router.get(
    "/conversations/{conversation_uuid}/export",
    response_class=Response,
    responses=body_response("The conversation as a download.", "text/markdown", "application/json"),
)
def export_conversation(
    conversation_uuid: str,
    request: Request,
    # Named "format" on the wire (what callers expect) but bound to a
    # non-shadowing local.
    export_format: str = Query("markdown", alias="format", pattern="^(markdown|json)$"),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> Response:
    """Download a conversation as Markdown or JSON.

    Superseded turns (edited questions and their replaced answers) are omitted:
    an export should read as the conversation the user actually had.

    Runs in three phases — **gather, close, mask** — because citation masking runs
    live detectors and a Presidio pass inside an open transaction holds ACCESS SHARE
    for its duration, queuing every ``ALTER TABLE`` behind a download
    (``services/chat/CLAUDE.md``; ``scripts/guards/audit-session-lifetime.py`` exists for
    exactly this shape).
    """
    conversation_row = get_owned_conversation(db, ctx, conversation_uuid)

    rows = visible_messages(db, conversation_row.id)
    conversation = _ExportConversation(
        uuid=str(conversation_row.uuid),
        title=conversation_row.title,
        created_at=conversation_row.created_at,
        scope=conversation_row.scope,
    )
    from app.services.files.file_availability import unavailable_list_exempt

    # The deleted-source policy (issue #1213), applied as list_messages applies it.
    hidden = (
        set()
        if unavailable_list_exempt(ctx.bypass)
        else quarantined_source_message_ids(db, [row.id for row in rows])
    )
    raw_messages = [_export_message(row, hidden_by_takedown=row.id in hidden) for row in rows]
    cfg = resolve_export_policy(db, ctx.user.id, organization_id=ctx.org_id)

    # A citation is persisted at answer time and never re-checked against the
    # file's CURRENT quarantine state, so a file taken down after this
    # conversation cited it would otherwise export fully readable — the same
    # gap #817 closed for the media-preview and transcript-segment routes.
    # Must run BEFORE `db.close()` below: it needs the session to check
    # `MediaFile.is_quarantined`.
    from app.api.endpoints.chat.citation_takedown import drop_quarantined_citations_bulk

    filtered_citation_lists = drop_quarantined_citations_bulk(
        db,
        [m.citations for m in raw_messages],
        include_quarantined=unavailable_list_exempt(ctx.bypass),
    )
    raw_messages = [
        dataclasses.replace(m, citations=citations)
        for m, citations in zip(raw_messages, filtered_citation_lists, strict=True)
    ]

    # Recorded while the session is still open (it reads the audit switch), under the
    # conversation's own organization: a conversation is private to its creator, but the
    # copy that leaves belongs to that tenant's audit trail.
    record_content_event(
        db,
        request,
        event=AuditEventType.CONTENT_EXPORT,
        actor=ctx.user,
        resource=AuditedResource.conversation(conversation_row),
        details={"surface": "chat", "format": export_format, "message_count": len(rows)},
        dedup=False,
        bypass=ctx.bypass,
    )

    # Phase 2: end the read transaction before any detector runs. Everything above is
    # now plain data, so nothing can lazily re-open it.
    db.close()

    messages = [
        dataclasses.replace(m, citations=mask_citations(m.citations, cfg)) for m in raw_messages
    ]

    if export_format == "json":
        body = _render_json(conversation, messages)
        media_type = "application/json"
        filename = _safe_filename(conversation.title, "json")
    else:
        body = _render_markdown(conversation, messages)
        media_type = "text/markdown"
        filename = _safe_filename(conversation.title, "md")

    logger.info(
        "Chat export: conversation %s (%s, %d messages)",
        conversation_uuid,
        export_format,
        len(messages),
    )
    return Response(
        content=body,
        media_type=media_type,
        headers={"Content-Disposition": attachment_header(filename)},
    )
