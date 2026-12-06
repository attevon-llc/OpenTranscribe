"""Ask the engine at API start-up whether it serves the chat reranker (RF-R2).

Until v0.8.0 this was a warm-up (issue #1269): the API process loaded the sentence-transformers
``CrossEncoder`` on a daemon thread so the first chat did not pay a ~10-15 s cold load. The
model now runs in the engine (``Text.Rerank``), so there is nothing to load here. What is left
is the operator signal: when reranking is on, ask the engine once whether it serves
``text.rerank`` and the English model, and log an ERROR naming what is missing. Every chat turn
still degrades on its own (``reranker.rerank`` keeps retrieval order and warns); this makes the
reason visible before a user meets it.

- **Startup must not block.** The settings read and the capacity call run on a daemon thread.
- **Only where chat reranks.** Skipped when ``chat.rag.rerank_enabled`` is off.
- **A failure is never fatal**: it is logged and swallowed.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING

from app.core import chat_defaults
from app.engine_client import text as engine_text

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_SessionFactory = Callable[[], AbstractContextManager["Session"]]

_probe_thread: threading.Thread | None = None


def probe_reranker() -> bool:
    """Whether the engine serves ``text.rerank`` with the English reranker model.

    Returns:
        True when it does. False otherwise, logged at ERROR with the reason.
    """
    try:
        engine_text.require(engine_text.FEATURE_RERANK, chat_defaults.CHAT_RERANKER_MODEL)
    except engine_text.TextUnavailableError as exc:
        logger.error(
            "Chat reranking is enabled but the engine cannot rerank (%s); every chat keeps "
            "retrieval order until it can. Check `./opentr.sh engine healthcheck --ready`.",
            exc,
        )
        return False
    logger.info("Chat reranker served by the engine: %s", chat_defaults.CHAT_RERANKER_MODEL)
    return True


def rerank_enabled(session_factory: _SessionFactory | None = None) -> bool:
    """``chat.rag.rerank_enabled``, read once. A failed read answers False (no probe)."""
    from app.services.chat.settings import get_chat_settings

    if session_factory is None:
        from app.db.session_utils import session_scope

        session_factory = session_scope
    try:
        with session_factory() as db:
            return bool(get_chat_settings(db).rerank_enabled)
    except Exception:  # a probe decision must never surface
        logger.warning(
            "Could not read chat.rag.rerank_enabled for the reranker probe", exc_info=True
        )
        return False


def _probe_if_enabled(session_factory: _SessionFactory | None) -> None:
    try:
        if rerank_enabled(session_factory):
            probe_reranker()
    except Exception:  # an operator signal must not raise anywhere
        logger.warning("Chat reranker probe failed", exc_info=True)


def start_reranker_probe(session_factory: _SessionFactory | None = None) -> threading.Thread:
    """Start the background probe. Returns the thread, or the one already running.

    Args:
        session_factory: Passed to :func:`rerank_enabled`; ``None`` in production.
    """
    global _probe_thread
    running = _probe_thread
    if running is not None and running.is_alive():
        return running
    thread = threading.Thread(
        target=_probe_if_enabled,
        args=(session_factory,),
        name="chat-reranker-probe",
        daemon=True,
    )
    _probe_thread = thread
    thread.start()
    return thread
