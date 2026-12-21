"""Required legal documents before processing (the "processing gate").

An operator can require that the OWNER of a file has accepted the current text of one or more
legal documents before anything processes that file: transcription, speaker detection, URL
ingest, and the AI steps that run on an existing transcript (summaries, redaction detection,
speaker identification). Two ``SystemSettings`` rows drive it
(``core/constants.LEGAL_PROCESSING_*``); an empty key list, the community default, turns it off.

Rules:

* **The subject is the file's owner and the file's organization, never the actor.** An admin
  retrying a member's file neither launders the member's missing acceptance nor covers it with
  the admin's own.
* **Fail closed.** A configured key the active document provider does not serve refuses with
  ``legal_document_unavailable`` (a typo never disables the gate); a settings or acceptance
  read that raises refuses with ``legal_gate_unavailable``.
* A changed document text (new sha256) needs a fresh acceptance: matching is on the hash.

Every entry point that starts processing calls :func:`require_processing_allowed` (routes) or
:func:`check_processing_allowed` (tasks that record a refusal instead of raising), and
``tasks/transcription/dispatch._run_pre_dispatch_gate`` calls it FIRST as the backstop.
``tests/unit/privacy/test_processing_gate_coverage.py`` derives the entry points from the code and
fails on an unchecked one.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from app.core.constants.accounts import DEFAULT_LEGAL_PROCESSING_ACCEPTANCE_SCOPE
from app.core.constants.accounts import LEGAL_PROCESSING_ACCEPTANCE_SCOPE_KEY
from app.core.constants.accounts import LEGAL_PROCESSING_ACCEPTANCE_SCOPES
from app.core.constants.accounts import LEGAL_PROCESSING_GATE_TTL_SECONDS
from app.core.constants.accounts import LEGAL_PROCESSING_REQUIRED_KEYS_KEY
from app.core.env import testing_mode
from app.legal import processing_gate_queries as gate_queries
from app.legal import registry
from app.services.takedown.takedown_refusal import FILE_UNDER_TAKEDOWN

if TYPE_CHECKING:
    from app.models.media import MediaFile
    from app.tasks.transcription.hooks import LegalAcceptanceRequiredError

logger = logging.getLogger(__name__)

REASON_ACCEPTANCE_REQUIRED = "legal_acceptance_required"
REASON_DOCUMENT_UNAVAILABLE = "legal_document_unavailable"
REASON_GATE_UNAVAILABLE = "legal_gate_unavailable"


@dataclass(frozen=True)
class ProcessingRefusal:
    """Why processing of a file was refused, and which documents are involved."""

    code: str
    document_keys: tuple[str, ...]

    @property
    def message(self) -> str:
        """A one-line, stable description stored as a file's last error."""
        return f"{self.code}: {', '.join(self.document_keys) or '-'}"


#: What :func:`refusal_for_file` answers for a file under takedown (D-046). The code is the
#: takedown refusal's own (``takedown_refusal.FILE_UNDER_TAKEDOWN``); no document is involved.
TAKEDOWN_REFUSAL = ProcessingRefusal(FILE_UNDER_TAKEDOWN, ())


@dataclass(frozen=True)
class GateConfig:
    """The resolved settings. ``required_keys`` empty means the gate is off."""

    required_keys: tuple[str, ...]
    scope: str


_cache_lock = threading.Lock()
_cached: tuple[float, GateConfig] | None = None


def parse_required_keys(raw: str | None) -> tuple[str, ...]:
    """Split the stored comma-separated list; order-preserving, de-duplicated, no blanks."""
    seen: dict[str, None] = {}
    for part in (raw or "").split(","):
        key = part.strip()
        if key:
            seen.setdefault(key, None)
    return tuple(seen)


def invalidate_cache() -> None:
    """Forget the cached configuration (after a settings write, and in tests)."""
    global _cached
    with _cache_lock:
        _cached = None


def _cache_disabled() -> bool:
    # The same escape hatches as ``services/system/settings_cache``: TTL 0, and the test suite, where
    # settings rows live in a rolled-back savepoint and a cached answer would leak across tests.
    from app.core.config import settings

    return settings.SETTINGS_CACHE_TTL <= 0 or testing_mode()


