# backend/app/schemas — Pydantic v2 wire contract

## Purpose

Request/response shaping and validation only; logic lives in `app/services`. This is where the
hybrid-ID rule and the "thin frontend" contract are enforced.

## Key files

- `base.py`: `UUIDBaseSchema` sets `from_attributes=True` **plus** a `@model_validator(mode="before")`
  that strips the internal integer `id` and rewrites the `user` / `media_file` / `speaker` / `profile` /
  `shared_by_user` relations into `*_id` **UUIDs**. Inherit it for anything validated from an ORM row.
- `media.py`: MediaFile/MediaFileDetail, Comment, Task, Analytics, subtitle validation. Domain schemas
  it embeds live beside it: `speaker.py` (`split_attribute_confidence`), `transcript.py`, `tag.py`,
  `collection.py` (imported by `media.py`, never the reverse), `processing_request.py`
  (`validate_whisper_model` gates on `VALID_LOCAL_WHISPER_MODELS`).
- `media_source.py`: `_validated_hostname` is an **SSRF gate**, not a format check: the value becomes
  an allowed host fetched server-side by `services/media_sources/protected_media_plugins/mediacms.py`.
  It delegates to `app/utils/url_validation.is_safe_url` (resolves the name, rejects on address
  class). **Never reintroduce a local host-safety check here**; `url_validation` is the one
  implementation (the old regex accepted `169.254.169.254`, `127.0.0.1`, `0.0.0.0`; audit A1).
- `auth_config.py`, `auth_config_validation.py`: the auth write contract (below).
- `__init__.py`: a **partial, drifting** re-export; many modules are absent. Import from the
  submodule. `UserSchema` / `GroupSchema` are aliases that exist only here.

## Rules

- Naming is **not uniform**. Core domain files use `XBase`/`XCreate`/`XUpdate`/**`X`** (the bare name
  *is* the response schema; there is no `MediaFileResponse`). Newer files use `XResponse`; settings
  modules `X`/`XUpdate`/`XSystemDefaults`; `search.py` suffixes `...Schema`. Match the file you're in.
  `*Update` fields are all-Optional (exceptions: `sharing.py`, `group.py`).
- No aliases, with one reason-given exception: `transcript_export_v2.py` aliases `schema_id` to the
  wire name `schema` (the published export document). Elsewhere wire names equal Python names.
- Enums are local, not shared; a value set a service also dispatches on (`LLMProvider`) lives once in
  `core/enums` and both sides import it. Defaults for DB-backed settings come from `core/constants/`.
- **Fat backend, thin frontend.** Computed display values (`formatted_duration`, `display_status`,
  `resolved_speaker_name`, `speaker_label` always raw `SPEAKER_01`, ...) are produced by
  `services/files/formatting_service.py` (`format_media_file()`, `format_transcript_segment()`).
  **A new computed display value belongs there, never in the SPA.** `error_reason` is the wire field
  (#843); never expose `media_file.error_category` (the retry-policy column). `Task.status_display`
  is the inverted name vs `MediaFile.display_status`.
- Frontend TS types are hand-written mirrors (no codegen): `frontend/src/lib/types/*.ts` and
  `frontend/src/lib/api/*.ts`; `TranscriptSegment` has competing TS copies
  (`frontend/src/stores/transcript/transcriptStore.ts`).

## `auth_config.py` is the write contract, not documentation

The per-category models at the bottom are the **allow-list, type contract and bounds** that
`PUT /admin/auth-config/{category}` validates against, the source of
`services/auth/auth_config_keys.CONFIG_CATEGORIES`, and of the coded default a malformed stored value
falls back to.

- `_CategoryConfig` sets `extra="forbid"`: a typo'd key (`oidc_verify_audiance`) is a 400, not a row
  stored forever and read by nothing.
- **Every field must have a default** (the write path validates partial payloads).
- **No config key may appear in two categories** (`auth_config.config_key` is globally UNIQUE; a
  key claimed by two tabs vanishes from the other tab's GET). Pinned by
  `tests/unit/auth/test_auth_config_validation.py`.
- `CROSS_FIELD_KEYS` + `_check_cross_field_rules` (`auth_config_validation.py`) reject individually
  valid but jointly incoherent combinations (`allow_registration` while `local_enabled` is off;
  `pki_verify_revocation` with no `pki_ca_cert_path`). The caller merges the payload over the current
  effective values first. **A cross-field rule mirroring a startup validator
  (`core/auth_settings_checks.py:validate_pki_settings`, `.env` only) needs a copy here**: the two
  config sources are validated by different code.
- `CATEGORY_SCHEMAS` iteration order is the admin UI's tab order; add a category in one place.
- `AuthConfigResponse.is_set` reports a sensitive key; `config_value` is always `None`. **Do not
  reintroduce a `***REDACTED***` placeholder** (the next save encrypted it over the real secret).
- `group_mapping.py` and `invitation.py` enforce their invariants at the wire edge too (each layer is
  reachable without the others): `grants_role` is regex-capped at `user|admin`, and a mapping must
  grant a group, a role, or both.

## Traps

- **The hybrid-ID rule is broken only where an integer is deliberate**: `Task.id` is a string Celery
  id, `TranscriptSegmentUpdate.id` is request-only, a chat citation `id` is per message. Do not copy
  an integer `id` into a new response; `admin.py`'s `QuarantinedFile` uses `owner_uuid` /
  `organization_uuid` (#576).
- **Dead schemas get deleted, including second-order orphans (#567).** A response schema no endpoint
  puts behind a `response_model` and no sibling nests is dead. `scripts/guards/check_vulture.py` flags
  an unused class; re-run until it reports nothing. A frontend type of the same name is a mirror, not a
  consumer; a re-export in `__init__.py` is not a consumer either.
- **There is exactly one tag shape (#326).** `tag.py:Tag` (`uuid`/`name`/`source`) serves `/api/tags`,
  `POST /api/tags`, the file-tag POST **and** `MediaFileDetail.tags`; never reintroduce a name-only
  projection (`source` is the AI-vs-manual signal; names are unique only per tenant). `MediaFile` (the
  list schema) has no `tags` field; adding one costs a per-row query. The OpenSearch index is a
  separate contract (names as a `keyword` array).
- **`speaker.attribute_confidence` is a mixed JSONB bag (#1026)**: numbers (`gender`) plus
  `metadata_hints`, `alignment`, `alignment_hint`. The schema serves only the numeric scores and the
  rest via `split_attribute_confidence` (also used by the speaker LIST dict). Typing it as
  `dict[str, float]` 500'd file detail for every file with a hint. A new key written into that column
  needs a line in the split.
- **`ConnectionTestResponse` is defined twice** (`llm_settings.py`, `watch_source.py`); `__init__.py`
  exports only the LLM one, so a package-level import silently yields the wrong shape.
- `sharing.py` `Share.shared_by` is typed `UserBrief` but `UUIDBaseSchema` maps `shared_by` to a bare
  UUID: safe only because `Share` is built from explicit kwargs, never `model_validate(row)`.
- ORM config is written three ways (`ConfigDict`, raw dict, v1 `class Config:`); all work.
