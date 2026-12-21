"""The refusal an admin recovery answers for a file in the trash (owner ruling 2026-12-21).

No automatic recovery picks up a trashed file, and the admin recovery of one task agrees: the
file is restored first, which puts it back in front of recovery. A 409 with a stable code,
shaped like the takedown refusal (``takedown.takedown_refusal``).
"""

from __future__ import annotations

from app.core.exceptions import ConflictError

#: The ``detail.error`` code of the refusal.
FILE_IN_TRASH = "file_in_trash"
#: Its fixed ``detail.message``.
TRASH_REFUSAL = "This file is in the trash. Restore it to process or recover it again."


class FileInTrashError(ConflictError):
    """A recovery refused because the file is in the trash (HTTP 409)."""

    def __init__(self) -> None:
        """Carry the fixed trash refusal detail."""
        super().__init__({"error": FILE_IN_TRASH, "message": TRASH_REFUSAL})
