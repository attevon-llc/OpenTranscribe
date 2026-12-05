"""The prepare phase: scope the run from what exists NOW (privacy invariant P1).

A speaker becomes an item only if its document is in the SOURCE legacy index. Its scope (the
file's owner and organization) is judged by the privacy policy in one batch per page
(``policy.voiceprint_decisions``), and a file whose consent is ``declined`` is recorded as
``skipped_privacy`` up front by ``repository.insert_items_page``. One page of 10,000 speaker ids
per step: the OpenSearch read with no session open, then one short write session with one
``INSERT ... SELECT unnest`` (no query per row). After the last page, file phases are made equal,
the totals start at the item counts and the run moves to ``embed_1``.
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.privacy.policy import voiceprint_decisions
from app.services.voiceprint_upgrade import _db
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade import source_index
from app.services.voiceprint_upgrade.repository.runs import RunRow
from app.services.voiceprint_upgrade.step_types import StepResult
from app.services.voiceprint_upgrade.vocab import ItemStatus
from app.services.voiceprint_upgrade.vocab import Phase
from app.services.voiceprint_upgrade.vocab import zero_totals

logger = logging.getLogger(__name__)

_COUNTED = (
    ItemStatus.DONE,
    ItemStatus.SKIPPED_MEDIA_MISSING,
    ItemStatus.SKIPPED_PRIVACY,
    ItemStatus.FAILED,
    ItemStatus.REVIEW,
)


def totals_from_counts(counts: dict[tuple[int, str], int]) -> dict[str, Any]:
    """The ``totals`` object that matches a ``{(phase, status): n}`` recount exactly."""
    totals: dict[str, Any] = zero_totals()
    counted = {s.value for s in _COUNTED}
    for (phase, status), n in counts.items():
        bucket: dict[str, int] = totals["by_phase"][str(phase)]
        totals["total"] += n
        bucket["total"] += n
        if status in counted:
            totals[status] += n
            bucket[status] += n
    return totals


def run_prepare(run: RunRow) -> StepResult:
    """Scope one page of the source index into items; finish the phase after the last page."""
    after = run.cursor.get("scope_after") if run.cursor else None
    page = source_index.scope_page(run.source_index, after)
    with _db.session_scope() as db:
        if page.speaker_ids:
            scopes = repo.scopes_of_speakers(db, page.speaker_ids)
            decisions = voiceprint_decisions(db, scopes)
            denied = [scope for scope, d in decisions.items() if not d.enabled]
            # A scope the policy could not judge is denied too (the policy fails closed).
            denied += [scope for scope in scopes if scope not in decisions]
            counts = repo.insert_items_page(
                db,
                run.id,
                page.speaker_ids,
                [(int(owner or 0), org) for owner, org in denied],
            )
            logger.info(
                "Voiceprint upgrade %s scope page: %d pending, %d skipped by privacy",
                run.uuid,
                counts.pending,
                counts.skipped_privacy,
            )
        if page.after is not None and page.speaker_ids:
            repo.set_run_progress(db, run.id, Phase.PREPARE, {"scope_after": page.after})
            return StepResult.pace()
        repo.harmonize_file_phases(db, run.id)
        repo.replace_totals(db, run.id, totals_from_counts(repo.item_status_counts(db, run.id)))
        repo.set_run_progress(db, run.id, Phase.EMBED_1, {})
    return StepResult.pace()
