"""The notice that a stored local model the engine does not serve was replaced by the default.

v0.7.0 runs every local model in the engine, which serves fewer models than the Python worker of
earlier releases did. The ``v496_replace_unserved_local_models`` revision rewrote each stored
choice naming one of the others (the deployment default, a user's local configuration, a queued
file's request) to the default model and wrote what it changed to ``system_settings`` under
:data:`~app.core.constants.asr.ASR_MODEL_REPLACEMENT_RECORD_KEY`. The administrator's model panel
shows the replaced deployment default once, until it is dismissed or another model is picked.

A value set outside the database (``WHISPER_MODEL``) is never rewritten; it is read as the
default model (``local_asr_catalog.served_model_id``) and the panel says so for as long as it is
set, because only the operator can change it.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING
from typing import Literal
from typing import TypedDict

from app.core import local_asr_catalog
from app.core.constants.asr import ASR_MODEL_REPLACEMENT_RECORD_KEY
from app.services.system import system_settings_service

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


class ModelReplacement(TypedDict):
    """What the panel shows: the model asked for, and where the request came from."""

    replaced_model: str
    #: ``upgrade``: the revision rewrote the stored default (dismissable). ``configuration``: the
    #: configured value still names a model the engine does not serve.
    source: Literal["upgrade", "configuration"]


def _record(db: Session) -> dict | None:
    raw = system_settings_service.get_setting(db, ASR_MODEL_REPLACEMENT_RECORD_KEY, None)
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        logger.warning("Ignoring an unreadable %s record", ASR_MODEL_REPLACEMENT_RECORD_KEY)
        return None
    return value if isinstance(value, dict) else None


def replacement_notice(db: Session, configured: str) -> ModelReplacement | None:
    """The replacement the administrator has not seen yet, if any.

    Args:
        db: Database session.
        configured: The stored or environment model name, before it is read as a served one.

    Returns:
        The configured value when the engine does not serve it, else the default the upgrade
        replaced while its notice is not dismissed, else ``None``.
    """
    entry = local_asr_catalog.find(configured) if configured else None
    if configured and (entry is None or not entry.engine_served):
        return {"replaced_model": configured, "source": "configuration"}
    record = _record(db)
    if record and record.get("local_model") and not record.get("notice_dismissed"):
        return {"replaced_model": str(record["local_model"]), "source": "upgrade"}
    return None


def dismiss_notice(db: Session) -> None:
    """Mark the upgrade's notice as seen; the record itself is kept (commits)."""
    record = _record(db)
    if not record or not record.get("local_model") or record.get("notice_dismissed"):
        return
    record["notice_dismissed"] = True
    system_settings_service.set_setting(db, ASR_MODEL_REPLACEMENT_RECORD_KEY, json.dumps(record))
