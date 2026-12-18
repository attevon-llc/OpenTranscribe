# api: speaker, pipeline-plan, lite and privacy route detail

Detail moved out of `backend/app/api/CLAUDE.md`. The one-line rules stay there.

## Speaker detection is validated by the pipeline plan (#1224)

`GET /user-settings/pipeline` (`endpoints/transcription/pipeline_settings.py`, capability
`transcription.prefs`, read-only, DB reads only) returns the four steps of the caller's next
file from `services/transcription/pipeline_plan.py`. `PUT /user-settings/transcription` resolves
the plan on the would-be state and answers **409 with `detail: {"code", "message"}`** (stable
code plus the fixed sentence from `pipeline_plan.ISSUE_MESSAGES`, never exception text) for a NEW
`diarization_source` / `diarization_asr_config_uuid` that produces a diarization-step error;
re-saving an unchanged stored value is never refused. An endpoint that changes what the plan
depends on asks the plan; it does not add a `source == "..."` check.

The ASR-side switches ask it too (#1225, `services/asr/asr_switch_plan.py`):

- `set-active` / `clear-active` answer the same 409 for an error the switch would INTRODUCE,
  and otherwise return `pipeline_issues`.
- `POST /asr-settings` returns `auto_activated` (a first config that would break speaker
  detection is saved but not activated) and `pipeline_issues`.
- Delete promotes the first remaining config that keeps the choice runnable, else clears, and
  answers the switch shape (`config_uuid` + `pipeline_issues`, #1236).
- `PUT /asr-settings/config/{uuid}` with `is_active: false` is a switch as well (an off
  configuration is treated as absent, #1207): it asks the plan for every user whose active
  pointer names the config (owner and members of a shared one) and answers the same 409.
- A #1109-locked source is never refused on the diarization step.
- `DELETE /asr-settings/config/{uuid}` and `/all` answer `ASRConfigDeleted` (switch shape plus
  `deleted` and `diarizer_source_reverted`, #1226): a deleted config named as someone's speaker
  detector (`asr_config`) resets that choice for every holder.

## Lite is cloud-only for transcription and speaker detection (#1228)

Every local option is a 409 with the plan's `{code, message}`, from `utils/lite_mode.py`
(`refuse_on_lite`, `plan_refusal`) or the plan itself.

- `local_asr_unavailable`: an ASR switch onto local Whisper (`set-active` a local config,
  `clear-active`, deleting the last config that can transcribe), creating or updating a `local`
  config, `/asr-settings/local-model/set`, engine-settings `engine_families` (turning a family
  on) and `forced_alignment_languages`, and any per-file `whisper_model`
  (`services/local_models/model_choice.py`, the one chokepoint upload, URL and reprocess share).
- `local_diarization_unavailable`: the settings PUT for "this server" and a manual re-detection
  whose plan resolves to this server's engine (Automatic included).
- `GET /transcription/system-defaults` omits `local` on lite. Reprocess (single and bulk)
  refuses an unrunnable plan BEFORE deleting the transcript or clearing speakers
  (`files/reprocess.refuse_unrunnable_rerun`).
- Pinned row by row, each with a full-image control, in `tests/api/test_lite_settings_refusals.py`.

## Speaker removal: `services/speakers/speaker_cleanup.py` (#1214)

A route that deletes a speaker or moves one out of a cluster or profile calls
`capture_speaker_impact` before the write and `raise_if_incomplete(reconcile_speaker_impact(...))`
after the commit. Hand-rolling `remove_speaker_embedding`, a cluster-centroid delete or a profile
recompute is how every per-speaker path used to leave the removed voice inside a centroid or
profile embedding.

Routes covered: `POST /speakers/{uuid}/merge/{target}`, `POST /speakers/{uuid}/verify`,
`PUT /transcripts/segments/{uuid}/speaker` (orphan cleanup), `DELETE /speaker-profiles/profiles/{uuid}`,
and `/speaker-clusters` unassign, split, merge, promote, batch-verify and `DELETE`.

When the cleanup cannot finish they answer **503** with a fixed message although the change
committed: the status reports the privacy cleanup, not the write. A route wrapping its body in
`except Exception` must re-raise `SpeakerCleanupIncompleteError` (as `delete_speaker_profile`
does) or it becomes a 500. `main.py`'s `OpenTranscribeError` handler maps by MRO, so a subclass
keeps its family's status (`SpeakerCleanupIncompleteError` -> `SearchIndexError` -> 503).

## Assigning a speaker honours the unassignment blacklist (#1233)

Rule and per-path table: `backend/app/services/CLAUDE.md` -> "Unassigning".

- `POST /speaker-clusters/{uuid}/unassign` also unlinks the cluster's promoted profile and
  records cannot-link plus profile blacklist rows; `/split` is the same unassignment, and so is
  `/speakers/{uuid}/verify?action=reject` on a linked speaker.
- Bulk routes REFUSE a blocked speaker and say so (`/batch-verify` per-speaker `errors` plus
  `blocked_speaker_uuids`; `/{source}/merge/{target}`'s `blocked_speaker_uuids`).
- Single-speaker explicit routes (a typed display name, and `/batch-verify` with
  `override_unassignment: true` for exactly ONE speaker, 422 for more) LIFT it via
  `speaker_identity_rules.lift_profile_blacklist`.
- A 200 from `/batch-verify` can still carry `failed_count > 0`: a client must never read it as
  success.
- `POST /speakers/{uuid}/merge/{target}` carries the source's rows to the target
  (`carry_blacklist`) before the CASCADE drops them.
- Use the `speaker_cleanup` helpers; a second blacklist check is how the old one-direction
  cannot-link check came to exist beside a profile-only one.

## `user.email` has exactly three writers (#867 follow-up)

The account holder via `PUT /users/me` (password-proven); a super_admin via
`PUT /admin/users/{uuid}/external-email` for an already-linked account accepting an IdP's
updated address; and the IdP itself at JIT sync. **`PUT /users/{uuid}` is not one of them**: it
403s on an email change for every caller, including super_admin, and no-ops on resubmitting the
unchanged value (a plain-admin write with no password proof used to be a fourth, ungated writer,
the account-takeover shape `auth/account_linking.py` exists to close elsewhere). See
`test_admin_user_update_privilege_boundary.py`.

⚠️ Since #912 the super_admin authority also refuses an `auth_type == local` target outright:
for a `local` account the email IS the credential identity, so `PUT /users/me` is its only
writer. `PUT /admin/users/{uuid}/link-identity` writes `oidc_subject` / `ldap_uid` /
`pki_subject_dn` (and, since #912, `auth_type`), never `user.email`, so it adds no authority.

## Privacy policy routes (#1280)

**Purge routes never decide authority themselves.**

- All three purge routes build a `PurgeScope` from the request context (never the body) and call
  `privacy.queue_purge`, which refuses with 409 `policy_still_enabled` unless the target is OFF
  at the purging layer or above, fails closed, and queues `privacy.purge_voiceprints`. The body
  must carry the literal `confirm: "PURGE"` (422 otherwise).
- `POST /admin/privacy-policy/purge-reverify` (super_admin) queues `privacy.purge_reverify` now,
  with `grace_seconds` >= 300 so a purge still running is not failed as interrupted.

**List and detail routes never show what the policy hides.**

- Speaker, profile and cluster responses are shaped through `services/privacy/redact_view`
  (`redact_speaker_rows`, `derived_profile_genders`, `PrivacyView`): inferred gender serializes
  as `null` and an unverified voiceprint suggestion is omitted while the owner's scope has the
  feature off, using `set_committed_value` so the DB row is never changed.
- A route that would CREATE or RECOMPUTE voiceprints (cluster recluster, analyze-outliers,
  promote, merge, split) calls `require_voiceprints` and answers 409
  `{code: "voiceprints_disabled", locked_by}`; list routes keep their response models and return
  empty.
- Per-record decisions take the scope from the record's row (file or profile owner and
  organization), not from `ctx`; the cluster actions act on the caller's own active scope
  (`current_user`, `ctx.org_id`).
- A response that EMBEDS a speaker is shaped too: `files/transcript_view.redact_response_speakers`
  (file detail and `GET /files/{uuid}/segments`) and `redact_speaker_rows` in the segment
  text-edit and speaker-reassign responses; the stored `attribute_confidence` keys `gender`,
  `alignment` and `alignment_hint` are withheld together. A NEW route that returns a `Speaker`
  (directly or on a segment) must do the same, after its last commit. It redacts before computing
  status (`redact_speaker_rows` recomputes the status of every row it changed);
  `tests/api/test_segment_edit_response_privacy.py` pins both segment-edit endpoints.
- `GET|PUT /user-settings/speaker-attributes` resolve for `ctx.org_id` (`gender_locked_by`:
  platform, instance, organization or null; the user's own switch is never a lock).
  `GET /embeddings/migration/status` carries `policy_skipped`. A plan PREVIEW (no
  `media_file_id`) is judged in the request's active organization; a real file in its own row's
  organization.
- Page-level lists (`GET /files`, `GET /collections/{uuid}/media`) build ONE `PrivacyView` and
  hand it to `FormattingService.format_media_file(..., privacy=)`: the speaker chips ask the
  voiceprint policy per file scope, not per speaker. A `speaker` filter matches the name the page
  shows: `services/files/file_list_filters.hidden_speaker_name_clause` (SQL twin of
  `hide_machine_identities`) makes a display name a voiceprint made unmatchable while its file's
  voiceprints are off (the diarizer name always matches), and the list loads the label columns up
  front (`LIST_SPEAKER_COLUMNS`). `GET /speaker-profiles/profiles` counts only the links
  `machine_identity_clauses` does not hide.
- A switch change is relabelled by `services/privacy/label_reindex.py` (see
  `services/search/CLAUDE.md`); the three `policy_admin` writers take the acting user for their
  audit event.
