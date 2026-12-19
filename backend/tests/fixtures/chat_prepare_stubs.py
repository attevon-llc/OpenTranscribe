"""Small stand-ins shared by the suites that drive ``ChatService._prepare_context`` offline."""

from __future__ import annotations

from contextlib import contextmanager

from app.services.chat.router import Route


@contextmanager
def null_session():
    """``_prepare_context`` opens its own short sessions; the stubbed seams never read a row."""
    yield None


def summarize_route() -> Route:
    return Route(intent="summarize", tiers=("digest", "chunk"))
