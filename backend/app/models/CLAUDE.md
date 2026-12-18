# backend/app/models — SQLAlchemy 2.0 ORM models

## Purpose

Table/relationship definitions only. Queries live in the repository layer (`services/<domain>/*_queries.py`,
`app/utils/db_helpers.py`); Alembic (`backend/alembic/versions/`), not these files, is the schema
authority. See `backend/app/db/CLAUDE.md`.

## Key files

- `media.py`: `MediaFile` (and `exclude_open_live_files`); child tables have their own modules
  (`transcript_segment.py`, `comment.py`, `task.py`, `analytics.py`). `FileStatus` is imported from
  `app.core.enums`, never from a model module.
- `speaker.py`, `tag.py`, `collection.py`, `group.py`, `sharing.py`, `chat.py`, `prompt.py`,
  `refresh_token.py`, `invitation.py`, `scim_token.py`, `file_facts.py`, `erasure.py`, `live_session.py`,
  `voiceprint_upgrade.py`, `llm_task_assignment.py`, `pipeline_*`: per-table facts in
  `backend/app/models/notes/table-details.md`.
- `user.py`: `role ∈ {user, admin, super_admin}` is the **sole authorization truth**; `is_superuser` is
  a derived mirror enforced by a DB CHECK (`v369`). Never set it independently of `role`. `auth_type`
  is CHECK-constrained too (`v377`, value set swapped by `v380`).
- `refresh_token.py`: **a row here IS a session**; there is no second session store.
- `system_settings.py`: the key/value table behind admin-tunable config. Coded defaults live in
  `core/constants/` (`DEFAULT_*`), **not** in `.env`.
- `content_hold.py`, `takedown.py`, `task.py`, tenant-owned `Tag` and `Collection`:
  `backend/app/models/notes/tenant-and-hold-tables.md`.
- `organization.py`, `usage_event.py`: cloud-edition seam tables, empty in self-host. Authorization
  reads `OrganizationMembership`, never the token's org claim alone.
- `__init__.py`: the canonical import surface; **a new model must be added here** (relationship
  strings resolve through the mapper registry, so it must import every model module).

## Rules

- SQLAlchemy 2.0 typed declarative: `Mapped[...]` + `mapped_column(...)`. `Base` (`app/db/base.py`)
  intentionally has **no `naming_convention`**: adding one would rename every existing constraint.
- **Hybrid ID system**: integer `id` for PKs/FKs/joins; an indexed UUIDv7 `uuid` (`app/utils/uuid7.py`)
  is the *only* identifier exposed through the API.
- Enums come from `app/core/enums.py`; no model module re-exports one.
- Cross-module model imports go under `if TYPE_CHECKING:` with string relationship targets.
- Tenancy: nullable `organization_id` FK (NULL = personal) on user-owned tables. Filter through
  `services/access/tenant_scope.py:context_scope_criterion`, never by hand.
- Secrets live in `encrypted_*` columns via `app/utils/encryption.py` (AES-256-GCM).
- Hashes, not tokens: invitation, email-verification and SCIM tokens store a SHA-256 digest only.

## Traps

- **Two FKs to the same table need an explicit `foreign_keys=` on BOTH sides**, or mapper
  configuration crashes at import and the app fails to start. Current cases: `MediaFile.user_id` +
  `quarantined_by`, `SummaryPrompt.user_id` + `shared_by`, `CollectionShare.shared_by_id` +
  `target_user_id`, `WatchSource.user_id` + `created_by`, `AuthConfig.created_by` + `updated_by`,
  `SpeakerMatch.speaker1_id` + `speaker2_id`.
- **`Tag.name` is NOT unique and tags/collections belong to a tenant**: never look a tag up by name
  alone, never scope "the caller's collections" by `user_id` alone.
- **`Task`: one ACTIVE row per `(media_file_id, task_type)`** (partial unique index); never catch the
  conflict with a bare `except IntegrityError`.
- `user.oidc_subject` is an OIDC `sub`, unique only per ISSUER (`v380` renamed it for that reason).
- Nullable-and-un-backfilled auth columns (`last_activity_at`, `absolute_expires_at`,
  `password_changed_at`) mean "not recorded", never "expired".
- `media_file.processing_provenance` is `deferred=True` and written only by
  `services/files/file_provenance.py:record_stage`; never assign it through the ORM.
- `prompt_text` of a `SummaryPrompt` is never bulk-updated (the hash validator is bypassed).
- `ErasureLedgerEntry` has no free-text column by design; its subject keys are deliberately not FKs.
- `TranscriptSegment.text` always holds the **original** text; redaction is a read-time transform.
- Holds and quarantine: "is this file held" is `services/holds/hold_guard.py` alone; a takedown never
  deletes rows and a release wipes the live columns (history is `takedown.py`).
