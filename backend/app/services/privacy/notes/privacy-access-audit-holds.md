# Privacy policy, collection visibility, audit, holds, availability, takedown

Moved from `services/CLAUDE.md`; every rule still applies.

- **Privacy policy** — `privacy/` (#1280) is the ONE answer to "may voiceprints exist / may gender be inferred" for a
  (user, organization): `services/privacy/policy.py` ANDs platform (`set_privacy_ceiling_resolver`), instance (`SystemSettings` `privacy.*`),
  organization (`organization_policy` row; none = inherit) and user (`UserSetting`), and every error path DENIES. Call
  `voiceprint_decision` / `gender_decision` (or the `*_for_file` forms, fresh read) in a producer or consumer, `services/privacy/gates.py` in a
  Celery stage (`voiceprints_allowed(file_id)`, `gender_allowed`, `job_privacy_overrides`), `services/privacy/redact_view.py` when SHAPING a
  response, and `assert_voiceprint_write_allowed` only inside OpenSearch speaker writes (10 s cache). `services/privacy/consent.py` is the seam a
  consent implementation registers a hook on (all hooks must return `True`; a raise denies). Switching a layer off HIDES, only
  `purge.py` deletes, and only once the switch is off. A purge is MEASURED: `services/privacy/purge_voiceprints.py` (relational half + OpenSearch
  documents by the Postgres ids of the scope; an ORGANIZATION purge also deletes and measures the documents stamped with its
  `organization_id` (`purge_voiceprints.org_stamp_clause`: orphans and integer-keyed legacy documents have no row), a personal or
  user purge never deletes by stamp; centroid ids live in `privacy_purge_pending` (v461, `services/privacy/purge_pending.py`), written in the
  commit that deletes the cluster rows, never in a Celery message (#1334: `privacy.purge_reverify` finishes what a dead worker
  left and fails that purge `interrupted`); "outside the scope" is `not_in_scope`, a NOT EXISTS anti-join,
  never `NOT IN (SELECT ...)`), `services/privacy/purge_residual.py` (a fresh-session,
  post-refresh check whose values must all be 0; unmeasurable = unverified, never clean), `purge.run_purge_pass` returns a
  `PassResult` with exact counts per store, and the task fails the purge on a final residual. It also reverts what a voiceprint
  named (`speaker.identity_source`, below) and never touches `human`/NULL identities or another tenant's rows.
  `services/privacy/policy_admin.py` is the write side the routes share. Never re-read `speaker_attribute.*` or a user toggle to decide gender:
  `speaker_attribute_settings.resolve_speaker_attribute_flags(..., organization_id=)` already ANDs the policy ceiling; pass the
  FILE's organization from its row. `SpeakerMatchingService` does that itself for a call that names a speaker
  (`find_and_store_speaker_matches`: the organization argument is only a hint that can narrow, never widen), and refuses
  an embedding-only call (`match_speaker_to_*`) that states no `organization_id`, because omitted never means personal.
  The speaker-ID LLM never gets the gender cross-reference from a non-local provider
  (`speaker_identification_task._with_gender_context`). A speaker's tenant is its FILE's (`media_file.organization_id`):
  `speaker.organization_id` is never stamped by the pipeline, so purge and every reader join through the file
  (`PurgeScope.speaker_filters`, the profile rename, `require_speaker_access`, the segment speaker assignment; `tests/unit/tooling/test_speaker_tenant_discipline.py` fails on any new read of the speaker row's own column), and every writer that rebuilds a speaker document passes the file's organization
  (`PreparedFile.organization_id`, the merge plan's `organization_id`) or the voiceprint reads as personal. A removal
  or erasure is never gated by the switch (`speaker_cleanup.profile_move_impact` drops only the aggregate a voice
  would JOIN while off). **Per-file layer (#1356):** `media_file.voiceprint_consent` (`unspecified|granted|declined`, v454) is a restrict-only layer checked by `policy._file_consent_allows` AFTER the stored layers and BEFORE the consent hooks (`locked_by="file"`); `assert_voiceprint_write_allowed(..., media_file_id=)` re-reads it uncached on every write and hands the hooks the file id; `policy.declined_file_ids(db, ids)` is the ONE exclusion rule every cross-file AVERAGE applies (profile embedding, cluster centroid, recluster, merge, v4 profile backfill), policed by `tests/unit/tooling/test_voiceprint_average_sites_honour_file_consent.py` (derives the averaging modules from the code). The write side is `privacy/file_consent.py`: prepare sets, complete only restricts, the owner's `PATCH /files/{uuid}/voiceprint-consent` commits `declined` and then queues `purge_reason="opt_out"` through `policy_admin.start_purge`. `granted` is the uploader's recorded claim, never verified. User docs: `docs-site/docs/features/privacy-controls.md`. **Privacy rights (#1132):** the settings registry, presets, bounds seam and the consent/request/export repositories: `privacy/CLAUDE.md`.

- **Collection visibility** — `services/media_collections/collection_visibility.py` is the one place that answers "which
  collections may this caller see, and which files does that make readable" (#1051, #1275).
  `collection_permission_ranks` / `collection_permission` are the ONE statement behind
  `PermissionService.get_collection_permission` and `get_accessible_collection_ids` (an org
  collection by membership, a personal one by ownership, either by a share). On top of it:
  `visible_collection_ids` / `visible_collections_by_uuid` (what a surface may name),
  `usable_collections` (what a file may be put into: editor on a collection of the tenant, one
  statement, used by uploads, URL/YouTube/watch imports and auto-label), `collections_on_files`
  (batched, constant queries per page; the file page and the search card), `resolve_collection_filter`
  (a hidden collection filters to nothing, never 403/404), and `permission_queries.org_collection_file_ids_stmt` (every statement of the rule lives in `services/access/permission_queries.py`):
  **membership of an organization collection you may see is a file-READ route** (decision D-3), which
  `get_file_permission` (answers `viewer`) and `get_accessible_file_ids_subquery` (gallery, tags,
  chat scope) both include. The index side of the same route is
  `search/access_filter.access_filter_clause` (see `search/CLAUDE.md`). Don't add a raw
  `Collection` join beside any of this: `tests/unit/models/test_collection_visibility_discipline.py`
  fails on one that has no written reason. Never answer a hidden collection with a different
  status than a missing one (404, or an empty page).

- **Content audit** — `services/audit/content_audit.py` is the ONE write path for content-access and governance
  audit events (#1277): `record_content_event(db, request, event=, actor=, resource=AuditedResource.file(row),
  details=, dedup=)`. It stamps `organization_id`/`tenant_scope` from the RESOURCE (never the actor's role), sets
  `target_user_id` to the owner when that is not the actor, drops the three opt-in events
  (`content.file.view`, `content.media.access`, `content.export`) unless the `audit.content_access`
  capability AND the super_admin setting `audit.content_access.enabled` are both on, collapses a repeat
  view / stream URL per `(event, actor, resource, surface)` for 900 s with Redis `SET NX EX` (Redis down
  writes the event), never collapses downloads or exports, never raises, and never carries a name, title,
  text or reason in `details`. Don't call `audit_logger.log` directly for a content event.
  Routes call `record_file_event` (a row or a uuid; the uuid is resolved only after the opt-in gate, so
  the file page pays no query when auditing is off) after the read or the content exists, never before a
  refusal. `AuditedResource.conversation` covers chat exports. **Governance events** (membership,
  visibility, hold place/release, a comment on a held file) go through
  `stage_content_event` instead, BEFORE the commit (every OTHER event reaches the outbox through `audit_spool.spool_event`, one INSERT on the spool's own small pool, then `Drainer.wake()`; see `docs/design/audit_indexing_outbox_plan.md`): it stages the event as an `audit_outbox` row in
  the change's own transaction (`audit_outbox.py`, v459, issue #1329) and RAISES on failure, so the
  change and its record commit or roll back together. After the commit, call
  `audit_outbox.deliver_staged(db)` (never raises; a sink outage leaves the row pending for the
  `audit.outbox_relay` beat task, which retries with backoff; the sink id is the event uuid and the
  write is create-only, so a resend never duplicates). `content.hold.refused` and the opt-in events
  stay best-effort through `record_content_event`.
  `tests/api/test_content_audit_events.py` pins one event per emit site; `tests/unit/audit/test_audit_outbox.py`
  pins commit/rollback, retry and exactly-once delivery.

- **Holds** — `services/holds/hold_guard.py` is the ONE answer to "is this file held by anyone" (takedown
  flag `media_file.legal_hold` OR an active `content_hold`, authority `organization` or `platform`,
  v467): `hold_state(s)` per file, `held_pred` / `not_held_pred` in a query, `is_held(file)`,
  `refusal_detail` for the 409 (everyone learns `held_by`; org admins get their org's hold uuids,
  instance admins the platform's via `reveal_platform_uuids`; the reason never appears). Never read `MediaFile.legal_hold` to decide whether to destroy
  or restart a clock (`test_hold_guard_single_source.py` fails on it). `services/holds/content_hold_service.py`
  places and releases holds (`place_file_hold`, `place_collection_hold`, `release_hold`);
  it never commits. The endpoint stages the audit event with `record_hold_change` BEFORE its
  commit; what must follow the commit (storage object lock, the erasure-sweep nudge, delivering the
  staged event) is a `HoldChange` that `finish_hold_change` performs. **A hold freezes the file's content**
  (v0.7.0): writes refuse via `api/hold_refusal.refuse_if_frozen` / `assert_content_mutable` / `unheld_file_ids()`, tasks skip a frozen file (`tasks/hold_skip.py`), a new comment is staged as `content.hold.annotation`; `tests/unit/holds/test_hold_freeze_coverage.py` must classify every write route and task. `services/holds/content_hold_queries.py` holds the read-side questions.

- **Org audit view** — `services/audit/org_audit_view.py` resolves `actor_display` / `target_display` /
  `resource_display` for the organization admin's audit screen at READ time (three queries per page), and
  only inside the org: a non-member (left, operator, failed login) or another tenant's / personal /
  deleted resource gets `None`, never a label. Names are never stored in an event. `member_id_for_uuid`
  answers `None` for both an unknown uuid and a non-member's, so a 403 on it is not an existence oracle.

- **File availability** — `services/files/file_availability.py` is the ONE read rule: unavailable = trashed
  (`deleted_at`, #1101; for everyone, platform role included) or quarantined where the platform
  role did not reach the row. Lists: `exclude_unavailable`/`available_pred`
  (`include_quarantined=unavailable_list_exempt(bypass)`); per row: `is_unavailable_for`/
  `is_unavailable(platform_reached=)`; index post-filters: `unavailable_among`; WS twin (#908):
  `is_notification_suppressed*`/`filter_suppressed_file_uuids`, called from
  `services/notifications/file_ws_event.send_ws_event_for_file`, the required site for any event naming a file.
  Never filter the flags by hand (`test_file_availability_single_source.py`); erasure/purge must
  not use the rule (`test_erasure_ignores_availability.py`). Re-applied on the async export plane.

- **Abuse takedown / quarantine** — `services/takedown/takedown_service.py` is where quarantine is SET (facade,
  #1253: `takedown_predicates` = review reach, `takedown_authority` = who may act,
  `takedown_notices` = owner notices + audit; "platform wins"). Patch
  `app.services.takedown.takedown_notices.audit_logger`, not the service module's, in tests.
  **Notice records (issue #1254):** `quarantine_file` requires `notice=` XOR `operator_action_reason=` and writes
  the `takedown_notice_file` link BEFORE its first commit (a failure rolls the flags back), `release_file` closes
  the links in the same commit. Write side `takedown_notice_service` (never commits), reads
  `takedown_notice_queries`, owner email `takedown_notification_service` (recipients from the record only, one
  email per owner per notice, delivery log). Details: `docs/security/abuse-and-takedown.md`.
