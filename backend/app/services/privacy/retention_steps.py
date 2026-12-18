"""The steps of the privacy retention sweep (issue #1132, plan 7.3).

One beat task (``tasks/privacy_retention.py``) runs these four steps in order, each bounded to
:data:`BATCH` rows per run and independent of the others: a step that fails logs, reports
``error`` and the rest still run. Every step is a no-op while its setting says "keep".

1. **Profile expiry** (``privacy.profile_inactivity_expiry_days`` > 0): profiles nobody has used
   for that long and that are not named on a held file's speaker. The action is the setting
   ``privacy.profile_expiry_action``: ``erase_voiceprints`` (a ``profile`` purge, the profile and
   its name stay) or ``delete_profile`` (the profile and every copy of its voice). Both write a
   consent record with ``method="retention"``.
2. **Consent records** past ``retain_until`` (set by the v498 guard when the subject is gone and
   ``privacy.consent_record_retention_days`` > 0).
3. **Exports**: a ``ready`` archive past ``expires_at`` has its object removed, every version and
   verified, before the row says ``expired``; a ``pending`` / ``running`` job older than
   :data:`STALE_EXPORT_HOURS` becomes ``failed`` with ``error_code="stale"``.
4. **Request log**: closed data subject requests past ``retain_until``.

SQL lives in the repositories (``profile_privacy_queries``, ``consent_record_queries``,
``export_queries``, ``dsr_queries``); this module only orders and bounds the work.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from datetime import timedelta
from typing import TYPE_CHECKING
from typing import Any

from app.core.privacy_defaults import DEFAULT_PRIVACY_PROFILE_EXPIRY_ACTION
from app.core.privacy_defaults import DEFAULT_PRIVACY_PROFILE_INACTIVITY_EXPIRY_DAYS
from app.core.privacy_defaults import PRIVACY_PROFILE_EXPIRY_ACTION_KEY
from app.core.privacy_defaults import PRIVACY_PROFILE_INACTIVITY_EXPIRY_DAYS_KEY
from app.core.privacy_defaults import PROFILE_EXPIRY_DELETE_PROFILE
from app.services.privacy import consent_record_queries
from app.services.privacy import dsr_queries
from app.services.privacy import export_queries
from app.services.privacy import profile_lifecycle
from app.services.privacy import profile_privacy_queries

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

#: Rows one step handles per run; the next daily run takes the rest.
BATCH = 200
#: A job still ``pending`` / ``running`` after this long lost its worker.
STALE_EXPORT_HOURS = 6
STALE_EXPORT_ERROR_CODE = "stale"

SessionFactory = Callable[[], "Session"]
StepResult = dict[str, Any]


def expire_profiles(session_factory: SessionFactory, now: datetime) -> StepResult:
    """Step 1. Returns ``{"status", "expired", "errors"}`` (``status`` ``disabled`` when off)."""
    from app.services.system.system_settings_service import get_setting
    from app.services.system.system_settings_service import get_setting_int

    db = session_factory()
    try:
        days = get_setting_int(
            db,
            PRIVACY_PROFILE_INACTIVITY_EXPIRY_DAYS_KEY,
            DEFAULT_PRIVACY_PROFILE_INACTIVITY_EXPIRY_DAYS,
        )
        if days <= 0:
            return {"status": "disabled", "expired": 0, "errors": 0}
        action = str(
            get_setting(
                db, PRIVACY_PROFILE_EXPIRY_ACTION_KEY, DEFAULT_PRIVACY_PROFILE_EXPIRY_ACTION
            )
        )
        deleting = action == PROFILE_EXPIRY_DELETE_PROFILE
        ids = profile_privacy_queries.stale_profiles_batch(
            db, now - timedelta(days=days), None, BATCH, skip_erased=not deleting
        )
        # One statement for the batch; each profile is then handled in its own session.
        profiles = profile_privacy_queries.profiles_by_ids(db, ids)
    finally:
        db.close()

    expired = errors = skipped_held = 0
    for detached in profiles:
        profile_id = detached.id
        db = session_factory()
        try:
            profile = db.merge(detached, load=False)
            if deleting:
                profile_lifecycle.delete_profile(db, profile, actor=None, reason="retention")
            else:
                profile_lifecycle.expire_profile_voiceprints(db, profile)
            expired += 1
        except profile_lifecycle.ProfileOnHeldFileError:
            db.rollback()
            skipped_held += 1
        except Exception:
            db.rollback()
            errors += 1
            logger.exception("privacy retention: profile %s could not be expired", profile_id)
        finally:
            db.close()
    return {
        "status": "ok",
        "action": action,
        "expired": expired,
        "skipped_held": skipped_held,
        "errors": errors,
    }


def delete_expired_consent_records(session_factory: SessionFactory, now: datetime) -> StepResult:
    """Step 2: records past ``retain_until``. The guard refuses any other delete."""
    db = session_factory()
    try:
        deleted = consent_record_queries.delete_expired_records(
            db, consent_record_queries.expired_records_batch(db, now, BATCH)
        )
        db.commit()
        return {"status": "ok", "deleted": deleted}
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def expire_exports(session_factory: SessionFactory, now: datetime) -> StepResult:
    """Step 3: remove expired archives (verified) and fail jobs that lost their worker."""
    from app.services.storage.minio_service import delete_file

    db = session_factory()
    try:
        due = export_queries.due_expiry_batch(db, now, BATCH)
    finally:
        db.close()
    gone: list[int] = []
    errors = 0
    for export_id, object_key in due:
        try:
            # Every version of the object, and a raise when one survives: the row only says
            # ``expired`` once the archive really is gone.
            delete_file(str(object_key))
            gone.append(int(export_id))
        except Exception:  # per-row isolation: one stuck archive must not stop the others
            errors += 1
            logger.exception("privacy retention: export %s archive could not be removed", export_id)
    db = session_factory()
    try:
        expired = export_queries.mark_expired_batch(db, gone)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    db = session_factory()
    try:
        stale_ids = export_queries.stale_running_batch(
            db, now - timedelta(hours=STALE_EXPORT_HOURS), BATCH
        )
        failed = export_queries.mark_failed_batch(db, stale_ids, STALE_EXPORT_ERROR_CODE)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    return {"status": "ok", "expired": expired, "failed_stale": failed, "errors": errors}


def delete_expired_requests(session_factory: SessionFactory, now: datetime) -> StepResult:
    """Step 4: closed requests past ``retain_until``."""
    db = session_factory()
    try:
        deleted = dsr_queries.delete_batch(db, dsr_queries.expired_closed_batch(db, now, BATCH))
        db.commit()
        return {"status": "ok", "deleted": deleted}
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


STEPS: tuple[tuple[str, Callable[[SessionFactory, datetime], StepResult]], ...] = (
    ("profiles", expire_profiles),
    ("consent_records", delete_expired_consent_records),
    ("exports", expire_exports),
    ("requests", delete_expired_requests),
)


def run_sweep(session_factory: SessionFactory, now: datetime) -> dict[str, StepResult]:
    """Run every step; a failing step is reported as ``{"status": "error"}``, never raised."""
    results: dict[str, StepResult] = {}
    for name, step in STEPS:
        try:
            results[name] = step(session_factory, now)
        except Exception:
            logger.exception("privacy retention: step %s failed", name)
            results[name] = {"status": "error"}
    return results
