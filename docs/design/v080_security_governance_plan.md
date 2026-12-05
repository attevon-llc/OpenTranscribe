# v0.8.0 security and governance plan: #1393, #1213, #1196, #468

- Written 2026-12-04, planning pass only. No code, issue or setting was changed.
- **[Cross-plan note 2026-12-04, optimization plan rev 2]** Consistency edits marked with this tag were added by the v0.8.0
  optimization-plan editor after the owner's rulings; they change nothing else in this plan. Summary:
  #1196 phase 2 is in v0.8.0 as an engine stage, designed in `v080_optimization_plan.md` §7, which
  adopts R3–R8 and the §3.4 design of this plan; the L1196-P2 lanes are superseded by its lane L3-A.
  The engine is in this repo at `engine/` (D1); the live ticket is specified by its lane L4-A.
- Worktree / branch: `.claude/worktrees/release-v0.8.0` on `release/v0.8.0` (cut from `release/v0.7.0` at
  `60705238f`). Every `file:line` below was read at that commit.
- Executor: a fresh agent with no memory of the planning conversation. Read this file, then the nested
  `CLAUDE.md` files named in each section, before the first commit. One lane = one worktree under
  `.claude/worktrees/<name>` on its own branch (root `CLAUDE.md`, "Where files live"); lanes run light checks only,
  the coordinator runs one wave on the merged tree (global rules, "Multi-agent lanes").
- Sources read: the four issues with all comments (`gh issue view <n> --comments`), `docs/design/v080_issue_triage.md`
  rows 49-52 and notes at `:188-200`, `docs/design/v080_backend_hot_path_audit.md` section 6 (where Rust meets
  Python), the WIP branch `feat/1393-service-tokens`, and the code cited per section.

## 0. Milestone fit (owner question G0, read first)

The triage (`v080_issue_triage.md:49-52, :276, :305` item 10) recommends **moving all four out of v0.8.0**:
v0.8.0's theme is the native media hot path, and none of these touch the processing path. This plan is written so
each issue can run in any release. Recommended split, with the reason:

| Issue | Recommendation | Why |
|---|---|---|
| #1393 service tokens | **KEEP in v0.8.0** (against the triage) | The Rust pipeline and an external STT API (section 6) need a machine credential, and the WIP plan is complete and executable today. Its backend lane needs no GPU and no stack, so it does not compete with the hot-path lanes. |
| #1196 phase 1 (honest labelling) | KEEP | One small frontend/docs lane; closes the tester's surprise now. |
| #1196 phase 2 (audio masking) | ~~MOVE to v0.9.0 unless the owner wants it now~~ **[Cross-plan note 2026-12-04, optimization plan rev 2]** **In v0.8.0 by owner decision**, as an engine stage: optimization plan §7 / L3-A | Needs a scope decision, and its timing input (word timestamps) is being rewritten by the Rust ASR in this release (section 6). Built after the Rust contract settles, it is built once. |
| #1213 chat after deletion | MOVE to v0.9.0 with #98 (compliance) | Policy first; the code is M and has no v0.8.0 dependency. |
| #468 CLA | Milestone-free governance task | Owner/legal critical path (agreement text); the repo-side work is about one hour once the text exists. |

## 1. #1393 scoped, revocable service tokens

### 1.1 State of the WIP branch

- `git log release/v0.7.0..feat/1393-service-tokens` = **one commit**, `a50145c7c docs(design): plan scoped, revocable
  service tokens (#1393)`, adding `docs/design/1393_service_tokens_plan.md` (775 lines). **No code exists yet.**
- Merge base = `60705238f` = the current tip of both `release/v0.7.0` and `release/v0.8.0`, so a rebase onto
  `release/v0.8.0` is a no-op today and will only conflict on that one new file if `release/v0.8.0` gains the same
  path (it will not).
- The WIP plan is the **authoritative executable spec** for this issue: data model (`service_token` table, `auth_type =
  'service'`, shape CHECK), token format `otst_<32 hex uuid>_<43 char secret>`, SHA-256 at rest with a shared
  `auth/bearer_secret.py` helper that SCIM also uses, `SecurityScopes` on `get_current_user`, the three external-verifier
  short-circuits, closed-by-default proof (declaration walker plus generated route sweep), seven opened routes, admin
  API, UI, i18n key list, registries to update, test plan with mutation proofs, and a 10-step commit sequence. **Do not
  re-derive it; execute it.** This section records only what changes because the target is now v0.8.0 and because of
  the Rust pipeline.

Documented patterns it already cites, re-checked: RFC 6750 sections 2.1 and 3.1 (Bearer transport,
`WWW-Authenticate` with `invalid_token` / `insufficient_scope`), RFC 6749 section 3.3 (scope syntax), FastAPI "OAuth2
scopes" (`SecurityScopes`, <https://fastapi.tiangolo.com/advanced/security/oauth2-scopes/>), NIST SP 800-63B
section 5.1.2.2 plus the OWASP Password Storage Cheat Sheet (a high-entropy, randomly generated secret is stored with a
fast approved hash; slow salted hashes are for low-entropy passwords), Python `secrets.token_urlsafe(32)` and
`hmac.compare_digest`, GitHub's prefixed token format (secret-scanner friendly), slowapi/`limits` for the per-token
rate, RFC 6585 section 4 / RFC 9110 for 429 + `Retry-After`. **OAuth 2.0 client credentials (RFC 6749 section 4.4)
was considered and not chosen**: it adds a token endpoint and a short-lived JWT, which makes "revocation takes effect
on the next request" depend on the JWT lifetime. The opaque, database-checked token gives immediate revocation, which
the issue's acceptance list requires. Client credentials can be layered on later by exchanging an `otst_` token for a
short-lived one; section 6.1 uses exactly that shape for live streaming.

### 1.2 Owner decisions (answers change the WIP plan only where noted)