def read_config(db: Session) -> GateConfig:
    """The gate configuration, cached for ``LEGAL_PROCESSING_GATE_TTL_SECONDS``.

    A miss reads the DB in ONE query. An unknown stored scope reads as ``"user"``, the
    narrowest one, so a bad row can only make the gate stricter.

    Raises:
        Exception: Whatever the settings read raised; callers turn it into a refusal.
    """
    global _cached
    from app.services.system.system_settings_service import get_settings_map

    now = time.monotonic()
    use_cache = not _cache_disabled()
    with _cache_lock:
        if use_cache and _cached is not None and _cached[0] > now:
            return _cached[1]
    values = get_settings_map(
        db, [LEGAL_PROCESSING_REQUIRED_KEYS_KEY, LEGAL_PROCESSING_ACCEPTANCE_SCOPE_KEY]
    )
    scope = (
        values.get(LEGAL_PROCESSING_ACCEPTANCE_SCOPE_KEY)
        or DEFAULT_LEGAL_PROCESSING_ACCEPTANCE_SCOPE
    )
    if scope not in LEGAL_PROCESSING_ACCEPTANCE_SCOPES:
        scope = "user"
    config = GateConfig(
        required_keys=parse_required_keys(values.get(LEGAL_PROCESSING_REQUIRED_KEYS_KEY)),
        scope=scope,
    )
    with _cache_lock:
        _cached = (now + LEGAL_PROCESSING_GATE_TTL_SECONDS, config)
    return config


def _evaluate(
    db: Session, config: GateConfig, owner_user_id: int, organization_id: int | None
) -> ProcessingRefusal | None:
    docs: list[registry.LegalDocument] = []
    unavailable = []
    for key in config.required_keys:
        doc = registry.get_document(key)
        if doc is None:
            unavailable.append(key)
        else:
            docs.append(doc)
    if unavailable:
        return ProcessingRefusal(REASON_DOCUMENT_UNAVAILABLE, tuple(unavailable))

    accepted: set[str] = set()
    if config.scope in ("user", "either"):
        accepted = gate_queries.user_accepted_keys(db, owner_user_id, docs)
    pending = [doc for doc in docs if doc.key not in accepted]
    if pending and config.scope in ("organization", "either") and organization_id is not None:
        accepted |= gate_queries.org_accepted_keys(db, organization_id, pending)
    missing = [doc.key for doc in docs if doc.key not in accepted]
    if missing:
        return ProcessingRefusal(REASON_ACCEPTANCE_REQUIRED, tuple(missing))
    return None


def check_processing_allowed(
    db: Session, *, owner_user_id: int, organization_id: int | None
) -> ProcessingRefusal | None:
    """``None`` when processing a file of *owner_user_id* in *organization_id* may start.

    Off (no required keys) costs the cached settings read and nothing else. Never raises: a
    failed read is the ``legal_gate_unavailable`` refusal, not an allowance.
    """
    try:
        config = read_config(db)
    except Exception:
        logger.exception("Legal processing gate: settings read failed; refusing")
        return ProcessingRefusal(REASON_GATE_UNAVAILABLE, ())
    if not config.required_keys:
        return None
    try:
        return _evaluate(db, config, int(owner_user_id), organization_id)
    except Exception:
        logger.exception("Legal processing gate: acceptance read failed; refusing")
        return ProcessingRefusal(REASON_GATE_UNAVAILABLE, config.required_keys)


def require_processing_allowed(
    db: Session, *, owner_user_id: int, organization_id: int | None
) -> None:
    """Raise ``LegalAcceptanceRequiredError`` when :func:`check_processing_allowed` refuses."""
    refusal = check_processing_allowed(
        db, owner_user_id=owner_user_id, organization_id=organization_id
    )
    if refusal is not None:
        raise refusal_error(refusal)


def require_processing_allowed_for_file(db: Session, media_file: MediaFile) -> None:
    """:func:`require_processing_allowed` for a ``MediaFile``'s owner and organization.

    A file under takedown is refused first (409 ``file_under_takedown``,
    ``takedown_processing_hold.refuse_if_under_takedown``). The single-file reprocess, retry,
    recover and summary routes call this form; ``test_processing_gate_coverage.py`` only proves
    that a route reaches SOME gate call (by name), not this one, so the takedown refusal of each
    route is pinned by ``tests/api/test_takedown_content_refusals.py`` instead.
    """
    from app.services.takedown.takedown_processing_hold import refuse_if_under_takedown

    refuse_if_under_takedown(media_file)
    require_processing_allowed(
        db,
        owner_user_id=int(media_file.user_id),
        organization_id=media_file.organization_id,
    )


