"""Probe the engine's redaction detectors at startup, so an outage is logged before a user meets it.

Until v0.8.0 this module built Presidio and loaded the toxicity model in the API process on
a daemon thread (issue #74: a ~10 s ``AnalyzerEngine`` build, issue #1190: a ~12 s
``unitary/toxic-bert`` load, both otherwise paid on the first masked request). The models now
run in the engine (``Text.DetectPii``, ``Text.Classify``), so there is nothing to build here.
What is left is the operator signal: when this deployment redacts, ask the engine once whether
it serves the roles and models the detectors will call, and log a warning naming what it does
not. The detectors still fail closed on every call; this only makes the reason visible early.

The constraints that shaped the warm-up still hold for the probe:

- **Startup must not block.** The gate query and the capacity call run on a daemon thread, so
  the lifespan pays only ``Thread.start()``.
- **Only a redacting deployment asks.** The gate is
  :func:`~app.services.redaction.config.redaction_is_in_use` (derived, not configured).
- **A failure is never fatal**: it is logged and swallowed.
"""

from __future__ import annotations

import logging
import threading

from app.core.config import settings

logger = logging.getLogger(__name__)

_probe_thread: threading.Thread | None = None


def probe_detectors(*, use_gliner: bool) -> dict[str, bool]:
    """Ask the engine whether it serves PII analysis and the English toxicity model.

    Args:
        use_gliner: Whether the PII detector will name the GLiNER span model.

    Returns:
        ``{"pii": ..., "toxicity": ...}``: True when the engine serves it.
    """
    from app.services.redaction.detectors import DetectorUnavailableError
    from app.services.redaction.detectors import pii_engine
    from app.services.redaction.detectors import toxicity

    status: dict[str, bool] = {}
    for name, probe in (
        ("pii", lambda: pii_engine.probe({"pii_use_gliner": use_gliner})),
        ("toxicity", lambda: toxicity.probe(None)),
    ):
        try:
            probe()
            status[name] = True
        except DetectorUnavailableError as exc:
            logger.warning(
                "Redaction detector %s is unavailable: %s. Scans will report it skipped and "
                "the maskers that rely on it will withhold text.",
                name,
                exc,
            )
            status[name] = False
    logger.info("Redaction detectors in the engine: %s", status)
    return status


def _probe_if_in_use() -> None:
    """Gate on the DB, then probe. Runs entirely on the background thread."""
    from app.db.session_utils import session_scope
    from app.services.redaction.config import redaction_is_in_use
    from app.services.system.system_settings_service import get_setting_bool

    try:
        with session_scope() as db:
            in_use = redaction_is_in_use(db)
            use_gliner = get_setting_bool(
                db, "redaction.pii_use_gliner", settings.REDACTION_PII_USE_GLINER
            )
    except Exception:  # never let a probe decision surface
        logger.warning("Could not decide whether to probe the redaction detectors", exc_info=True)
        return

    # The session is closed before the engine is asked: a network wait inside a transaction is
    # this repo's most repeated defect (see scripts/guards/audit-session-lifetime.py).
    if not in_use:
        logger.info(
            "Redaction detector probe skipped: no user has redaction enabled and no admin "
            "force floor is set."
        )
        return
    try:
        probe_detectors(use_gliner=use_gliner)
    except Exception:  # an operator signal must not raise into startup
        logger.warning("Redaction detector probe failed", exc_info=True)


def start_detector_probe() -> threading.Thread:
    """Start the background probe. Returns the thread, or the one already running."""
    global _probe_thread
    running = _probe_thread
    if running is not None and running.is_alive():
        return running
    thread = threading.Thread(target=_probe_if_in_use, name="redaction-probe", daemon=True)
    _probe_thread = thread
    thread.start()
    return thread