| # | Question | Recommendation |
|---|---|---|
| T1 | Target release (WIP plan question 3) | **v0.8.0.** CHANGELOG `## [Unreleased]` (`CHANGELOG.md:8`) under Added; downstream-changes row in a new `docs/design/v080_downstream_changes.md` (copy the shape of `v070_downstream_changes.md`). |
| T2 | Legal processing gate (WIP question 1): with required legal documents configured, a service account has accepted nothing and its uploads are refused | Keep **no bypass** in this issue; file a follow-up for a super_admin attestation recorded on the service account's behalf. |
| T3 | Admin tier (WIP question 2) | super_admin only (SCIM precedent). |
| T4 | Should the Rust media service authenticate to the Python app with a service token? | **No** (section 6.1). Service tokens are for external callers acting as one owner. The internal Rust-to-Python and Python-to-Rust hops use network isolation plus a separate internal credential. |
| T5 | Reserve scope names for the STT API and live transcription now? | **Reserve the names in the docs only** (`media:stream` for live audio in, `media:live-read` for live captions out). No code until the pipeline contract fixes the transport (section 6.1). Adding a scope is one constant, one CHECK widening migration, and one route-table row; the WIP design keeps that cheap. |

### 1.3 Changes to the WIP plan for v0.8.0

1. **Migration number.** The WIP plan says `v473_add_service_tokens` on head `v472_add_audit_outbox_line_written`
   (still the head: `python3 scripts/release-tests/lib/alembic-head.py backend` printed `v472...` today). v0.8.0
   lanes for the Rust pipeline may add revisions. Re-derive the head when the lane **starts** and again before it
   **merges**; take the next free number (`backend/alembic/CLAUDE.md`, "PARALLEL LANES"). #1213's lane (section 2)
   also adds a revision: whichever merges second renumbers.
2. **Downstream note** goes into `docs/design/v080_downstream_changes.md`, not v070.
3. **Live WebSocket.** The WIP plan refuses service tokens on `/api/ws` (close 4003). Keep that. Live transcription
   for external clients is a separate, later route with its own scope (section 6.1), never the user notification
   socket.
4. **Internal hop guard.** Add to the WIP plan's step 3 one assertion in
   `tests/unit/test_service_token_scope_declarations.py`: no route under an internal-only prefix (whatever the Rust
   callback prefix becomes, section 6.1) declares a service-token scope. **[Cross-plan note 2026-12-04, optimization plan rev 2]** The internal hop is a gRPC
   servicer, not a FastAPI prefix (optimization plan §4.1, L4-H); it authenticates with the deployment's internal
   secret and rejects calls without it, so the assertion is: no FastAPI route declares a service-token scope for
   engine callbacks, and the servicer's auth test (L4-H) covers the hop. Until that prefix exists the assertion is a
   pending item, not code.
5. **i18n key list** (WIP plan section 14): unchanged, all 12 locales.
6. **Bring the plan file along.** `docs/design/1393_service_tokens_plan.md` exists only on `feat/1393-service-tokens`;
   it reaches `release/v0.8.0` with that branch's PR. Apply items 1-4 above as a `docs(design)` commit on the branch
   before step 1 so the executor reads one spec.

### 1.4 Lanes

| Lane | Worktree / branch | Content (WIP plan section 19 steps) | Depends on | Model / effort |
|---|---|---|---|---|
| **L1393-API** | reuse `.claude/worktrees/1393-service-tokens` on `feat/1393-service-tokens` | First `git rebase release/v0.8.0` (no-op today). Steps 1-6 (bearer digest helper, schema + migration, resolver, account guards, open seven routes, admin API) plus step 9 (docs). One commit per step. | nothing | sonnet, high (auth surface); opus review before merge |
| **L1393-UI** | `.claude/worktrees/1393-service-tokens-ui`, branch `feat/1393-service-tokens-ui` created **from L1393-API after its step 6 commit** (needs the generated OpenAPI types) | Steps 7 (UI, 12 locales) and 8 (E2E test, pending wave run) | L1393-API step 6 | sonnet, medium |

Do not start L1393-UI before step 6 lands: the frontend types are generated from the contract
(`frontend/src/lib/api/CLAUDE.md`, "Wire types come from the contract"), and hand-writing them first is the duplicate
the standards forbid.

### 1.5 Verification

Exactly the WIP plan's section 17: light tests in the lanes (format, scope declarations with its synthetic self-test,
redaction filter, schemas, static migration half, frontend unit tests, `npm run check:i18n`), and in the coordinator's
wave: admin API, auth refusals, generated route sweep, secret-never-logged, account guards, query plans, migration over a
reset and over an existing DB, integration sequence with `--with-mock-asr`, E2E, the seven mutation proofs (section
17.3, in a `git archive` copy under `.claude/tmp/ot-redcheck.*`), and a browser look at the tab in light and dark mode.

## 2. #1213 assistant chat prose and conversation scopes after a file is deleted

### 2.1 What happens today (verified)

- `file_cleanup_service.scrub_chat_citations` (`backend/app/services/file_cleanup_service.py:152-200`) removes every
  `chat_message.citations[]` entry naming a destroyed file, inside the row-delete transaction of `purge_media_file`
  (`:434`, scrub at `~:551`, or deferred and batched through `scrub_deferred_citations` for bulk, retention, trash and
  GDPR paths: `trash_purge.py:174-192`, `gdpr_erasure_steps.py:127-150`, `file_cleanup_cycle.py:259`). The daily
  `chat.retention_sweep` (`tasks/chat_retention.py`) runs `scrub_orphaned_citations` as crash recovery.
- `message.content` and `reasoning_content` are left alone on purpose (`api/endpoints/chat/citation_takedown.py`
  docstring, same decision for quarantine). The `[n]` marker dangles.
- Persisted citations are only the **used** ones (`chat/citations.py:319` `extract_used_citations`). Excerpts offered
  to the model but not cited also shaped the prose, and **no record of them survives the turn**. So today the app
  cannot even tell which messages were derived from a deleted file once the citation entry is gone.
- Scopes: `chat_conversation.context` / `chat_project.scope` keep deleted UUIDs on purpose (an emptied scope means
  "everything", `models/chat.py:134-136`). At turn time `context_resolver._resolve_explicit_files` (`:93-125`) skips
  missing files; a scope whose only picks are deleted resolves to `[]`, which **matches nothing** (fails closed). The
  user sees an empty answer plus the metadata row `chat.meta.scopeFilesDropped` ("Selected recordings not searched",
  `ChatMessageMeta.svelte:98`). Nothing tells them up front, and they can keep sending turns into a dead scope.

