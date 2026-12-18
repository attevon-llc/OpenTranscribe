"""Request-side half of the segment-edit mask-echo refusal (E-1).

Resolves the editor's redaction policy exactly as the transcript read does, so the fragments
refused are the ones that editor's own screen showed.
"""

from fastapi import HTTPException
from fastapi import status
from sqlalchemy.orm import Session

from app.core.tenancy import OrgScope
from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment
from app.models.user import User
from app.services.access.platform_bypass import PlatformBypass
from app.services.redaction.edit_guard import echoed_mask_fragments
from app.services.redaction.service import RedactionService

from .redaction_gate import _resolve_redaction_for_request


def refuse_masked_text_write(
    db: Session,
    db_file: MediaFile,
    segment: TranscriptSegment,
    new_text: str,
    current_user: User,
    *,
    bypass: PlatformBypass,
    organization_id: OrgScope,
) -> None:
    """Raise 422 when ``new_text`` carries a mask for ``segment``'s stored original.

    Raises:
        HTTPException: 422 when the text carries a mask fragment; 503 when the editor's
            redaction policy cannot be resolved (the read path's fail-closed answer).
    """
    cfg, _ = _resolve_redaction_for_request(
        db, db_file, current_user, bypass=bypass, redact=True, organization_id=organization_id
    )
    stored = str(segment.text)
    _, applied = RedactionService.mask_segment(
        stored, segment.redactions, segment.words, cfg, set()
    )
    echoed = echoed_mask_fragments(stored, new_text, applied, str(cfg.style))
    if echoed:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "The edit contains redaction placeholders, which would overwrite the original "
                "text. Reveal the segment before editing it."
            ),
        )
