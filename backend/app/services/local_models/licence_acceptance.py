"""Model licence acceptance (D15): the engine's record file, its import, and the admin append.

The record is ``<models>/engine/licences/acceptances.jsonl``, one ``ot-licence-acceptance/v1``
line per acceptance. The setup and download scripts write it through ``ot-engine models pull``
(``engine/crates/ot-engine-server/src/models/acceptance.rs``); the admin UI writes it here with the
same key order and compact separators. The engine reads the file, so a line written here is an
acceptance for the engine too. The database is the application's copy: ``import_file`` is
idempotent on the SHA-256 of each line.

Which models need acceptance, and which licence version is current, is the manifest's
(``engine/models/manifest.toml``, ``[sets.<name>.acceptance]``); the catalog repeats the version
(``LocalAsrModel.licence_sha256``) and ``scripts/build/generate-engine-model-catalog.py --check`` keeps
the two equal.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Protocol
from uuid import UUID
from uuid import uuid4

from sqlalchemy.orm import Session

from app.core import local_asr_catalog as catalog
from app.core.constants.local_models import MODEL_LICENCES_DIR
from app.core.exceptions import ConflictError
from app.services.local_models import licence_acceptance_queries as queries

logger = logging.getLogger(__name__)

SCHEMA = "ot-licence-acceptance/v1"
LOG_FILE = "acceptances.jsonl"
METHODS = ("setup_script", "download_script", "flag", "first_run_ui", "admin_ui")
_SHA = re.compile(r"[0-9a-f]{64}")
TOOL_VERSION = "app"


class LicensedModel(Protocol):
    """What an acceptance needs of a model: a catalog row or a streaming model set."""

    @property
    def id(self) -> str:
        """The id the API names the model by."""
        ...

    @property
    def engine_id(self) -> str:
        """The model set an acceptance record names."""
        ...

    @property
    def licence_id(self) -> str:
        """The licence id written into the record."""
        ...

    @property
    def licence_sha256(self) -> str:
        """The licence version an acceptance must name."""
        ...

    @property
    def acceptance_required(self) -> bool:
        """Whether the licence must be accepted first."""
        ...


@dataclass(frozen=True)
class ImportResult:
    """What one import did."""

    inserted: int
    skipped_malformed: int


def log_path() -> Path:
    """The record file inside the mounted licences directory."""
    return Path(MODEL_LICENCES_DIR) / LOG_FILE


def _parse(line: str) -> dict[str, object] | None:
    """The insert parameters of one valid line, or ``None`` for anything malformed."""
    try:
        raw = json.loads(line)
        by = raw["accepted_by"]
        accepted_at = datetime.fromisoformat(str(raw["accepted_at"]).replace("Z", "+00:00"))
        user_uuid = UUID(by["user_uuid"]) if by.get("user_uuid") else None
        row: dict[str, object] = {
            "uuid": uuid4(),
            "model_id": str(raw["model_id"]),
            "licence_id": str(raw["licence_id"]),
            "licence_sha256": str(raw["licence_sha256"]),
            "accepted_at": accepted_at,
            "accepted_by_kind": str(by["kind"]),
            "accepted_by_user_uuid": user_uuid,
            "accepted_by_os_user": by.get("os_user"),
            "accepted_by_host": by.get("host"),
            "method": str(raw["method"]),
            "tool_version": str(raw["tool_version"]),
        }
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    valid = (
        raw.get("schema") == SCHEMA
        and bool(_SHA.fullmatch(str(row["licence_sha256"])))
        and row["method"] in METHODS
        and row["accepted_by_kind"] in ("os_user", "app_user")
        and (row["accepted_by_kind"] == "app_user") == (user_uuid is not None)
        and accepted_at.tzinfo is not None
    )
    return row if valid else None


def import_file(db: Session, path: Path | None = None) -> ImportResult:
    """Insert every unseen line of the record file; a malformed line is skipped and counted.

    A missing file is an empty record (nothing accepted). The caller commits.
    """
    target = path or log_path()
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ImportResult(0, 0)
    skipped = 0
    rows: list[dict[str, object]] = []
    for line in (ln for ln in text.splitlines() if ln.strip()):
        row = _parse(line)
        if row is None:
            skipped += 1
            logger.warning("Skipped a malformed line in the model licence record")
            continue
        row["line_sha256"] = hashlib.sha256(line.encode()).hexdigest()
        rows.append(row)
    new_lines = queries.insert_new(db, rows)
    inserted = 0
    for row in rows:
        if row["line_sha256"] in new_lines:
            new_lines.discard(row["line_sha256"])  # a repeated line is one insert, one audit
            inserted += 1
            _audit(row)
    return ImportResult(inserted, skipped)


def _audit(row: dict[str, object]) -> None:
    from app.auth.audit import audit_logger
    from app.auth.audit_events import AuditEventType
    from app.auth.audit_events import AuditOutcome

    audit_logger.log(
        event_type=AuditEventType.ADMIN_SETTINGS_CHANGE,
        outcome=AuditOutcome.SUCCESS,
        details={
            "setting": "model_licence_acceptance",
            "model": row["model_id"],
            "licence_sha256": row["licence_sha256"],
            "method": row["method"],
            "accepted_by_kind": row["accepted_by_kind"],
        },
    )


def is_accepted(db: Session, entry: LicensedModel) -> bool:
    """Whether ``entry`` may be offered: it needs no acceptance, or its current licence has one."""
    if not entry.acceptance_required:
        return True
    return queries.is_accepted(db, entry.engine_id, entry.licence_sha256)


def require_accepted(db: Session, entry: catalog.LocalAsrModel) -> catalog.LocalAsrModel:
    """Return ``entry``, or fail closed with a 409 ``licence_not_accepted``.

    A model that needs no acceptance is never looked up.
    """
    if not is_accepted(db, entry):
        raise ConflictError(
            {
                "code": "licence_not_accepted",
                "message": "The licence of this model has not been accepted.",
            }
        )
    return entry


def accepted_map(db: Session, entries: Sequence[LicensedModel]) -> dict[str, bool]:
    """``catalog id -> accepted`` for a whole page with one query."""
    needing = [e for e in entries if e.acceptance_required]
    seen = queries.accepted_versions(db, [e.engine_id for e in needing])
    return {e.id: (e.engine_id, e.licence_sha256) in seen for e in needing}


def append_admin_acceptance(entry: LicensedModel, *, user_uuid: UUID) -> None:
    """Write an acceptance by an administrator into the record file, under an exclusive lock.

    Raises:
        ValueError: ``entry`` needs no acceptance (nothing to record).
    """
    if not entry.acceptance_required:
        raise ValueError(f"{entry.id} has no licence to accept")
    record = {
        "schema": SCHEMA,
        "model_id": entry.engine_id,
        "licence_id": entry.licence_id,
        "licence_sha256": entry.licence_sha256,
        "accepted_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "accepted_by": {
            "kind": "app_user",
            "os_user": None,
            "host": None,
            "user_uuid": str(user_uuid),
        },
        "method": "admin_ui",
        "tool_version": TOOL_VERSION,
    }
    line = json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n"
    path = log_path()
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)  # the engine's File::lock is the same flock(2)
        data = line.encode()
        if os.write(fd, data) != len(data):
            raise OSError("short write to the licence record")
        os.fsync(fd)
    finally:
        os.close(fd)
