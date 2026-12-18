# app/services/live — live transcription sessions (issue #69)

The v0.8.0 live transcription design notes (contracts and this package's part). The browser sends audio
straight to the engine; Python only decides whether a session may start, mints the token and keeps
the row that says whether the session is alive.

## Where things live

| Concern | Home |
|---|---|
| Token: mint (`EdDSA`, `typ ot-live+jwt`), decode, `verify_live_token_for_control` | `tokens.py` |
| Start / re-issue / `mark_open` / `mark_ending`, the gate order | `sessions.py` |
| The engine's `Heartbeat` (open on the first, refuse past `max_s` or when live is off); served by `app/internal_rpc` | `heartbeat.py` |
| Which engine and kind (`place`): one engine from `AdminService.Capacity`, a fleet (`OT_ENGINE_FLEET`) from the registry records (ready, not draining, most free slots of the kind); `live_slots_free_by_kind` (a kind is admitted on its own count; an engine without it falls back to the shared `live_slots_free`) and `live.<kind>` features either way. The session is bound to the engine's HOST NAME (`live.engine_name`, the record's `live_name`; the host of `OT_ENGINE_URL` for one engine), never `CapacityResponse.engine_id` (a per-process uuid nginx cannot route); nginx's `$live_upstream` map lists every engine host | `engine_pick.py` |
| The engine selector's rows | `engine_catalog.py` |
| `vp`, `idp`, `txt`, `max_s` claims | `claims_policy.py` |
| `voiceprint_changes` (Redis pub/sub, no vectors): `upsert` / `delete` / `scope_changed`, the HMACs that name an owner or org | `voiceprint_events.py` |
| The match bands sent to the engine (raw cosine; batch thresholds + `LIVE_SPEAKER_BAND_*`) | `bands.py` |
| Which voiceprints a session may match against: scope, `scope_version`, the rows; SQL in `profile_scope_queries.py`; vectors by `mget` in `opensearch_service/profile_reads.py` | `profile_scope.py` |
| The engine's `Checkpoint` (finished segments since the last one; unique on `(session, seq)`) and the draft read from them; the `SessionEnded` tail replaces stored segments from its first start (`draft.merge_tail`, the engine's relabel rule) | `checkpoints.py`, SQL in `checkpoint_queries.py`, `draft.py` |
| Closing sessions nobody talks about (minted > 5 min and never opened; open/ending with no sign of life for `live.abandon_after_s`): bounded keyset sweep, claim then act, no transaction across the object store; Celery beat `live.sweep_sessions` every 60 s (`tasks/live_sweeper.py`); SQL in `sweeper_queries.py`. A session with segments under `live-parts/` ends `abandoned` with an EMPTY engine report and queues the assembly (the bucket listing is the truth); only with no parts does a legacy multipart archive get completed (longest part run from 1) or aborted by `archive_recovery.py` (minio-py through `multipart_upload`, not boto3: the repo has one storage client; removed in the release after v0.8.0) | `sweeper.py` |
| The segmented archive's assembly ("concatenation pipeline", Chime/LiveKit's shape): list `live-parts/<file uuid>/`, lay the segments out in time order with exact silence in every hole, true WAV header, stream into the work file `live-parts/<file uuid>/assembled.wav` (minio-py `put_object(length=-1, part_size=16 MiB)`: memory is one part), then the engine's `Media.Render` audio export (`flac`, feature `media.audio_export.flac`) encodes it and the FLAC is stored at `live/<file uuid>/audio.flac` through a temp file (`Render` takes one source, not a list of parts, hence the work file; Python never encodes). `audio.wav` under `live/` is a recording written before FLAC (legacy multipart, earlier assembly): `archive_keys.is_archive_key` accepts both, SHA-256 of the PCM against the engine's `pcm_sha256` (a mismatch or a hole means `complete=false`, the audio is kept). Pure layout + storage calls, no SQL | `archive_assembly.py` |
| What `live.assemble_archive` does around it (`tasks/live_assembly.py` is only the shell: `acks_late`, utility queue, backoff on storage errors): read the session, assemble with NO session open, attach the recording in one short transaction (`assembly_queries.attach_assembled`, refused when the file got another recording meanwhile), delete the parts best-effort, dispatch the batch pass once (`dispatched` on the session row) | `assembly_run.py`, SQL in `assembly_queries.py` |
| An assembly nobody ran: the parts prefixes are listed (`archive_orphans.listed_parts_uuids`), Postgres is asked about those files in one `= ANY(:keys)` statement (`assembly_queries.pending_assemblies`: `ended`/`abandoned`, not revoked, empty `storage_path`, not held), and a session that has gone 30 minutes without a queueing (its end, or `archive.assembly_queued_at` from the last sweep) gets `live.assemble_archive` again. A refused assembly (`archive.assembly_error`) is never queued again. Celery beat `live.redispatch_assembly` every 10 min (`tasks/live_sweeper.py`) | `assembly_redispatch.py` |
| Removing live archives nothing stands behind, each root by its own rule: `live/<file uuid>/` is kept for a `minted`/`open`/`ending` session, the file's `storage_path`, a PENDING ASSEMBLY (`ended`/`abandoned`, not revoked, empty `storage_path`) or a hold; `live-parts/<file uuid>/` for the same except the `storage_path` clause (left-over parts of an attached recording go). Revoked or erased sessions never reappear; refuses on an empty database, bounded per tick over both roots; Celery beat `live.sweep_orphan_archives` every 15 min (`tasks/live_sweeper.py`) | `archive_orphans.py` |
| All SQL for `live_session` | `session_queries.py` |
| SQL of the identity carry-over (the draft's speakers, profiles, orphan delete) and of the voiceprint event's user and organization uuids | `identity_carry_queries.py`, `voiceprint_event_queries.py` |
| Stuck-file recovery's exclusion of an open live file | `models/media.exclude_open_live_files` |

## Rules

- **Gate order** (cheapest and most final first): service token (closed by default, no scope is
  declared) -> `live.enabled` -> legal processing gate (both in `api/endpoints/live.py`: the legal
  gate reaches `app.tasks`, which a service may not import) -> per-user cap under a `FOR UPDATE` on
  the user row -> engine pick (503 + `Retry-After`, 422) -> rows -> privacy claims -> token.
- **`exp` bounds only the connect.** `verify_live_token_for_control` checks signature, `aud`, `iss`,
  `typ`, `kid`, that `sid` is `minted|open|ending` and that `eng` is the caller; never `exp`. It
  uses `jwt.BaseClaimsRegistry`, not `JWTClaimsRegistry`, because the latter applies `exp`/`nbf`.
- **`joserfc` quirks (1.8.0):** `EdDSA` is not "recommended" so it is listed in `algorithms` on
  both sides, and it warns it is deprecated by RFC 9864 (`Ed25519` is the fully-specified name).
  The plan fixes `EdDSA` for the engine's `jsonwebtoken` crate; the one warning is filtered.
- **Privacy only restricts.** `vp` is the file layer plus every policy layer
  (`privacy/policy.voiceprint_decision_for_file`), evaluated on the file row the session just
  wrote; `idp` is `name_unconfirmed` only when `vp` and `live.identity_display = follow_batch`;
  `txt` is `after_session` while an administrator lock forces redaction.
- **Voiceprint scope is the batch matcher's** (`PermissionService.get_matchable_profile_ids` in
  the session's tenant) minus profiles with no usable voiceprint (`voice_state != ok`, no
  embedding); the user, tenant and file come from the session row the token names, never from
  the request. The **profile layer** (#1132) is part of that scope twice over: the matcher drops a
  restricted profile, and one that is not `granted` while `privacy.profile_consent_required` is on,
  and `profile_scope_queries.profiles_with_voiceprint(consent_required=)` applies the same clause
  (`profile_consent_gate.profile_consent_clause`) again, so live is never wider than batch
  (`tests/unit/live/test_live_profile_scope_consent.py`). A grant publishes `scope_changed`
  (`consent_service.publish_scope_changed`, after the commit). `vp` is checked twice (the claim and a fresh policy read). Vectors are read by
  `mget` (real time, no query to plan), normalised, and a corrupt vector is dropped, never sent.
- **Voiceprint change events** are published after the OpenSearch write has succeeded, from the
  choke points: `store_profile_embedding(_v4)` (upsert), `remove_profile_embedding` and the
  erasure paths (delete), `delete_speaker_docs_by_query` (scope_changed for everyone, because a
  query cannot name its profiles). `tests/unit/tooling/test_voiceprint_change_publishers.py` scans
  `app/` and fails on a writer of profile documents that is neither publishing nor reviewed.
  `owner` equals the token's `fk`; delete events name nobody. A publish never raises. The
  Postgres row (`last_embedding_update`, `voice_state`) is committed just after the OpenSearch
  write, so an engine that fetches on an `upsert` in that millisecond can see `not_visible`; the
  60 s re-validation heals it.
- **`scope_changed`** is published after the commit by a collection share and unshare, by
  `request_label_resync` (the one place every layer's voiceprint switch change ends) and by an
  administrator removing or restoring an account. The writers of `CollectionMember` and
  `UserGroupMember` are deliberately not publishers (a dozen of them); the 60 s re-validation
  bounds their effect. `tests/unit/tooling/test_voiceprint_change_publishers.py` fails on a new writer
  of `CollectionShare`.
- The private key is read from `OT_LIVE_TOKEN_KEY_FILE` (API container only). Public halves sit in
  `live-keys/<kid>.pub.pem` for the engine; `scripts/lib/live_keys.sh` makes both.
- **A sweeper-closed session ends `abandoned`** (the engine's late `SessionEnded` is refused, so it ends `revoked`); `finalise_session(final_state="abandoned")` is the same end as the engine's, with the draft read from the checkpoints and no tail. The writers `finalise` needs above the service layer (`save_draft`, dispatch, queueing the assembly) are `tasks/live_handoff.PORTS`.
- **Archive layouts (`SessionEndedRequest.archive_layout`).** `SEGMENTS`: `finalise` stores the engine's report (`EngineReport`) on the session row and queues `live.assemble_archive` instead of the batch pass; the file has no `storage_path` until the assembly attaches it (an incomplete archive is still assembled, holes as silence, so draft and batch timelines agree). `UNSPECIFIED` (zero, an old engine) and `MULTIPART_WAV` read as the legacy path: `object_key` is the recording and the batch pass starts at once (removed in the release after v0.8.0, with `archive_recovery.complete_or_abort`). A `revoked` end keeps no archive in any layout: `handle_session_ended` discards both roots after the end is committed (the engine may only `PutObject`). A refusal no retry can fix (an overlap, a size no WAV holds, parts that are gone) is terminal: `archive.assembly_error`, the file goes to `ERROR` with the fixed `LIVE_RECORDING_FAILED_MESSAGE` (reason `live_recording_failed`, permanent retry category) and its owner gets the pipeline's failure notification (`live_handoff.notify_assembly_failed`); the parts stay and `/recover` is still possible. Assembly is idempotent: deterministic bytes, a retry after the parts were deleted finds `live/.../audio.flac`, `dispatched` stops a second batch pass.
- **A name a person confirmed on the draft follows the VOICE, not the label** (`identity_carry.py`, hooked into
  `storage.save_transcript_segments`): the batch pass reuses the draft's speaker rows by label
  and its numbering differs, so the draft's confirmed identities (`is_person_verified`, a name or
  a profile) are stashed before the draft is replaced and given to the batch speaker with most
  overlap (at least half of its own speech inside the confirmed spans, one each). Suggestions are
  never stashed; a draft row left with no speech is deleted; a deleted profile has no `profile_id` to carry.
- **`POST /live/sessions/{uuid}/recover`** takes the browser's `MediaRecorder` backup of a session the engine could not finish (`recovery.py`: `prepare` -> the handler stores the bytes at `user_<uid>/file_<fid>/` -> `finish`). Allowed for `open`/`ending` (ended with `final_state=recovered`, draft from the checkpoints), for `ended`/`abandoned` with no recording (the backup is attached and the batch pass starts) and, by owner decision O-4, for `ended`/`abandoned` whose OWN engine recording is incomplete (`recording_state.recoverable`: holes, `complete=false` or `assembly_error`, and no pipeline reading it: the file is `COMPLETED` or `ERROR`): the backup replaces recording and transcript, a failed dispatch puts the engine's recording back (`session_queries.RecordingBefore`). `minted`, a complete recording, one that is an upload already and a stranger's session are 409/404. The file detail carries `live_recording` (`recording_state.describe`, the owner only: `incomplete`, `missing_s`, `assembly_failed`, `recoverable`) so the file page offers the backup only when the server would accept it. The engine's archive is aborted and deleted afterwards. A session someone else ended meanwhile is 409 and the stored backup is removed. **A held file is refused first (409 `FILE_UNDER_LEGAL_HOLD`, action `recover`, before any byte is stored)**: recovery replaces the recording and the transcript (freeze plan §3.1, "recover"); `test_hold_freeze_coverage.py` chains `recover_session` -> `_store_backup` -> `refuse_reprocess_if_held`.
- **MinIO deletes an unfinished multipart upload after `api stale_uploads_expiry` (24 h, counted from initiation; lifecycle rules cannot act on multipart uploads), so `archive_recovery` has a deadline.** Compose pins `MINIO_API_STALE_UPLOADS_EXPIRY`; `test_minio_stale_upload_expiry.py` keeps it above the longest recording. On AWS S3 an `AbortIncompleteMultipartUpload` bucket rule is required (`docs-site/docs/operations/engine-preview.md`, "The session archive"). `integration/test_live_archive_store_live.py` proves prefix-scoped listing and completion on the real store.
- **Erasure** reaches the engine's archive through `archive_keys.archive_prefixes` (`live-parts/<file uuid>/` and `live/<file uuid>/`, outside `user_<uid>/file_<fid>/`): `services/erasure_receipt` counts both (`s3.media.live`), removes them and aborts unfinished uploads, and counts the checkpoint rows (`pg.live_session_checkpoint`); a failure is a `live_archive` error, so the receipt is not `verified`.
- A live `media_file` is `PROCESSING` with `live = true` and no storage path until the session
  ends (the persistence step); recovery selectors AND in `exclude_open_live_files()`.
