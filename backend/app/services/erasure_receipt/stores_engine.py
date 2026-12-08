"""What the engine holds for the erased files, counted by the engine (``JobsService.Holdings``).

The engine keeps cached job results, spool files and running jobs per file. ``Forget`` removes
them and ``Holdings`` reports them without removing anything, so the receipt counts before the
destroy and after it: the difference is what the engine forgot, and anything left is a residual.
"""

from __future__ import annotations

from app.services.erasure_receipt.types import Captured
from app.services.erasure_receipt.types import ErasureScope

#: The engine refuses a larger ask (``MAX_HOLDINGS_REFS`` in ``grpc/jobs.rs``).
HOLDINGS_BATCH = 1000


def engine_job_cache(scope: ErasureScope, captured: Captured) -> int:
    """Results, files and running jobs the engine holds for the captured files.

    Raises when the engine cannot be asked (``measure_all`` then reports the store as unverified,
    never as empty). A deployment with no engine holds nothing.
    """
    from app.engine_client.client import engine_registered
    from app.engine_client.client import get_client

    if not engine_registered() or not captured.file_uuids:
        return 0
    client = get_client()
    total = 0
    for start in range(0, len(captured.file_uuids), HOLDINGS_BATCH):
        held = client.held_file_state(captured.file_uuids[start : start + HOLDINGS_BATCH])
        total += held.results_held + held.spool_files_held + held.jobs_running
    return total
