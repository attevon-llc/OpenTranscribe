"""The reads of the chat retention sweep: the repository layer. Nothing here commits."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from app.models.chat import ChatConversation


def conversations_idle_since(db: Session, cutoff: datetime, limit: int) -> list[ChatConversation]:
    """Up to ``limit`` conversations whose last message is older than ``cutoff``, oldest first."""
    return (
        db.query(ChatConversation)
        .filter(
            ChatConversation.last_message_at.isnot(None),
            ChatConversation.last_message_at < cutoff,
        )
        .order_by(ChatConversation.last_message_at, ChatConversation.id)
        .limit(limit)
        .all()
    )


def unreplied_conversations_created_before(
    db: Session, cutoff: datetime, limit: int
) -> list[ChatConversation]:
    """Up to ``limit`` conversations that never got a reply and were created before ``cutoff``."""
    return (
        db.query(ChatConversation)
        .filter(
            ChatConversation.last_message_at.is_(None),
            ChatConversation.created_at < cutoff,
        )
        .order_by(ChatConversation.created_at, ChatConversation.id)
        .limit(limit)
        .all()
    )
