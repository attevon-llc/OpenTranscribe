"""The takedown processing hold (D-046): no work runs on a file under takedown until its release.

A quarantined file is not swept, retried, recovered, re-driven or assembled; its release starts
it again (``release_restart``). This is a different question from the read rule in
``files.file_availability`` ("may this file appear on a read surface"), whose *unavailable* is
quarantined OR trashed: the hold is quarantine-only by definition. A trashed file's active task
is cancelled when it is trashed, and a trashed file is still restorable with its processing
state intact, so holding it here would change what the trash does.

Every processing path asks this module, never the flag: ``tests/unit/tooling/test_file_availability_single_source.py``
allowlists this module and fails on a read of ``MediaFile.is_quarantined`` elsewhere.

  * :func:`under_takedown_pred` / :func:`not_under_takedown_pred` - the SQL form, for sweep
    selectors, the re-drive and the assembly queries.
  * :func:`is_under_takedown` - the per-row form, for a file a caller already loaded.
"""

from __future__ import annotations

from typing import TypeGuard

from sqlalchemy.sql.elements import ColumnElement

from app.models.media import MediaFile


def under_takedown_pred() -> ColumnElement[bool]:
    """The SQL condition "this ``MediaFile`` row is under takedown".

    The bare column, not ``IS TRUE``: PostgreSQL proves the partial takedown review index's
    ``WHERE is_quarantined OR legal_hold`` from the bare column only, so ``IS TRUE`` reads every
    row of ``media_file``. Selectable as a column too (``held`` in ``live.assembly_queries``).
    """
    return MediaFile.is_quarantined.expression


def not_under_takedown_pred() -> ColumnElement[bool]:
    """Files an automatic sweep may pick up: not quarantined, whatever ``status`` reads.

    A quarantined file normally shows ``QUARANTINED``, which no sweep selects; but a row an older
    direct status write knocked out of it still read as stuck, failed or unfinished, and every
    sweep re-dispatched it (and the resets deleted its transcript, the takedown's evidence).
    ``IS false`` rather than ``NOT``: the column is NOT NULL with a false default.
    """
    return MediaFile.is_quarantined.is_(False)


def is_under_takedown(file: MediaFile | None) -> TypeGuard[MediaFile]:
    """Whether the loaded ``file`` is under takedown; ``None`` (no file) is not.

    A ``TypeGuard``, not a ``TypeIs``: a ``False`` answer may still be a ``MediaFile``.
    """
    return file is not None and bool(file.is_quarantined)
