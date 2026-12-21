"""The refusal an action answers for a file under takedown (D-046).

No automatic path re-dispatches a quarantined file, and the user and admin actions agree: a
file under takedown is not recovered, retried, reprocessed or given new content
(``takedown_processing_hold.refuse_if_under_takedown``). The refusal is a 409 with a stable
code, shaped like the legal-hold refusal (``holds.hold_guard.refusal_detail``), so it never reads as a server fault.
Only a caller exempt from quarantine concealment can reach a quarantined file at all.
"""

from __future__ import annotations

from app.core.exceptions import ConflictError

#: The ``detail.error`` code of the refusal.
FILE_UNDER_TAKEDOWN = "file_under_takedown"
#: Its fixed ``detail.message``; a batch row carries the same sentence.
TAKEDOWN_REFUSAL = (
    "This file is under a takedown. It cannot be processed, recovered or replaced until the "
    "takedown is released."
)


class FileUnderTakedownError(ConflictError):
    """An action refused because the file is quarantined (HTTP 409)."""

    def __init__(self) -> None:
        """Carry the fixed takedown refusal detail."""
        super().__init__({"error": FILE_UNDER_TAKEDOWN, "message": TAKEDOWN_REFUSAL})