### 2.2 The decision the issue asks for (owner), with recommendation

Grounding: GDPR Art. 17(1) requires erasure of personal data "without undue delay" when the data subject withdraws
consent or objects; Art. 17(2) extends the duty to copies and replications the controller made. An assistant answer
that paraphrases a recording is a derived copy of whatever personal data the recording held. An ordinary user delete
is housekeeping, not an erasure request, and history the reader wrote with the assistant is the reader's own record.
So the policy should differ by **trigger**, not be one global switch.

| # | Question | Recommendation |
|---|---|---|
| C1 | Ordinary delete / trash purge / retention purge: what happens to assistant messages derived from the file? | **Mark, keep the prose.** The message shows "Based on a recording that has since been deleted", citations already gone. Export carries the same marker. |
| C2 | GDPR erasure (`gdpr_erasure_steps`) and any future legal erasure: what happens? | **Withdraw the prose.** `content` and `reasoning_content` are emptied in the same transaction as the file row delete; the UI and export render a localized tombstone ("This answer was removed because a recording it used was erased"). The user's own question stays. Counted in the erasure receipt. |
| C3 | Quarantine / takedown (reversible): what happens to the prose? | **Hide at read time, do not rewrite** (takedown is reversible, so it must not destroy). Same read-time pattern as `drop_quarantined_citations_bulk`: a quarantined source makes the message render the tombstone for every reader except a takedown reviewer with `unavailable_list_exempt(ctx.bypass)`. |
| C4 | Should an admin be able to choose "withdraw" for ordinary deletes too? | Yes, as a DB-backed `SystemSettings` key `chat.deleted_source_policy` with values `mark` (default) / `withdraw`, coded default in `core/constants.py` (root `CLAUDE.md`: settings are DB-backed, not env). Erasure always withdraws; the setting cannot weaken it. |
| C5 | A conversation whose scope now resolves to no file because every explicit pick was destroyed: empty scope or archive? | **Neither.** Keep the UUIDs (removing them widens the scope), do **not** auto-archive (archiving moves the user's thread out of sight for a reason they did not choose). Refuse the next turn with 409 `chat_scope_unavailable` and show a banner with "Choose recordings" (opens `FilePickerModal`) and "Search all my recordings" (clears the scope deliberately, by the user). |
| C6 | Messages created before this ships have no record of uncited sources. Backfill? | Backfill the source table **from persisted citations only** in the migration, and document that pre-release messages are linked only through what they cited. Exact provenance cannot be reconstructed. |
| C7 | Do deleted UUIDs left in a scope count as residual personal data after erasure? | No: a UUID with no row behind it identifies nothing. Keep them; say so in the policy text. |

The coordinator posts the approved C1-C7 table on #1213 as the "written policy" the acceptance asks for (this planning
pass does not comment on issues).

### 2.3 Design

**Provenance table** (integer keys inside, one indexed lookup per purge; replaces nothing, the JSONB citation scrub stays
for the snippets):

`chat_message_source` (new, `models/chat.py`):

| Column | Type | Notes |
|---|---|---|
| `id` | `BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY` | never leaves the backend |
| `message_id` | `BIGINT NOT NULL REFERENCES chat_message(id) ON DELETE CASCADE` | |
| `media_file_id` | `INTEGER NULL REFERENCES media_file(id) ON DELETE SET NULL` | NULL afterwards = "a source was destroyed" (recovery signal) |
| `cited` | `BOOLEAN NOT NULL` | cited vs offered-only |
| UNIQUE | `(message_id, media_file_id)` | |

Indexes, each named by its query: `ix_chat_message_source_file (media_file_id) WHERE media_file_id IS NOT NULL`
(purge lookup); `ix_chat_message_source_message (message_id)` (cascade and read-time join);
`ix_chat_message_source_orphan (message_id) WHERE media_file_id IS NULL` (sweep).

New columns on `chat_message`: `source_state VARCHAR(16) NULL` with CHECK `IN ('source_deleted','withdrawn')`, and
`source_state_at TIMESTAMPTZ NULL`. NULL = normal.

**Write path.** `chat/persistence.py` (`ChatMessage(` at `:192`): after the assistant row is flushed, insert one
`chat_message_source` row per distinct file in the **offered** evidence (the ids `format_excerpts` returned, plus
digest evidence), `cited` true for the ones in `extract_used_citations`. One multi-row `INSERT ... ON CONFLICT DO
NOTHING`, in a new repository module `services/chat/message_source_queries.py` (SQL only there). File ids come from the
resolver's already-authorized set, so no extra permission query.

**Destroy path.** New `services/chat/derived_message_policy.py` (no FastAPI import):
`apply_on_destroy(db, file_ids: list[int], *, trigger: DestroyTrigger) -> DerivedMessageResult`, called by
`purge_media_file` **before** `db.delete(file)` in the same transaction (`file_cleanup_service.py:~551-553`). Trigger
`ERASURE` -> withdraw; otherwise read `chat.deleted_source_policy`. One `UPDATE chat_message SET ... FROM
chat_message_source WHERE media_file_id = ANY(:ids)` (no query per message). `purge_media_file` gains a keyword-only
`trigger` parameter; `gdpr_erasure_steps.py:150` passes `ERASURE`, every other caller the default. The batched paths
call it per batch, mirroring `scrub_deferred_citations`.

**Recovery.** `chat.retention_sweep` additionally marks messages that have an orphan source row
(`media_file_id IS NULL`) and `source_state IS NULL`, using the default policy. Idempotent, set-based, beside
`scrub_orphaned_citations`.

**Read path.** `api/endpoints/chat/messages.py` `list_messages` and `api/endpoints/chat/export.py`: a message with
`source_state = 'withdrawn'` is returned with `content = ""`, `reasoning_content = null`, `source_state` set; the
frontend renders the tombstone from i18n (never store English text in the row). Quarantine (C3): extend
`citation_takedown.drop_quarantined_citations_bulk`'s single query to also return which message ids have a quarantined
**source** (join `chat_message_source` to `file_availability.unavailable_among`), and render those as withdrawn at read
time only.

