"""The one writer of a watch-source tracking row's ``status`` (issue #1402, D-007).

A ``WatchSourceFile`` row moves through :class:`WatchFileStatus`: ``pending``, then
``downloading`` / ``importing``, then ``imported``, a ``skipped_*`` outcome or ``error``, or the
multi-part states ``waiting_for_parts`` / ``stitched_part``. The API filters, counts and the
retry rule all read that vocabulary, so a row must never hold a value outside it: every module
that moves a row calls :func:`set_watch_file_status`, which refuses one.
"""

from __future__ import annotations

import logging

from app.models.watch_source import WatchSourceFile
from app.schemas.watch_source import WatchFileStatus

logger = logging.getLogger(__name__)


def set_watch_file_status(row: WatchSourceFile, status: WatchFileStatus | str) -> None:
    """Stage ``status`` on ``row`` (no flush, no commit).

    Raises:
        ValueError: ``status`` is not a :class:`WatchFileStatus` value.
    """
    target = WatchFileStatus(status)
    logger.debug("Watch file %s state change: %s -> %s", row.id, row.status, target.value)
    row.status = target.value


def skip_status_for(reason: str) -> WatchFileStatus:
    """The ``skipped_*`` status a skip ``reason`` is shown as.

    Raises:
        ValueError: The reason has no status (it would have been stored as a value the API
            does not know).
    """
    if reason.startswith("duplicate"):
        return WatchFileStatus.SKIPPED_DUPLICATE
    if reason == "too_old":
        return WatchFileStatus.SKIPPED_OLD
    if reason in ("invalid_type", "validation_failed", "too_large"):
        return WatchFileStatus.SKIPPED_INVALID
    return WatchFileStatus(f"skipped_{reason}")
