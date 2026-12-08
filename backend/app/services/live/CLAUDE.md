# app/services/live — live transcription sessions (issue #69)

Plan: `docs/design/v080_opt_wave4_plan.md` (§3 contracts, §4 this lane). The browser sends audio
straight to the engine; Python only decides whether a session may start, mints the token and keeps
the row that says whether the session is alive.

## Where things live

| Concern | Home |
|---|---|
| Token: mint (`EdDSA`, `typ ot-live+jwt`), decode, `verify_live_token_for_control` | `tokens.py` |
| Start / re-issue / `mark_open` / `mark_ending`, the gate order | `sessions.py` |
| The engine's `Heartbeat` (open on the first, refuse past `max_s` or when live is off); served by `app/internal_rpc` | `heartbeat.py` |
| Which engine kind, from `AdminService.Capacity` (`live_slots_free`, `live.<kind>` features); the session is bound to the engine's HOST NAME (`DIAR_NATIVE_URL`), never `CapacityResponse.engine_id` (a per-process uuid nginx cannot route) | `engine_pick.py` |
| The engine selector's rows | `engine_catalog.py` |
| `vp`, `idp`, `txt`, `max_s` claims | `claims_policy.py` |
| `voiceprint_changes` (Redis pub/sub, no vectors): `upsert` / `delete` / `scope_changed`, the HMACs that name an owner or org | `voiceprint_events.py` |
| The match bands sent to the engine (raw cosine; batch thresholds + `LIVE_SPEAKER_BAND_*`) | `bands.py` |
| Which voiceprints a session may match against: scope, `scope_version`, the rows; SQL in `profile_scope_queries.py`; vectors by `mget` in `opensearch_service/profile_reads.py` | `profile_scope.py` |
| The engine's `Checkpoint` (finished segments since the last one; unique on `(session, seq)`) and the draft read from them; the `SessionEnded` tail replaces stored segments from its first start (`draft.merge_tail`, the engine's relabel rule) | `checkpoints.py`, SQL in `checkpoint_queries.py`, `draft.py` |
| Closing sessions nobody talks about (minted > 5 min and never opened; open/ending with no sign of life for `live.abandon_after_s`): bounded keyset sweep, claim then act, no transaction across the object store; Celery beat `live.sweep_sessions` every 60 s (`tasks/live_sweeper.py`); SQL in `sweeper_queries.py`; the multipart archive is completed (longest part run from 1) or aborted by `archive_recovery.py` (minio-py through `multipart_upload`, not boto3: the repo has one storage client) | `sweeper.py` |
| Removing `live/<file uuid>/` archives nothing stands behind (no `minted`/`open`/`ending` session, not the file's `storage_path`, file not held): revoked or erased sessions never reappear; refuses on an empty database, bounded per tick; Celery beat `live.sweep_orphan_archives` every 15 min (`tasks/live_sweeper.py`) | `archive_orphans.py` |
| All SQL for `live_session` | `session_queries.py` |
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
  the request. `vp` is checked twice (the claim and a fresh policy read). Vectors are read by
  `mget` (real time, no query to plan), normalised, and a corrupt vector is dropped, never sent.
- **Voiceprint change events** are published after the OpenSearch write has succeeded, from the
  choke points: `store_profile_embedding(_v4)` (upsert), `remove_profile_embedding` and the
  erasure paths (delete), `delete_speaker_docs_by_query` (scope_changed for everyone, because a
  query cannot name its profiles). `tests/unit/test_voiceprint_change_publishers.py` scans
  `app/` and fails on a writer of profile documents that is neither publishing nor reviewed.
  `owner` equals the token's `fk`; delete events name nobody. A publish never raises. The
  Postgres row (`last_embedding_update`, `voice_state`) is committed just after the OpenSearch
  write, so an engine that fetches on an `upsert` in that millisecond can see `not_visible`; the
  60 s re-validation heals it.
- **`scope_changed`** is published after the commit by a collection share and unshare, by
  `request_label_resync` (the one place every layer's voiceprint switch change ends) and by an
  administrator removing or restoring an account. The writers of `CollectionMember` and
  `UserGroupMember` are deliberately not publishers (a dozen of them); the 60 s re-validation
  bounds their effect. `tests/unit/test_voiceprint_change_publishers.py` fails on a new writer
  of `CollectionShare`.
- The private key is read from `OT_LIVE_TOKEN_KEY_FILE` (API container only). Public halves sit in
  `live-keys/<kid>.pub.pem` for the engine; `scripts/lib/live_keys.sh` makes both.
- **A sweeper-closed session ends `abandoned`** (the engine's late `SessionEnded` is refused, so it ends `revoked`); `finalise_session(final_state="abandoned")` is the same end as the engine's, with the draft read from the checkpoints and no tail. The archive's WAV header keeps the placeholder length (header re-upload is unproven). The writers `finalise` needs above the service layer (`save_draft`, dispatch) are `tasks/live_handoff.PORTS`.
- **A name a person confirmed on the draft follows the VOICE, not the label** (`identity_carry.py`, hooked into
  `storage.save_transcript_segments`): the batch pass reuses the draft's speaker rows by label
  and its numbering differs, so the draft's confirmed identities (`is_person_verified`, a name or
  a profile) are stashed before the draft is replaced and given to the batch speaker with most
  overlap (at least half of its own speech inside the confirmed spans, one each). Suggestions are
  never stashed; a draft row left with no speech is deleted; a deleted profile has no `profile_id` to carry.
- **`POST /live/sessions/{uuid}/recover`** takes the browser's `MediaRecorder` backup of a session the engine could not finish (`recovery.py`: `prepare` -> the handler stores the bytes at `user_<uid>/file_<fid>/` -> `finish`). Allowed for `open`/`ending` (ended with `final_state=recovered`, draft from the checkpoints) and for `ended`/`abandoned` with no recording (the backup is attached and the batch pass starts); `minted`, a session with its own recording, and a stranger's session are 409/404. The engine's archive is aborted and deleted afterwards. A session someone else ended meanwhile is 409 and the stored backup is removed. **A held file is refused first (409 `FILE_UNDER_LEGAL_HOLD`, action `recover`, before any byte is stored)**: recovery replaces the recording and the transcript (freeze plan §3.1, "recover"); `test_hold_freeze_coverage.py` chains `recover_session` -> `_store_backup` -> `refuse_reprocess_if_held`.
- **MinIO deletes an unfinished multipart upload after `api stale_uploads_expiry` (24 h, counted from initiation; lifecycle rules cannot act on multipart uploads), so `archive_recovery` has a deadline.** Compose pins `MINIO_API_STALE_UPLOADS_EXPIRY`; `test_minio_stale_upload_expiry.py` keeps it above the longest recording. On AWS S3 an `AbortIncompleteMultipartUpload` bucket rule is required (`docs-site/docs/operations/engine-preview.md`, "The session archive"). `integration/test_live_archive_store_live.py` proves prefix-scoped listing and completion on the real store.
- **Erasure** reaches the engine's archive through `archive_keys.py` (`live/<file uuid>/`, outside `user_<uid>/file_<fid>/`): `services/erasure_receipt` counts (`s3.media.live`), removes and aborts its unfinished uploads, and counts the checkpoint rows (`pg.live_session_checkpoint`); a failure is a `live_archive` error, so the receipt is not `verified`.
- A live `media_file` is `PROCESSING` with `live = true` and no storage path until the session
  ends (persistence lane); recovery selectors AND in `exclude_open_live_files()`.
