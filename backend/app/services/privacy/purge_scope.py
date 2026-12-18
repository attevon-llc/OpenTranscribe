"""The vocabulary of a privacy purge: its targets, reasons, scope and per-store outcome (#1280).

A leaf: it imports nothing of the purge at import time, so every purge module
(:mod:`app.services.privacy.purge`, ``purge_voiceprints``, ``purge_residual``,
``purge_profile_scope``, ``purge_file_guard``, ``purge_pending``, ``purge_report``) can import
it at the top. ``PurgeScope``'s own imports of ``purge_profile_scope``, ``purge_file_guard`` and
the models stay inside its methods: they run at call time. The scopes and what a purge deletes
are described in :mod:`app.services.privacy.purge`.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from typing import Any
from typing import Literal

from sqlalchemy import false
from sqlalchemy import or_
from sqlalchemy import select

from app.services.privacy.measure import GroupedCounts
from app.services.privacy.measure import Residual

VOICEPRINTS = "voiceprints"
INFERRED_GENDER = "inferred_gender"
PURGE_TARGETS = (VOICEPRINTS, INFERRED_GENDER)

ScopeKind = Literal["organization", "user", "instance_personal", "instance_all", "files", "profile"]
_SCOPE_KINDS = ("organization", "user", "instance_personal", "instance_all", "files", "profile")

#: ``purge_reason`` of a destruction a retention schedule decided: it runs whether or not the
#: privacy switch is on (see :func:`targets_still_enabled`).
RETENTION = "retention"
#: ``purge_reason`` of an owner's per-file opt-out (issue #1356): the file's consent column, set
#: before the purge is queued, is what stops new voiceprints, so no switch needs to be off.
OPT_OUT = "opt_out"
#: ``purge_reason`` of a profile's consent withdrawal and of a profile delete (issue #1132): the
#: person's own explicit act, exempt from the "switch must be off" check like ``OPT_OUT``.
WITHDRAWAL = "withdrawal"
PROFILE_DELETE = "profile_delete"
PURGE_REASONS = (RETENTION, OPT_OUT, WITHDRAWAL, PROFILE_DELETE)

#: The second pass runs this long after the first. It must exceed the write backstop's cache TTL
#: (``constants.PRIVACY_WRITE_BACKSTOP_TTL_SECONDS``, 10 s) plus an in-flight write, so a write
#: that raced the switch-off is caught.
SECOND_PASS_DELAY_SECONDS = 60


@dataclass(frozen=True)
class PurgeScope:
    """Whose data a purge deletes. Built by the route from the request context, never the body."""

    kind: ScopeKind
    organization_id: int | None = None
    user_id: int | None = None
    #: The files of a ``files`` scope (and only of one).
    file_ids: tuple[int, ...] = ()
    #: A ``profile`` scope's subject: the profile (row ids still present, uuids for the
    #: documents) and the speakers linked to it when the purge was requested. For that scope
    #: ``organization_id`` / ``user_id`` only stamp the audit event; they select nothing.
    profile_ids: tuple[int, ...] = ()
    profile_uuids: tuple[str, ...] = ()
    speaker_ids: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        """Refuse a scope whose kind and ids do not fit together; normalise the id tuples."""
        if self.kind not in _SCOPE_KINDS:
            raise ValueError(f"unknown purge scope {self.kind!r}")
        if self.kind != "profile" and (self.profile_ids or self.profile_uuids or self.speaker_ids):
            raise ValueError("only a profile scope names profiles or speakers")
        if self.kind == "profile":
            if not (self.profile_ids or self.profile_uuids):
                raise ValueError("a profile scope needs at least one profile")
            if self.file_ids:
                raise ValueError("only a files scope names file ids")
            object.__setattr__(
                self, "profile_ids", tuple(sorted({int(i) for i in self.profile_ids}))
            )
            object.__setattr__(
                self, "profile_uuids", tuple(sorted({str(u) for u in self.profile_uuids}))
            )
            object.__setattr__(
                self, "speaker_ids", tuple(sorted({int(i) for i in self.speaker_ids}))
            )
        elif self.kind == "files":
            if not self.file_ids:
                raise ValueError("a files scope needs at least one file id")
            if self.organization_id is not None or self.user_id is not None:
                raise ValueError("a files scope names no organization or user")
            object.__setattr__(self, "file_ids", tuple(sorted({int(i) for i in self.file_ids})))
        elif self.file_ids:
            raise ValueError("only a files scope names file ids")
        if self.kind == "organization" and self.organization_id is None:
            raise ValueError("an organization scope needs an organization id")
        if self.kind == "user" and self.user_id is None:
            raise ValueError("a user scope needs a user id")
        if self.kind in ("instance_personal", "instance_all") and (
            self.organization_id is not None or self.user_id is not None
        ):
            raise ValueError("an instance scope names no organization or user")

    def to_payload(self) -> dict[str, Any]:
        """JSON-safe form for a Celery argument."""
        payload: dict[str, Any] = {
            "kind": self.kind,
            "organization_id": self.organization_id,
            "user_id": self.user_id,
        }
        if self.kind == "files":
            payload["file_ids"] = list(self.file_ids)
        if self.kind == "profile":
            payload["profile_ids"] = list(self.profile_ids)
            payload["profile_uuids"] = list(self.profile_uuids)
            payload["speaker_ids"] = list(self.speaker_ids)
        return payload

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> PurgeScope:
        """The scope :meth:`to_payload` wrote."""
        return cls(
            kind=payload["kind"],
            organization_id=payload.get("organization_id"),
            user_id=payload.get("user_id"),
            file_ids=tuple(payload.get("file_ids") or ()),
            profile_ids=tuple(payload.get("profile_ids") or ()),
            profile_uuids=tuple(payload.get("profile_uuids") or ()),
            speaker_ids=tuple(payload.get("speaker_ids") or ()),
        )

    def audit_details(self) -> dict[str, Any]:
        """The ``purge_scope`` object of an audit event: kind and ids, a file COUNT, no names."""
        details: dict[str, Any] = {
            "kind": self.kind,
            "organization_id": self.organization_id,
            "user_id": self.user_id,
        }
        if self.kind == "files":
            details["file_count"] = len(self.file_ids)
        if self.kind == "profile":
            details["profile_uuids"] = list(self.profile_uuids)
            details["speaker_count"] = len(self.speaker_ids)
        return details

    def tenant_filters(self, model: Any) -> list[Any]:
        """The scope's rows of a table with ``user_id`` / ``organization_id``, protection ignored.

        What :meth:`sql_filters` would select if no file were held or quarantined. Used to count
        and name what a purge LEAVES; everything that deletes goes through :meth:`sql_filters`.
        """
        if self.kind == "profile":
            from app.services.privacy import purge_profile_scope

            return purge_profile_scope.tenant_filters(self, model)
        if self.kind == "files":
            from app.models.media import MediaFile

            if model is MediaFile:
                return [or_(*(MediaFile.id.in_(c) for c in _id_chunks(self.file_ids)))]
            return [false()]
        if self.kind == "instance_all":
            return []
        if self.kind == "instance_personal":
            return [model.organization_id.is_(None)]
        if self.kind == "organization":
            return [model.organization_id == self.organization_id]
        org = (
            model.organization_id.is_(None)
            if self.organization_id is None
            else model.organization_id == self.organization_id
        )
        return [model.user_id == self.user_id, org]

    def sql_filters(self, model: Any) -> list[Any]:
        """Conditions selecting this scope's rows of a table with ``user_id`` / ``organization_id``.

        Not for ``Speaker``: production never stamps ``speaker.organization_id`` (the diarization
        helper creates the row without it), so a speaker's tenant is its FILE's. Use
        :meth:`speaker_filters`.

        A ``files`` scope selects its own ``MediaFile`` rows and NOTHING of any other table: a
        file purge never deletes or resets a profile (or a stamped cluster) directly.

        Every scope is protection-aware, in this one place (issue: scope purges ignored holds):
        a ``MediaFile`` under a legal hold (platform or organization) or in quarantine is NOT in
        scope, which removes its speakers from :meth:`speaker_filters` and so from every count,
        deletion and residual measure. For a ``files`` scope too: ``guard_files_scope`` answers
        the requester early, but only at task start, and ``run_purge_pass`` is also called
        directly; carrying the predicate in every statement means a hold placed after that read,
        or a caller that never asked, still cannot have its file's voiceprints deleted. A
        ``SpeakerProfile`` that still has a protected file's speaker linked to it is not in a
        tenant scope either: it keeps that voiceprint, so it is neither reset nor reported as
        purged (its embedding is recomputed from what it has left).
        """
        if self.kind == "profile":
            from app.services.privacy import purge_profile_scope

            return purge_profile_scope.sql_filters(self, model)
        filters = self.tenant_filters(model)
        from app.models.media import MediaFile
        from app.services.privacy.purge_file_guard import unprotected_file_pred

        if model is MediaFile:
            return [*filters, unprotected_file_pred()]
        if self.kind == "files":
            return filters
        from app.models.speaker import SpeakerProfile
        from app.services.privacy.purge_file_guard import profile_keeps_protected_voice

        if model is SpeakerProfile:
            return [*filters, ~profile_keeps_protected_voice()]
        return filters

    def speaker_filters(self) -> list[Any]:
        """Conditions selecting this scope's speakers, by the tenant of the speaker's FILE.

        ``PrivacyView`` and every other reader take a speaker's tenant from
        ``media_file.organization_id``; ``speaker.organization_id`` is NULL for every speaker the
        pipeline created, so filtering on it matched nothing for an organization and everything
        in the personal workspace.
        """
        from app.models.media import MediaFile
        from app.models.speaker import Speaker

        if self.kind == "profile":
            from app.services.privacy import purge_profile_scope

            return purge_profile_scope.speaker_clauses(self, Speaker)
        file_ids = select(MediaFile.id).where(*self.sql_filters(MediaFile))
        return [Speaker.media_file_id.in_(file_ids)]


def _id_chunks(ids: tuple[int, ...]) -> list[list[int]]:
    from app.services.privacy.purge_voiceprints import _CHUNK

    return [list(ids[i : i + _CHUNK]) for i in range(0, len(ids), _CHUNK)]


POSTGRES = "postgres"
OPENSEARCH = "opensearch"


@dataclass
class TargetOutcome:
    """What one target's pass removed (counts per store) and what it measured afterwards."""

    counts: GroupedCounts = field(default_factory=lambda: {POSTGRES: {}, OPENSEARCH: {}})
    residual: Residual = field(default_factory=Residual)
