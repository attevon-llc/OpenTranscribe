"""OpenSearch snapshot helper for the scheduled-backup feature (issue #242).

When ``backup.include_opensearch`` is enabled, the scheduled backup ALSO takes an
OpenSearch snapshot alongside the ``pg_dump``. OpenSearch snapshots are a *convenience*
— every index is rebuildable from PostgreSQL — so this whole path degrades gracefully:
any failure (repository not registered, ``path.repo`` not allow-listed, OpenSearch
unreachable) is recorded as a clear status sub-object on ``backup.last_result`` and NEVER
affects the success of the PostgreSQL dump.

Repository model (homelab default): a filesystem (``fs``) snapshot repository whose
``location`` lives under the OpenSearch container's ``path.repo`` allow-list. The
``deploy/compose/docker-compose.backup.yml`` overlay bind-mounts that path under ``BACKUP_HOST_PATH`` and
sets ``path.repo`` on the OpenSearch service, so snapshots land beside the ``.dump`` files
when the stack is started with ``--with-backup``. If ``path.repo`` is not configured the
``PUT _snapshot/<repo>`` call fails with a clear ``repository_exception`` and we record an
``unsupported`` status with setup instructions.

S3 repositories (``repository-s3`` plugin) are NOT installed in the shipped OpenSearch
image, so the S3 destination still snapshots to the fs repo (or records ``unsupported`` if
``path.repo`` isn't set). See ``docs-site/docs/operations/backup-restore.md``.

All snapshot names share the ``opentranscribe-YYYYMMDD-HHMMSS`` stem used by the pg dumps,
so the SAME GFS retention selector (``backup_service.select_backups_to_delete``) prunes them.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import UTC
from datetime import datetime
from typing import Any

from opensearchpy.exceptions import NotFoundError
from opensearchpy.exceptions import OpenSearchException

logger = logging.getLogger(__name__)

# Repository name we own + manage idempotently.
REPO_NAME = "opentranscribe_backup"
# In-container snapshot location (relative to the OpenSearch path.repo allow-list root).
# deploy/compose/docker-compose.backup.yml mounts BACKUP_HOST_PATH/opensearch-snapshots here and sets
# path.repo to the parent, so this location is inside the allow-list.
REPO_LOCATION = "/usr/share/opensearch/backups/opensearch-snapshots"

# Snapshot names: opentranscribe-YYYYMMDD-HHMMSS (no .dump suffix → distinct artifact,
# but the same timestamp stem so GFS pruning over names matches the pg dumps).
_SNAP_PREFIX = "opentranscribe-"
# OpenSearch snapshot names must be lowercase; reuse backup_service's regex shape.
_SNAP_RE = re.compile(r"^opentranscribe-(\d{8})-(\d{6})$")

# Bounded waits so a stuck snapshot can never hang the backup task.
_CREATE_TIMEOUT_S = 600  # wait_for_completion ceiling for the create call
_REQUEST_TIMEOUT_S = 60


def _client() -> Any | None:
    """Return the shared OpenSearch client, or None when disabled/unreachable."""
    from app.services.opensearch_service import get_opensearch_client

    return get_opensearch_client()


def is_reachable(client: Any | None = None) -> bool:
    """Cheap liveness probe — never raises."""
    client = client or _client()
    if client is None:
        return False
    try:
        return bool(client.ping())
    except OpenSearchException:  # any cluster/transport failure means "not reachable"
        logger.debug("OpenSearch ping failed", exc_info=True)
        return False


def ensure_repository(client: Any) -> None:
    """Register the fs snapshot repository if it doesn't already exist (idempotent).

    A no-op when the repository already exists with our location. Raises on failure
    (caller wraps and records the status) — the most common failure is ``path.repo``
    not being allow-listed on the OpenSearch container, which surfaces as a
    ``repository_exception``.
    """
    try:
        existing = client.snapshot.get_repository(repository=REPO_NAME)
    except NotFoundError:  # "not found" raises; treat as needs-create
        existing = None

    if existing and REPO_NAME in existing:
        loc = existing[REPO_NAME].get("settings", {}).get("location")
        if loc == REPO_LOCATION:
            logger.debug("OpenSearch snapshot repository %s already registered", REPO_NAME)
            return

    logger.info("Registering OpenSearch snapshot repository %s → %s", REPO_NAME, REPO_LOCATION)
    client.snapshot.create_repository(
        repository=REPO_NAME,
        body={"type": "fs", "settings": {"location": REPO_LOCATION, "compress": True}},
        request_timeout=_REQUEST_TIMEOUT_S,
    )


def voiceprint_doc_count(client: Any) -> int | None:
    """Count the speaker-embedding documents a snapshot would cover.

    Issue #658: the transcript indices are rebuildable from Postgres, the speaker ones are
    not — Postgres holds no embedding vectors, so ``speakers_v*`` is the only copy of a
    deployment's biometric data. Recording this number turns "the snapshot ran" into "the
    snapshot covered N voiceprints", so a run that quietly covered zero is visible on
    ``backup.last_result`` instead of reading as a success.

    Args:
        client: A live OpenSearch client.

    Returns:
        The document count across every concrete speaker index, or None when it could not
        be read (never 0 for an unreachable cluster — "I could not ask" and "there are
        none" must not look the same).
    """
    from app.core.embedding_models import get_speaker_index

    try:
        return int(client.count(index=f"{get_speaker_index()}*")["count"])
    except OpenSearchException as exc:  # a diagnostic; unreadable is not zero
        logger.warning("Could not count voiceprint documents: %s", exc, exc_info=True)
        return None


def _at_risk_suffix(client: Any) -> str:
    """Name the voiceprints a failed/skipped snapshot leaves with no copy anywhere."""
    count = voiceprint_doc_count(client)
    if not count:
        return ""
    return (
        f" {count} speaker-embedding document(s) are therefore NOT backed up by this run, "
        "and Postgres holds no copy of them (issue #658). Use './opentr.sh backup', which "
        "writes a portable *.voiceprints.ndjson artifact beside the dump."
    )


def _snapshot_name(ts: str | None = None) -> str:
    """Build a timestamp-stemmed snapshot name (shared stem with the pg dump)."""
    stamp = ts or datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return f"{_SNAP_PREFIX}{stamp}"


def list_snapshot_names(client: Any) -> list[str]:
    """Return our snapshot names in the repository (empty on any error)."""
    try:
        resp = client.snapshot.get(
            repository=REPO_NAME, snapshot="_all", request_timeout=_REQUEST_TIMEOUT_S
        )
    except OpenSearchException as exc:  # missing repo / unreachable → no names
        logger.warning("Could not list OpenSearch snapshots: %s", exc, exc_info=True)
        return []
    names: list[str] = []
    for snap in resp.get("snapshots", []):
        name = snap.get("snapshot", "")
        if _SNAP_RE.match(name):
            names.append(name)
    return names


def prune_snapshots(client: Any, cfg: dict[str, Any]) -> list[str]:
    """Delete GFS-excess snapshots, reusing the pg-dump retention selector.

    The selector parses the ``opentranscribe-YYYYMMDD-HHMMSS`` stem off a ``.dump``
    filename, so we map each snapshot name to ``<name>.dump`` for the selection and back
    to the bare snapshot name for the DELETE — the *same* daily/weekly/monthly policy then
    applies identically to snapshots and pg dumps. Returns deleted snapshot names.
    """
    from app.services.backup.backup_retention import select_backups_to_delete

    names = list_snapshot_names(client)
    if not names:
        return []
    # The selector keys on the .dump-suffixed filename pattern; add/strip it here.
    dump_to_name = {f"{name}.dump": name for name in names}
    selected = select_backups_to_delete(
        list(dump_to_name),
        retention_daily=int(cfg["retention_daily"]),
        retention_weekly=int(cfg["retention_weekly"]),
        retention_monthly=int(cfg["retention_monthly"]),
    )
    to_delete = [dump_to_name[d] for d in selected]
    deleted: list[str] = []
    for name in to_delete:
        try:
            client.snapshot.delete(
                repository=REPO_NAME, snapshot=name, request_timeout=_REQUEST_TIMEOUT_S
            )
            deleted.append(name)
        except (
            Exception
        ) as exc:  # boundary: per-item isolation, one bad delete must not abort the prune
            logger.warning(
                "Could not delete old OpenSearch snapshot %s: %s", name, exc, exc_info=True
            )
    return deleted


def perform_snapshot(cfg: dict[str, Any], ts: str | None = None) -> dict[str, Any]:
    """Take one OpenSearch snapshot end-to-end; return a status sub-object.

    Status values:
      - ``ok``           snapshot created (``snapshot`` name + ``pruned`` list)
      - ``skipped``      OpenSearch disabled / unreachable
      - ``unsupported``  repository can't be registered (``path.repo`` not allow-listed)
      - ``error``        snapshot create/poll failed

    NEVER raises — the caller folds this into ``last_result`` without touching pg success.
    """
    started = time.monotonic()
    client = _client()
    if client is None or not is_reachable(client):
        return {"status": "skipped", "error": "OpenSearch is disabled or unreachable"}

    try:
        ensure_repository(client)
    except OpenSearchException as exc:  # most often path.repo not allow-listed
        # "error" is rendered on GET /admin/backup and /admin/backup/status --
        # never interpolate the raw exception text, only its class name (#914).
        msg = (
            f"OpenSearch snapshot repository could not be registered "
            f"({type(exc).__name__}). Start the stack with --with-backup so the "
            "OpenSearch container gets path.repo + the snapshot bind-mount, or "
            "disable 'Include OpenSearch'."
        ) + _at_risk_suffix(client)
        logger.exception("OpenSearch snapshot repository could not be registered")
        return {"status": "unsupported", "error": msg}

    name = _snapshot_name(ts)
    # Read BEFORE the snapshot so the number describes what was in the cluster when it ran.
    voiceprints = voiceprint_doc_count(client)
    try:
        logger.info("Creating OpenSearch snapshot %s/%s", REPO_NAME, name)
        client.snapshot.create(
            repository=REPO_NAME,
            snapshot=name,
            body={"ignore_unavailable": True, "include_global_state": False},
            wait_for_completion=True,
            request_timeout=_CREATE_TIMEOUT_S,
        )
        pruned = prune_snapshots(client, cfg)
        duration = round(time.monotonic() - started, 2)
        logger.info(
            "OpenSearch snapshot complete: %s (%.2fs, pruned %d, voiceprints %s)",
            name,
            duration,
            len(pruned),
            "unknown" if voiceprints is None else voiceprints,
        )
        return {
            "status": "ok",
            "snapshot": name,
            "repository": REPO_NAME,
            "duration_s": duration,
            "pruned": pruned,
            "voiceprints": voiceprints,
        }
    except (
        Exception
    ) as exc:  # boundary: task body, failure is recorded in the result dict, never raised
        duration = round(time.monotonic() - started, 2)
        logger.exception("OpenSearch snapshot failed")
        return {
            "status": "error",
            "error": f"OpenSearch snapshot failed ({type(exc).__name__})" + _at_risk_suffix(client),
            "duration_s": duration,
        }


def snapshot_status() -> dict[str, Any]:
    """Reachability + most-recent-snapshot summary for the admin status endpoint.

    Cheap + graceful: reports whether OpenSearch is reachable, whether our repository is
    registered, and the newest snapshot name (if any). Never raises.
    """
    client = _client()
    reachable = is_reachable(client)
    result: dict[str, Any] = {
        "reachable": reachable,
        "repository_registered": False,
        "last_snapshot": None,
    }
    if not reachable or client is None:
        return result
    try:
        repos = client.snapshot.get_repository(repository=REPO_NAME)
        result["repository_registered"] = bool(repos and REPO_NAME in repos)
    except NotFoundError:  # not registered yet
        result["repository_registered"] = False
    except OpenSearchException:
        # A timeout, a security-plugin refusal or a 5xx after a successful ping: report the
        # repository as not registered rather than failing the whole status panel.
        logger.warning("Could not read the OpenSearch snapshot repository", exc_info=True)
        result["repository_registered"] = False
    names = sorted(list_snapshot_names(client), reverse=True)
    if names:
        result["last_snapshot"] = names[0]
    return result
