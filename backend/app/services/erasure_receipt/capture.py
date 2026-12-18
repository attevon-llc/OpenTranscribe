"""Name what an erasure is about to destroy, before it is gone.

After the destroy Postgres can no longer say which files, speakers or objects the subject had, so
the post-check has nothing to look for. This reads them first, as plain data, in the caller's
short session (issue #440: no session across the storage and OpenSearch calls). The statements
are ``capture_queries``'; this module turns their rows into the ``Captured`` record.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from app.core.privacy_defaults import PRIVACY_EXPORT_OBJECT_PREFIX
from app.services.erasure_receipt.capture_queries import avatar_paths
from app.services.erasure_receipt.capture_queries import avatars_under_prefix
from app.services.erasure_receipt.capture_queries import cluster_uuids
from app.services.erasure_receipt.capture_queries import files_under_prefix
from app.services.erasure_receipt.capture_queries import held_voices
from app.services.erasure_receipt.capture_queries import member_export_keys
from app.services.erasure_receipt.capture_queries import org_hold_active
from app.services.erasure_receipt.capture_queries import profile_uuids
from app.services.erasure_receipt.capture_queries import scope_files
from app.services.erasure_receipt.capture_queries import speakers_of_files
from app.services.erasure_receipt.capture_queries import user_email
from app.services.erasure_receipt.capture_queries import user_uuid
from app.services.erasure_receipt.types import Captured
from app.services.erasure_receipt.types import ErasureScope

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def file_dirs_of(file_id: int, paths: tuple[str | None, ...]) -> list[str]:
    """The ``user_<uploader>/file_<file_id>/`` directories this file's object keys sit in.

    Read from the keys themselves (``utils/filename.get_safe_storage_filename``), because the
    uploader in a key is not the file's current owner after a transfer. A key of any other shape
    names no directory: its object is removed by name by the canonical per-file destroy, and a
    prefix guessed from it could reach another file's objects.
    """
    pattern = re.compile(rf"user_\d+/file_{int(file_id)}/")
    dirs = []
    for path in paths:
        match = pattern.match(path or "")
        if match:
            dirs.append(match.group(0))
    return list(dict.fromkeys(dirs))


def _surviving_file_keys(db: Session, prefix: str, erased_file_ids: list[int]) -> list[str]:
    """What files the erasure does NOT destroy (held, or another account's) keep under ``prefix``.

    Each such file's own ``user_<uid>/file_<fid>/`` directory, and any of its keys of another shape
    by name (a prefix guessed from one could reach other objects). Empty when nothing survives.
    """
    keep: list[str] = []
    for row in files_under_prefix(db, prefix, erased_file_ids):
        paths = (row.storage_path, row.thumbnail_path, row.playback_path)
        dirs = [d for d in file_dirs_of(int(row.id), paths) if d.startswith(prefix)]
        keep.extend(dirs)
        keep.extend(
            p for p in paths if p and p.startswith(prefix) and not p.startswith(tuple(dirs))
        )
    return sorted(set(keep))


def _surviving_avatar_keys(db: Session, prefix: str, erased_profile_uuids: list[str]) -> list[str]:
    """What profiles the erasure does NOT delete keep under ``prefix``.

    A profile's ``avatars/<uid>/<profile uuid>/`` directory when its avatar sits in it
    (``speaker_avatar_service``), otherwise the avatar key itself.
    """
    keep: set[str] = set()
    for row in avatars_under_prefix(db, prefix, erased_profile_uuids):
        own_dir = f"{prefix}{row.uuid}/"
        keep.add(own_dir if str(row.avatar_path).startswith(own_dir) else str(row.avatar_path))
    return sorted(keep)


def export_targets(db: Session, scope: ErasureScope) -> list[str]:
    """The subject's export archives (issue #1132): the account's whole prefix, or a member's keys.

    An account erasure takes every archive of the user (``ix_privacy_export_user_id`` backs the
    row read of the member case; the account case is one primary-key lookup). An
    organization-member erasure takes the archives stamped with that organization only: the
    person's account, and what they exported of their own, stays.
    """
    if scope.user_id is None:
        return []
    if scope.kind == "user":
        subject_uuid = user_uuid(db, scope.user_id)
        return [f"{PRIVACY_EXPORT_OBJECT_PREFIX}{subject_uuid}/"] if subject_uuid else []
    if scope.kind == "org_member":
        return sorted(set(member_export_keys(db, scope.user_id, scope.organization_id)))
    return []


def capture(db: Session, scope: ErasureScope) -> Captured:
    """Read the subject's identifiers. Opens no transaction of its own and writes nothing."""
    from app.services.holds.hold_guard import hold_states

    captured = Captured()
    rows = scope_files(db, scope)
    all_ids = [int(r.id) for r in rows]
    if all_ids:
        captured.held_file_ids = sorted(int(i) for i in hold_states(db, all_ids))
    # A file a legal hold keeps is retained (Art. 17(3)(e)), so nothing about it is expected to
    # be gone: it is named in ``held_file_ids`` only, and every per-file selector below excludes it.
    held = set(captured.held_file_ids)
    kept = [r for r in rows if int(r.id) not in held]
    captured.file_ids = [int(r.id) for r in kept]
    captured.file_uuids = [str(r.uuid) for r in kept]
    captured.file_dirs = [
        d
        for r in kept
        for d in file_dirs_of(int(r.id), (r.storage_path, r.thumbnail_path, r.playback_path))
    ]

    if captured.file_ids:
        speakers = speakers_of_files(db, captured.file_ids)
        captured.speaker_ids = [int(r.id) for r in speakers]
        captured.speaker_uuids = [str(r.uuid) for r in speakers]

    held_voice = held_voices(db, scope)
    captured.kept_voiceprint_ids = held_voice.doc_ids()
    kept_profiles = set(held_voice.profile_uuids)
    kept_clusters = set(held_voice.cluster_uuids)
    captured.profile_uuids = [u for u in profile_uuids(db, scope) if u not in kept_profiles]
    captured.cluster_uuids = [u for u in cluster_uuids(db, scope) if u not in kept_clusters]
    captured.avatar_paths = avatar_paths(db, scope)

    if scope.kind == "organization":
        captured.org_hold_active = org_hold_active(db, scope.organization_id)

    if scope.kind == "user" and scope.user_id is not None:
        # The whole prefix only when nothing under it outlives the erasure: a held file's objects
        # are retained, and a file the subject uploaded and an organization transfer handed to
        # someone else is that owner's, with its objects still under the subject's prefix.
        # When it is not taken whole, everything else under it still goes (``types.user_residue``).
        captured.user_prefix_keep = _surviving_file_keys(
            db, f"user_{scope.user_id}/", captured.file_ids
        )
        captured.whole_user_prefix = not captured.user_prefix_keep
        captured.avatar_prefix_keep = _surviving_avatar_keys(
            db, f"avatars/{scope.user_id}/", captured.profile_uuids
        )
        captured.whole_avatar_prefix = not captured.avatar_prefix_keep
        email = user_email(db, scope.user_id)
        captured.email = str(email) if email else None
    captured.export_targets = export_targets(db, scope)
    return captured
