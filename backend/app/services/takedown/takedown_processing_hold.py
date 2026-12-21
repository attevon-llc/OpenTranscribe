"""The takedown processing hold (D-046): no work runs on a file under takedown until its release.

A quarantined file is not swept, retried, recovered, re-driven or assembled, and no user or
admin action gives it new content; its release starts it again (``release_restart``).

The automatic selectors (sweeps, the re-drive, the assembly re-dispatch, the retry door, the
lost-run and overrun recovery, the broker reaper, the lost-task replay) skip a trashed file too
(owner ruling 2026-12-21), so they ask the read rule (``files.file_availability.available_pred``
/ ``is_unavailable``: quarantined OR trashed) rather than this module; a restore puts a trashed
file back in front of them. This module answers the quarantine-only questions: the per-row park
and refusal, the release, and the review reads.

Every processing path asks one of the two modules, never the flag:
``tests/unit/tooling/test_file_availability_single_source.py`` allowlists both and fails on a
read of ``MediaFile.is_quarantined`` elsewhere.

  * :func:`under_takedown_pred` - the SQL form, for the startup reads and the assembly target.
  * :func:`is_under_takedown` - the per-row form, for a file a caller already loaded.
  * :func:`refuse_if_under_takedown` - the refusal (409 ``file_under_takedown``) every user or
    admin action that processes, rewrites or replaces a file's content raises before it changes
    anything: reprocess (every stage), retry and recovery (through
    ``legal.processing_gate.require_processing_allowed_for_file``), the bulk rework verbs, an
    upload or presigned completion onto the file, the live backup recovery, and the dispatchers
    themselves as the backstop (``tasks.transcription.dispatch._run_pre_dispatch_gate``).
"""

from __future__ import annotations

from typing import TypeGuard

from sqlalchemy.sql.elements import ColumnElement

from app.models.media import MediaFile
from app.services.takedown.takedown_refusal import FileUnderTakedownError


def under_takedown_pred() -> ColumnElement[bool]:
    """The SQL condition "this ``MediaFile`` row is under takedown".

    The bare column, not ``IS TRUE``: PostgreSQL proves the partial takedown review index's
    ``WHERE is_quarantined OR legal_hold`` from the bare column only, so ``IS TRUE`` reads every
    row of ``media_file``. Selectable as a column too (``held`` in ``live.assembly_queries``).
    """
    return MediaFile.is_quarantined.expression


def is_under_takedown(file: MediaFile | None) -> TypeGuard[MediaFile]:
    """Whether the loaded ``file`` is under takedown; ``None`` (no file) is not.

    A ``TypeGuard``, not a ``TypeIs``: a ``False`` answer may still be a ``MediaFile``.
    """
    return file is not None and bool(file.is_quarantined)


def refuse_if_under_takedown(file: MediaFile | None) -> None:
    """Raise :class:`FileUnderTakedownError` (409) when ``file`` is under takedown; else return.

    Call it before anything is cancelled, deleted, stored or dispatched: a quarantined file's
    transcript and recording are what the takedown is about, and only its release may start
    work on it again.
    """
    if is_under_takedown(file):
        raise FileUnderTakedownError()