**Scope (C5).** `context_resolver.resolve_scope_file_uuids`: when the scope has explicit picks, no collections, tags or
speakers, and `diagnostics["files_dropped"] == len(scope.file_uuids)` because the rows **do not exist** (distinguish
"destroyed" from "not completed" or "no permission" by an `exists` check in the same query), raise a new
`ChatScopeUnavailableError(DomainError)` mapped to 409 with `detail.code = "chat_scope_unavailable"`. The conversation
GET (`ChatConversation` response schema) gains `scope_unavailable: bool` computed in one query for a page of
conversations (no per-row query) so the banner shows before the user types.

**Erasure receipt.** `services/erasure_receipt/stores_pg.py` gains an entry for `chat_message_source` (CASCADE with
the message, SET NULL from the file) and the receipt counts withdrawn messages in `DerivedMessageResult`.

### 2.4 Migration

`v4NN_add_chat_message_source` (re-derive the head; coordinate with #1393's revision). Docstring first, idempotent
guards, `SET LOCAL lock_timeout = '30s'`. Upgrade: create the table and indexes, add the two columns and the CHECK,
then backfill from citations: `INSERT INTO chat_message_source (message_id, media_file_id, cited) SELECT m.id, f.id,
true FROM chat_message m CROSS JOIN LATERAL jsonb_array_elements(m.citations) c JOIN media_file f ON f.uuid =
(c.value->>'file_uuid')::uuid WHERE jsonb_typeof(m.citations) = 'array' ON CONFLICT DO NOTHING` (guard the cast with
the same UUID regex `scrub_orphaned_citations` uses). If `chat_message` is large on a real install, batch the backfill
by `id` ranges inside the migration (read `backend/alembic/CLAUDE.md` for the data-migration rule before choosing).
Downgrade drops the table and columns (no data loss beyond provenance). Detection arm and `_MODERN_CHAIN` entry as in
`backend/app/db/CLAUDE.md`. Add the table to `test_user_deletion_fk_coverage.py` dispositions.

### 2.5 API / contract

- `ChatMessageResponse` (`schemas/chat.py`): add `source_state: Literal["source_deleted","withdrawn"] | None`.
- Conversation response: add `scope_unavailable: bool`.
- New error code `chat_scope_unavailable` (409) on the send-message route.
- Admin chat settings schema: add `deleted_source_policy`.
- Regenerate `backend/openapi.json` (`scripts/generate-openapi.py --write`) and `npm run generate:api-types` in the
  same commit (`api-types-current` push hook).

### 2.6 Frontend and i18n

- `ChatMessage.svelte`: `source_deleted` -> a muted note under the answer; `withdrawn` -> tombstone body, no
  markdown, no copy button. `ChatThread.svelte` / `ChatContextBar.svelte`: the `scope_unavailable` banner with two
  actions; `ChatComposer.svelte` disabled while it shows. Admin chat settings: a select for `deleted_source_policy`.
- Keys in all 12 locales (`ar de en es fr it ja ko nl pt ru zh`): `chat.message.sourceDeleted`,
  `chat.message.withdrawn`, `chat.scopeUnavailable.title`, `.description`, `.chooseRecordings`, `.searchAll`,
  `settings.chat.deletedSourcePolicy.label`, `.mark`, `.withdraw`, `.help`. Light/dark parity, RTL for `ar`.

### 2.7 Tests (watch each fail first)

Light (lane): `tests/unit/test_derived_message_policy.py` (trigger x setting -> action table; erasure cannot be
weakened); `tests/unit/test_chat_source_persistence.py` (offered vs cited flags from a fake evidence set; red until the
insert exists); static half of the migration consistency test; vitest for `ChatMessage` (tombstone and note),
banner, settings select.

Wave: `tests/api/test_chat_deleted_source_policy.py`: (a) a message that cited file F, F deleted and purged ->
`source_state == "source_deleted"`, content intact; (b) the same through GDPR erasure -> content empty, `withdrawn`,
export shows the tombstone; (c) **offered-but-not-cited** F -> also marked (red today: nothing links it); (d) another
user's conversation over a shared F is handled too; (e) quarantine hides, un-quarantine restores (no rewrite); (f)
crash recovery: delete the file row with the hook bypassed, run the sweep, message marked. `tests/api/
test_chat_scope_unavailable.py`: scope of only destroyed files -> 409 `chat_scope_unavailable` (red today: 200 with an
empty answer); scope of a not-yet-completed file -> unchanged behaviour; scope with a destroyed file plus a collection ->
unchanged. Query-plan test for the three new queries (no seq scan on `chat_message` or `chat_message_source`). Extend
`test_purge_batch_citation_scrub.py` so the batch path calls the policy once per batch. Mutation proof: drop the
`trigger` pass-through in `gdpr_erasure_steps` -> (b) goes red.

### 2.8 Lanes

| Lane | Worktree / branch | Content | Depends on |
|---|---|---|---|
| **L1213-API** | `.claude/worktrees/1213-chat-derived`, `feat/1213-chat-derived-sources` | migration, model, queries, persistence insert, policy module, purge hook, sweep, read path, scope 409, schemas, OpenAPI, erasure receipt, backend tests, `backend/app/services/chat/CLAUDE.md` note (replace the "deliberately NOT touched" paragraph's rationale with a pointer to the policy) | owner answers C1-C7 |
| **L1213-UI** | `.claude/worktrees/1213-chat-derived-ui`, branch from L1213-API after its schema commit | components, settings select, 12 locales, vitest; docs-site chat page section "When a recording is deleted" | L1213-API schema commit |

Sonnet, medium for both; opus review of the policy module and purge hook (data-destruction path).

## 3. #1196 redaction does not apply to audio or video

### 3.1 Facts

- Redaction is detect-once, mask-at-read over cached spans (`backend/app/services/redaction/CLAUDE.md`). A
  `RedactionSpan` carries `word_start` / `word_end` indexes into `segment.words` (`spans.py:31-41`), and words carry
  start/end times, so every span maps to a time range. Toxicity is segment-level (no word span): it maps to the whole
  segment's time range.
- The reader's policy is `EffectiveRedactionConfig` (`core/redaction_config.py:16-52`): `enabled_categories`,
  `locked_categories` (admin-forced, never revealed), `reveal_categories(requested, is_owner)`, `export_redacted`,
  `export_locked`.
- **A policy-keyed derived media artifact already exists**: burned-in subtitle videos are cached under the `derived/`
  prefix with the key naming the policy they were rendered under (`video_processing_service.generate_cache_key`,
  `:168`, `redaction_fingerprint` required; `export_policy.export_policy_fingerprint`, `:92`), are listed and removed on
  delete (`_masked_video_cache_keys`, `:304`; `clear_derived_cache`), and expire through a MinIO lifecycle rule. Audio
  masking should reuse this pattern, not invent a second cache.
- Media surfaces that expose audio: `GET /files/{uuid}/stream-url` (`files/single_file.py:177`, video and audio,
  presigned), `GET /files/{uuid}/download-stream` (`files/media_delivery.py:339`), the burned-in video export, speaker
  `GET /speakers/{uuid}/media-preview` (`speaker_clusters.py:219`), the bulk export ZIP (`files/subtitles.py:443`), and
  playback renditions (`services/playback_rendition.py`). Re-derive the list with
  `rg -n '@router.get\(".*(stream|download|preview|clip|audio)' backend/app/api/endpoints` before starting.
- The outside comment on #1196 (unsolicited static-analysis pitch, unrelated to the issue) is noise; the triage already
  says to ignore it. Do not engage with it from a lane.

### 3.2 Owner decisions

| # | Question | Recommendation |
|---|---|---|
| R1 | Phase 1 honest labelling: ship now? | **Yes, v0.8.0.** |
| R2 | Phase 2 audio masking: in scope at all, and when? | In scope, **v0.9.0**, after the Rust ASR's word timestamps are the source of truth (section 6.3). **[Cross-plan note 2026-12-04, optimization plan rev 2]** Owner ruled **v0.8.0**, rendered by the engine (`Media.Redact`) after the engine's word timestamps land (Wave 3). R3–R8 below are adopted unchanged by optimization plan §7. |
| R3 | Who gets masked audio? | Exactly the readers whose **text** is masked for the categories that have spans in this file, on the same resolution as the transcript read. Opt-in: a new user preference `redaction.mask_audio` (UserSetting) and admin floor `redaction.force_mask_audio` (SystemSettings), both default off. Masking audio has a CPU cost and changes what people hear; it should not switch on silently for every deployment that already redacts text. |
| R4 | Mute or tone? | Both, as a style: `mute` (default) and `tone` (1 kHz beep). Mute is less jarring and leaks nothing extra. |
| R5 | Original retrievable by whom? | The owner may reveal **non-locked** categories (`reveal_categories(requested=True, is_owner=True)`), audited as today through `reveal_audit.audit_unredacted_reveal`. Locked categories never reveal. `export_locked` forces the masked rendition for every download, owner included. |
| R6 | Padding around each span | 150 ms before and after, merged when gaps are under 300 ms (word timestamps have a measured ~40 ms median start error and a long tail, `v080_backend_hot_path_audit.md:532`). A constant in `core/redaction_defaults.py`, not a setting. |
| R7 | Video picture (burned-in text, faces) | **Out of scope**, recorded as a decision. Different detectors (OCR, face detection), different cost class. A masked **video** is the original picture stream copied plus masked audio. |
| R8 | Speaker preview clips (`media-preview`) | Mask them under the same rule; they are short, so render inline per request instead of caching. |

### 3.3 Phase 1 design: honest labelling (no backend change)

- `ContentRedactionSettings.svelte` and `RedactionPolicySettings.svelte`: a short info line "Redaction applies to the
  transcript text, summaries, search snippets and text exports. The audio and video are not changed." The style
  option `settings.contentRedaction.styleOption.blur` ("Blur (hover to reveal)", `en.json:4185`) becomes "Blur text
  (hover to reveal)".
- Player (`components/player/MediaPlayer.svelte`, or `PlayerSurface.svelte` where the existing notices live; read
  `components/player/CLAUDE.md` first): when the file view shows redacted text (`RedactionControls.svelte` already
  knows) show a small persistent notice "Audio is not redacted".
- Docs: `docs-site/docs/features/content-redaction.md` gains "What redaction does not cover" (audio, video, original
  download).
- Keys, all 12 locales: `settings.contentRedaction.scopeNote`, `settings.contentRedaction.styleOption.blur` (changed
  value in every locale), `player.redaction.audioNotRedacted`. Tests: vitest that the notice renders only when
  redaction is active for the file; `npm run check:i18n`.

### 3.4 Phase 2 design: masked audio rendition

- **Library choice.** ffmpeg is already the media tool (`playback_rendition.build_encode_command`, subprocess, timeout
  scaled by duration). The documented ffmpeg mechanisms are the `volume` filter with timeline editing (`enable=`
  expression) and, for many intervals, `asendcmd` driving the `volume` filter's `volume` command from a commands file
  (ffmpeg-filters: "Timeline editing", "volume", "sendcmd, asendcmd"); the tone style mixes a `sine` source gated by
  the same intervals through `amix`. A commands file avoids an unbounded filter expression on a long recording with
  hundreds of spans. No Python audio library is needed (pydub would decode the whole file into memory, which #1073 is
  removing elsewhere). Custom code is limited to: spans -> padded, merged intervals (pure function), and command-file
  generation.
- New `backend/app/services/redaction/audio_mask.py` (pure; no I/O): `intervals_for(segments, cfg, *, revealed) ->
  list[tuple[float, float]]` using `map_char_span_to_words` / segment bounds, applying `cfg.enabled_categories -
  revealed` exactly as `apply_redactions` does (one rule, imported, not copied); `asendcmd_script(intervals) -> str`.
- New `backend/app/services/redaction/audio_mask_render.py`: `render_masked_audio(source_object, intervals, style,
  audio_stream_index) -> object_name`, ffmpeg to AAC/M4A like the playback rendition; for a playable video, `-map
  0:v -c:v copy` plus the masked audio track, to MP4.
- Cache: key `derived/{file_id}_{base}_amask_{fingerprint}.m4a|.mp4`, where the fingerprint extends
  `export_policy_fingerprint` with the revealed set, style and `REDACTION_MODEL_VERSION` plus a hash of the file's span
  set (a segment edit re-detects and must invalidate). `_masked_video_cache_keys` regex widened so delete and erasure
  remove these too; extend `test_cache_management.py`.
- Task: `redaction.render_masked_media` on the existing `redaction` queue (CPU), dispatched on first request; the
  request answers 202 with `Retry-After` while it renders (same shape as the captions 409 while a scan is pending).
- Delivery: `stream-url` and `download-stream` resolve the reader's config once; if `mask_audio` applies and the
  file has spans in a masked category, serve the masked object; `playback` gains the value `"redacted"`. Withhold
  (409, `export_masking_is_pending`) while the scan is incomplete, as text exports do.
- Settings: `redaction.mask_audio`, `redaction.audio_mask_style` (user), `redaction.force_mask_audio` (admin floor),
  coded defaults in `core/redaction_defaults.py`; unioned in `config._apply_tenant_floor` like the other floors.
  No env var, no migration (key-value settings).
- Frontend: two controls in `ContentRedactionSettings.svelte`, one in `RedactionPolicySettings.svelte`; player shows
  "Audio redacted" when `playback == "redacted"` (replaces the phase 1 notice). 12 locales.

Tests (phase 2), red first: unit `test_audio_mask_intervals.py` (span -> padded merged ranges; toxicity -> segment
range; revealed categories excluded; locked never excluded); unit `test_audio_mask_script.py`; wave
`tests/redaction/test_audio_mask_render.py` (render a generated tone file with a known span, decode the output with
ffmpeg `astats` over the interval: RMS below -60 dB inside, unchanged outside; red before the render exists);
wave API `test_media_delivery_redacted.py` (reader with masking gets `playback == "redacted"`, owner reveal gets the
original and an audit event, `export_locked` forces masked download, pending scan -> 409); delete removes the cached
object.

### 3.5 Lanes

| Lane | Worktree / branch | Content | Depends on |
|---|---|---|---|
| **L1196-P1** | `.claude/worktrees/1196-text-only-label`, `feat/1196-redaction-scope-label` | Phase 1 (frontend, i18n, docs) | R1 |
| ~~**L1196-P2-API**~~ | — | **[Cross-plan note 2026-12-04, optimization plan rev 2]** Superseded by optimization plan lane **L3-A** | — |
| ~~**L1196-P2-UI**~~ | — | **[Cross-plan note 2026-12-04, optimization plan rev 2]** Superseded by L3-A (UI in the same lane) | — |

Sonnet, medium. Phase 2 wave needs no GPU (ffmpeg on CPU).

## 4. #468 CLA and gating contributions

### 4.1 State (verified today)

Done: packaging metadata (`pyproject.toml:11`, `backend/pyproject.toml:18`, `frontend/package.json:5-6`,
`docs-site/package.json:5`); `LICENSE` and `NOTICE` in `release-manifest.txt:172,180`; a first-party line in
`NOTICE:7`; the AGPL section 13 source offer in the About dialog (`AboutModal.svelte:53`, tested by
`AboutModal.legal.test.ts`, issue #862); the "contributions paused" notice in `docs/CONTRIBUTING.md:5`,
`docs-site/docs/developer-guide/contributing.md:7-9` and `.github/PULL_REQUEST_TEMPLATE.md:3` (`5c035a936`); the
`CONTRIBUTORS.md` promise replaced by "credited through the GitHub contributors graph" (`docs/CONTRIBUTING.md:492-493`).
**Decided on the issue (owner comment): CLA, not DCO; DCO rejected with a recorded reason. Do not reopen it.**

Remaining: agreement text (legal, critical path), bot install, the required check and admin enforcement, CONTRIBUTING
text that replaces the pause notice, verification by fork PR, and outreach to pre-CLA contributors. `git shortlog -sn
--all --no-merges` now shows **six** external authors (Vitali Filon 13, Forrest Satterfield 12, jc230285 3, Ian
Morrish 1, Marco Pambianchi 1 via #941, bedubbu 1), one more than the issue's last count.

### 4.2 Tool options (documentation read 2026-12-04)

| Tool | Facts | Fit |
|---|---|---|
| **cla-assistant.io** (SAP, hosted; <https://github.com/cla-assistant/cla-assistant>) | CLA text lives in a GitHub Gist; signatures stored by SAP in Azure Cosmos DB (EU); custom "metadata" fields let a signer say whether they sign for themselves or an employer (the corporate case); CSV export; sets a PR status. | What the issue names. Third party in the merge path and holding contributor names/emails off-host. |
| **CLA Assistant Lite** (`contributor-assistant/github-action`) | Signatures in a JSON file in the repo or a remote repo; `pull_request_target` + `issue_comment` triggers; `allowlist` for bots. **Archived 2026-03-23, no longer maintained.** | Rejected: an unmaintained action that runs on `pull_request_target` with write tokens is a supply-chain risk. |
| **EasyCLA** (Linux Foundation) | ICLA/CCLA with corporate managers, DocuSign. | Built for LF-hosted projects; heavyweight. |

The issue's comment says a complete setup procedure for the bot already exists outside the repo; **execute that
document** (ask the maintainer for it) rather than re-deriving the steps.

### 4.3 Owner decisions

| # | Question | Recommendation |
|---|---|---|
| L1 | Agreement text: Apache-style ICLA + CCLA (license grant with right to relicense), or assignment? Drafted by counsel. | Owner/counsel. Blocks everything below. |
| L2 | Bot | cla-assistant.io, scoped to this repository (and the Rust service repository, L5), using the metadata form for the employer case. Lite is archived. |
| L3 | Holder line (J2 on the issue) | `Attevon LLC and the OpenTranscribe contributors` in `NOTICE:7`. |
| L4 | Pre-CLA contributors (6 people) | Invite each to sign once live; record in the issue who did. Merged history stays AGPL-only for non-signers; say so. Separate issue (labels + Roadmap project per `.github/CLAUDE.md`). |
| L5 | Same CLA for `attevon-llc/diar-native` and the new Rust media service repo? | **Yes**, same bot config, same text: core v0.8.0 code will live there, and a CLA on one repo only covers half the product. **[Cross-plan note 2026-12-04, optimization plan rev 2]** No separate engine repo exists (D1: `engine/` in this repo); diar-native is being archived, so L5 reduces to this repository. |
| L6 | `enforce_admins` | On (the issue asks for no exemptions). |

### 4.4 Repo-side changes (one lane, after L1 + L2)

- `docs/CONTRIBUTING.md`: replace the pause notice (`:5`) with "Contributor License Agreement" at the top of the PR
  process (`## 📋 Pull Request Process`), linking the CLA Gist and explaining the bot comment; keep "issues and
  discussions welcome".
- `docs-site/docs/developer-guide/contributing.md`: replace the `:::note` (`:7-9`) with a short section **linking**
  the canonical one (J3: no duplicated text).
- `.github/PULL_REQUEST_TEMPLATE.md:3`: replace the notice with one checkbox "I have signed the CLA (the bot will ask)".
- `NOTICE:7`: holder line per L3; extend `backend/tests/unit/test_notice_attribution.py` with
  `test_notice_asserts_first_party_copyright` asserting the exact holder string (red against today's `NOTICE`).
- New `backend/tests/unit/test_contributing_cla_consistency.py`: the three documents either all carry the pause notice
  or all carry the CLA section, never a mix (red against a half-applied edit). This is the guard for the drift the issue
  thread warns about.
- No workflow file: cla-assistant.io is an app, not an Action.

### 4.5 Owner-only steps and verification (no agent performs these)

Install the app on the chosen repos; read the exact context string from a real run (`gh api
repos/attevon-llc/OpenTranscribe/commits/<sha>/status --jq '.statuses[].context'`), add it to `master` required checks,
enable `enforce_admins` (separate sub-resource); verify from a **fork** of a throwaway account that the merge button is
disabled until signed, then as an admin. Paste the contexts list and the `enforce_admins` value into #468 as closing
evidence. `dependabot[bot]` goes on the bot's allowlist with a written reason.

### 4.6 Lane

| Lane | Worktree / branch | Content | Depends on |
|---|---|---|---|
| **L468-DOCS** | `.claude/worktrees/468-cla-docs`, `docs/468-cla-contributing` | section 4.4 | L1, L2, L3 answered and the Gist URL known |

Haiku or sonnet, low. Docs plus two light unit tests.

## 5. Standing code standards: which apply and how each is checked

| Standard | #1393 | #1213 | #1196 | #468 | Check |
|---|---|---|---|---|---|
| Integer keys inside, UUIDs outside | `service_token.id` bigint, wire `uuid` | `chat_message_source` int FKs only, nothing on the wire | object keys use `file_id` inside storage, wire uses file UUID | n/a | review; schemas carry no `id`; route sweep fills UUID params |
| SQL only in the repository layer | `service_token_queries.py` | `message_source_queries.py`; the backfill lives in the migration | no new SQL | n/a | `orm_call_in_api` guard; review |
| No query per row | grouped account summaries | one UPDATE per purge batch; `scope_unavailable` for a page in one query | one span read per render | n/a | query-plan tests; review |
| Cursor paging, never OFFSET | keyset on `uuid DESC` | no new list route | no new list route | n/a | API paging test |
| Index + plan test per query | WIP section 6 | section 2.3 indexes | none new | n/a | `test_*_query_plans.py` in the wave |
| Thin handlers, services without FastAPI | admin routes call one service function | policy module has no FastAPI import | render service and task, handler only resolves and redirects | n/a | `rg fastapi <service file>` empty; review |
| Long work to a queue, bounded | per-token rate and concurrency 429 | in-transaction UPDATE, sweep bounded | render on `redaction` queue, 202 + `Retry-After`, ffmpeg timeout | n/a | API tests |
| Contract from code, frontend types from contract | regen in the route commit | regen | regen (`playback` enum value) | n/a | `generate-openapi.py --check`, `api-types-current` hook |
| i18n in 12 locales | WIP section 14 | section 2.6 | sections 3.3, 3.4 | n/a | `i18n-parity` hook, `npm run check:i18n`, `accents.test.ts` |
| Tests that fail if the code were wrong | mutation proofs WIP 17.3 | red cases (c), 409 scope, mutation on `trigger` | RMS-in-interval assertion, red first | NOTICE and consistency tests red first | wave; `scripts/audit-tests.py backend/tests` |
| Docs and libraries first | RFC 6750/6749, FastAPI scopes, NIST, slowapi | GDPR Art. 17 | ffmpeg `volume`/`asendcmd`/`sine`/`amix`, existing derived cache | cla-assistant docs | review question per lane |
| Svelte / frontend (**[Cross-plan note 2026-12-04, optimization plan rev 2]**) | n/a | n/a | L1196-P1 (and L3-A in the optimization plan) | n/a | `npm run check`, `npm run build`, vitest; the page opened in a browser (`DISPLAY=:11`) in light and dark mode before the lane reports done |
| Gates never skipped | hooks on every commit; lanes run `scripts/safe-precommit.sh run --files <touched>`; the wave runs `--all-files` and `--hook-stage pre-push` | same | same | same | |

## 6. Interfaces with the Rust pipeline

The v0.8.0 core (planned separately) is a Rust GPU service for ingest, decode, ASR with word timestamps, diarization,
post-processing, live transcription and live speaker ID; Python keeps API, DB, auth, search and LLM
(`v080_backend_hot_path_audit.md` section 6; today's sidecar contract is plain internal HTTP with **no auth**,
`transcription/diarizer_native.py:174-188`, and audio passed by path on a read-only scratch mount).

### 6.1 #1393 needs from / gives to the pipeline

- **Gives:** the external credential. An STT-API client (batch) authenticates with `Authorization: Bearer otst_...`
  at the **Python** API (`/files/prepare`, `POST /files`, poll, `/segments`, `/captions`), which then dispatches to the
  Rust service as it does for a person. Python stays the only place an `otst_` token is verified (one resolver, one
  revocation check, one audit trail).
- **Does not give:** the internal hop. Rust-to-Python callbacks (progress, results) and Python-to-Rust job calls must
  **not** use a service token: a service token is one owner's identity, while the Rust service works for every user.
  Recommendation for the pipeline plan: keep the hop on the internal compose network only (no published port, as the
  diar-native sidecar today) and, if a credential is wanted, a deployment-generated shared secret or mTLS from the
  existing PKI overlay. That is the pipeline plan's decision; #1393 only asserts no internal route declares a
  service-token scope (section 1.3 item 4).
- **Must wait for the pipeline contract:** live transcription for external clients. If live audio goes **directly to
  the Rust service** (lower latency), the standard pattern is a ticket: the client calls a Python route with its
  `otst_` token and scope `media:stream`; Python mints a short-lived (about 60 s), single-use, audience-restricted signed
  ticket (`aud = rust-live`, `sub` = service account uuid, `scope`, `jti`), and the Rust WebSocket handshake verifies the
  ticket's signature offline. Revocation then lags by at most the ticket lifetime for **new** sessions, and Python can
  push a revoke to Rust for open ones. If live audio terminates in Python and is relayed, no ticket is needed. Scope
  names `media:stream` / `media:live-read` are reserved in docs only until the transport is chosen.
  **[Cross-plan note 2026-12-04, optimization plan rev 2]** Transport chosen: browser → engine WebSocket with an API-minted ticket, specified and owned by optimization
  plan lane L4-A (Ed25519, `aud=ot-engine-live`, `exp ≤ 60 s`, single-use `jti`). In v0.8.0 service tokens are
  refused on the live route; `media:stream` stays reserved. The per-owner priority field is the contract's
  `fairness_key` (optimization plan §3.5, §4.2).
- **Fairness:** the per-token concurrency cap counts `media_file` rows in flight. If the Rust service gets its own
  admission queue, it must keep honouring `transcription_fairness` priorities so service accounts cannot starve people
  (issue acceptance: "cannot starve interactive users of the GPU"). Needed from the pipeline contract: a per-owner
  priority field on the job.

### 6.2 #1213 needs from / gives to the pipeline

- Chat is Python-only; no direct interface.
- **Needs:** the Rust service must hold **no per-file data beyond a job's lifetime** (scratch audio, embeddings,
  caches), or expose an erase call that `purge_media_file` invokes and that reports failure (so an erasure with a
  surviving copy audits as PARTIAL, as storage failures do today). This applies to every erasure, not only chat, and
  must be in the pipeline contract before the Rust service caches anything.
  **[Cross-plan note 2026-12-04, optimization plan rev 2]** Done: `Jobs.Forget(file_ref)` called from `purge_media_file`, failure reported as PARTIAL, and live
  multipart objects listed in the receipt (optimization plan §4.1, lanes L1-B, L2-F, L4-E).

### 6.3 #1196 needs from / gives to the pipeline

- **Needs:** word timestamps with stable per-segment word indexes in the result (`raw_segments[].words[{word, start,
  end, probability}]`, today's `RawInferenceResult`). Redaction spans address `segment.words` by index; if the Rust ASR
  changes word tokenization, existing cached spans must be re-detected (bump `REDACTION_MODEL_VERSION` in the same
  release). Audio masking quality depends directly on word-timing accuracy, which is why phase 2 should follow the
  Rust ASR's word-timing parity result (#880 scorer, #776).
- **Gives (later, optional):** the mask render is a self-contained post-processing step (`media object + intervals +
  style -> masked object`). It runs on CPU with ffmpeg in Python first. It can move into the Rust service as a
  post-processing stage only if the pipeline already decodes the file and detection results are available to it;
  detection (Presidio, GLiNER, toxicity) stays in Python, so in v0.8.0 the Rust service cannot mask during its own pass.
  Keep the function signature in section 3.4 so moving it later is a transport change, not a redesign.
  **[Cross-plan note 2026-12-04, optimization plan rev 2]** Owner ruled the render into the engine in v0.8.0: Python computes the intervals with this signature
  (`audio_mask.py`), the engine's `Media.Redact` renders (optimization plan §7).
- **Live:** live captions are text; masking live text is the existing read-time masker applied to live segments
  (Python). Live audio is not recorded for playback by the live path as far as the pipeline plan says today; if it
  is, the same phase 2 render applies after the session ends.

### 6.4 #468 needs from / gives to the pipeline

- The Rust service is core product code: its repository needs the **same CLA bot and text** (L5) before it accepts an
  outside contribution. **[Cross-plan note 2026-12-04, optimization plan rev 2]** D1 ruled: the engine lives in this repository at `engine/`, so this repo's CLA
  covers it; diar-native is archived after optimization lane L3-E. The `cargo-deny`/`cargo-about`/NOTICE work below is
  in optimization lane L1-A's acceptance.
- Its crates need a licence gate and attribution: `cargo-deny` (`deny.toml`, `[licenses]` allow-list, run in that
  repo's CI) and `cargo-about` to generate third-party attributions for the binary, the Rust equivalent of
  `security-reports/license-compliance/` and `test_license_report_covers_pins.py`. New third-party models or crates the
  service ships must land in `NOTICE` (gated by `test_notice_attribution.py`). This belongs to the pipeline plan's repo
  setup; listed here so it is not missed.

## 7. Sequencing summary

```
now (no owner answer needed):  L1393-API (steps 1-6, 9)  ->  L1393-UI (7, 8)
                               L1196-P1
after owner answers:           L1213-API -> L1213-UI          (C1-C7; recommended v0.9.0)
                               L468-DOCS                       (L1-L3 + Gist URL)
after Rust ASR word timing:    L1196-P2-API -> L1196-P2-UI     (R2-R8; recommended v0.9.0)
```

Migration revisions: L1393-API and L1213-API each add one; re-derive the head at start and before merge, the second to
merge renumbers. No lane in this plan needs a GPU, a database or the stack; every DB, API, integration and E2E test
listed is a wave item for the coordinator. Close each lane with the cleanup pass (remove its worktree after merge,
`git worktree prune`, no merged branches left).