def check_processing_allowed_for_file(
    db: Session, media_file: MediaFile
) -> ProcessingRefusal | None:
    """:func:`check_processing_allowed` for a ``MediaFile``'s owner and organization."""
    return check_processing_allowed(
        db,
        owner_user_id=int(media_file.user_id),
        organization_id=media_file.organization_id,
    )


def refusal_error(refusal: ProcessingRefusal) -> LegalAcceptanceRequiredError:
    """The HTTP-shaped exception for *refusal* (403, or 503 when the gate cannot decide)."""
    from app.tasks.transcription.hooks import LegalAcceptanceRequiredError

    return LegalAcceptanceRequiredError(refusal.code, refusal.document_keys)


def mark_file_refused(db: Session, file_id: int, refusal: ProcessingRefusal) -> None:
    """Record *refusal* on a file that was already queued for processing, and commit.

    The file goes to ERROR with the refusal as its last error and a permanent error category,
    so automatic retry and recovery never pick it up again (they would only be refused again).
    """
    from app.core.enums import FileStatus
    from app.services.files.file_status import update_media_file_status
    from app.utils.error_classification import ErrorCategory

    media_file = gate_queries.media_file(db, file_id)
    if media_file is None:
        return
    media_file.last_error_message = refusal.message
    media_file.error_category = ErrorCategory.LEGAL_ACCEPTANCE_REQUIRED.value
    update_media_file_status(db, file_id, FileStatus.ERROR)


def refusal_for_file(
    *, file_uuid: str | None = None, file_id: int | None = None
) -> ProcessingRefusal | None:
    """The gate's answer for one file, in a short session of its own (for task bodies).

    The ONE task-side backstop of the AI and cloud work on an existing file (summary, topics,
    speaker identification, a manual speaker re-detection): a file under takedown is refused
    first (:data:`TAKEDOWN_REFUSAL`, D-046), whatever its legal hold, and the
    post-transcription sweep produces the missing results after its release. ``None`` for a
    file that does not exist: the task's own not-found handling applies.
    """
    from app.db.session_utils import session_scope

    if (file_uuid is None) == (file_id is None):
        raise TypeError("pass exactly one of file_uuid= / file_id=")
    with session_scope() as db:
        resolved = _resolve_file_id(db, file_id=file_id, file_uuid=file_uuid)
        if resolved is None:
            return None
        if _under_takedown(db, resolved):
            return TAKEDOWN_REFUSAL
        owner = gate_queries.file_owner(db, file_id=resolved)
        if owner is None:
            return None
        return check_processing_allowed(db, owner_user_id=owner[0], organization_id=owner[1])


def takedown_refusal_for_file(*, file_uuid: str) -> ProcessingRefusal | None:
    """Only the takedown half of :func:`refusal_for_file`, for work already past the legal gate.

    A pipeline's own post stage was gated at dispatch, but a takedown can land while it waits.
    """
    from app.db.session_utils import session_scope

    with session_scope() as db:
        resolved = _resolve_file_id(db, file_id=None, file_uuid=file_uuid)
        if resolved is not None and _under_takedown(db, resolved):
            return TAKEDOWN_REFUSAL
        return None


def _resolve_file_id(db: Session, *, file_id: int | None, file_uuid: str | None) -> int | None:
    if file_id is not None:
        return int(file_id)
    from app.services.files.file_task_queries import file_id_for_uuid

    return file_id_for_uuid(db, file_uuid)


def _under_takedown(db: Session, file_id: int) -> bool:
    from app.services.takedown.takedown_record_queries import is_quarantined

    return is_quarantined(db, file_id)


def skipped_result(refusal: ProcessingRefusal) -> dict:
    """What a task returns when the gate refused it: skipped, never an error or a retry."""
    return {"status": "skipped", "reason": refusal.code, "documents": list(refusal.document_keys)}
