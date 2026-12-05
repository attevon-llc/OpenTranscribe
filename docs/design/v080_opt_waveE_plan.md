# v0.8.0 optimization, Wave E: the speaker-embedding cutover (v3/v4 → one community-1 index)

- **Date:** 2026-12-05 (revision 1).
- **Parent plan:** `docs/design/v080_optimization_plan.md` (§5 is the cutover design, §9 "Wave E"
  lists the lanes, §8.2 defines gate GE, §11 holds the rulings, and §14.1 sets the shared-file
  order). Lane IDs, gates and decisions D1–D21 are defined there. This file is to Wave E what
  `v080_opt_wave0_baseline_and_gates_plan.md` is to Wave 0.
- **Status:** executable briefs. A fresh agent should need only its own lane section, §0, §1
  and the files the section names. §1 fixes every interface that two lanes share, so the lanes
  can run in parallel.
- **Owner rulings this wave executes (binding):**
  1. v3 and v4 voiceprints are removed completely. There is **no rollback**, and #659 is obsolete.
  2. Only pyannote community-1 embeddings are used, from avencera's pinned exports (D2), computed
     by `ot-engine` `Embed`.
  3. The migration is polite, resumable and throttled. It keeps all data and re-embeds from stored
     segment timestamps. It never re-transcribes.
  4. Speakers are re-matched so that user names survive. Ambiguous cases and missing-media cases
     are flagged for review and **never auto-relabelled**.
  5. The UI and the admin progress page ship in 12 locales.
  6. Afterwards, every v3/v4 task, index, setting, UI element and test is deleted.
  7. There is one speaker index.
- **Gate:** GE, the voiceprint upgrade rehearsal (§14).
- **Wave E runs alongside Waves 2–3.** It cannot start before Wave 1's `Embed` exists (L1-E), the
  engine is deployed (L1-F) and the Python engine client exists (L2-F, client part). LE-E, the
  last lane, also waits for L3-D1.

## 0. Rules for every Wave E lane

1. **Worktree and branch.** Create the worktree with
   `git worktree add .claude/worktrees/<lane> -b v080/<lane>-<slug> release/v0.8.0`. Remove it
   (`git worktree remove`, then `git worktree prune`) in the same step that merges it. Wave E has
   no Rust lanes: it calls the engine and does not build it.
2. **Light checks only.**
   - Run unit and contract tests for the touched code, and **watch each new test fail first**.
   - Run hooks on the touched files with `scripts/safe-precommit.sh run --files <paths>`, and run
     `scripts/lane-check.sh` once before reporting.
   - **No stack, OpenSearch, engine, GPU, compose, integration or e2e runs in a lane.** Each brief
     lists what is "pending wave".
   - DB query-plan tests run against the throwaway Postgres:
     `scripts/run-backend-tests.sh --throwaway-db <pytest args>` (it migrates the worktree's own
     alembic chain and removes the database on exit). That is a lane-local Postgres, not the
     stack.
3. **Docs before code.** Each brief lists the pages to read. Cite them in a `Docs:` trailer in the
   commit body. Custom code is justified against the library or existing helper it does not use.
4. **Commits.** One commit per concern. Use conventional commits with ONE scope:
   `feat(voiceprint): …`, `feat(search): …`, `feat(frontend): …`, `chore(cleanup): …`. Never
   use `--no-verify`. A lane adding untracked files runs `git add` first and commits with an
   explicit pathspec (root `CLAUDE.md`, concurrent-writers note).
5. **Alembic.** One migration lane merges at a time. Derive the head with
   `python3 scripts/release-tests/lib/alembic-head.py backend` at the start of the lane **and
   again at merge**, because the coordinator re-chains `down_revision` at merge (§14.1 of the
   master plan). Every revision follows `backend/app/db/CLAUDE.md` "Adding a schema change"
   (5 steps, including the detection arm) and `backend/alembic/CLAUDE.md` (idempotent SQL, a
   docstring explaining why, and a consistency test modelled on `test_v472_migration_consistency.py`).
6. **The repo traps this wave touches.** Each brief repeats the ones that apply to it.
   - **Cosine space, both directions** (`backend/app/utils/cosine_space.py`).
     - A kNN `_score` read goes through `raw_cosine_from_opensearch_score`.
     - A threshold sent into OpenSearch (`min_score`) goes through
       `opensearch_score_from_raw_cosine`.
     - A cosine computed locally from two unit vectors (`numpy.dot`) is already raw. Never
       "convert" it.
     - Every number stored or shown (review `confidence`, `quality`, thresholds) is **raw
       cosine**, and the column comment says so.
     - `tests/unit/test_cosine_conversion_discipline.py` and
       `test_speaker_threshold_cosine_space.py` must stay green.
   - **Session lifetime** (`backend/app/tasks/CLAUDE.md`). Every task step has three phases:
     1. a short read session that returns plain data;
     2. the engine `Embed` call and the OpenSearch reads and writes, with **no session open**;
     3. a short write session.

     Never pass `db` into a function that calls the engine or OpenSearch. The gate is
     `scripts/audit-session-lifetime.py`, plus a `tests/unit/test_voiceprint_upgrade_session_lifetime.py`
     written on the `_session_lifetime_trackers.py` pattern.
   - **Fan-out payloads.** A dispatched message carries ids only (`run_id`, a lease token, at most
     one `media_file_id` or `speaker_id`), never a collection built outside the dispatch loop.
     `tests/unit/test_fanout_dispatch_payload_guard.py` polices this.
   - **Post-processing status.** The upgrade is an **admin batch, not a per-file post-processing
     step**, so it never reports through `services/post_processing_status.py`. If it did, every
     migrated file would light up a notification card. Existing per-file voiceprint stages keep
     their `@tracks_post_processing` decorators. A stage that now does nothing returns `skipped`,
     not `success`.
   - **WebSocket.** Upgrade progress is an aggregate with no file identity. It goes through the
     allowlist in `tests/unit/test_ws_event_quarantine_discipline.py` with a written reason, the
     same as the existing admin-migration counters. No event names a file.
   - **Speaker writes.** A removal or a move goes through `services/speaker_cleanup.py` only. An
     identity change goes through the helpers in `utils/speaker_identity_source.py` only, and the
     AST gate `test_speaker_identity_source_discipline.py` must stay green. A label is never
     written by a machine path.
   - **Privacy.** Every speaker-plane write already calls `assert_voiceprint_write_allowed`.
     Averages exclude `policy.declined_file_ids`. An erased voiceprint is never re-created (§1.6).
7. **GPU and process rules (root `CLAUDE.md`).** Nothing kills a process. GPU 0 is never named. The
   rehearsal (§9) runs on GPU 1, and on GPU 2 only if `nvidia-smi` shows it idle. Worker stops go
   through `./opentr.sh`.
8. **Where outputs go.**
   - Scratch goes in `<worktree>/.claude/tmp/` and is deleted at lane end.
   - Rehearsal summaries are committed under `docs/benchmark-results/v080/waveE/` (< 2 MB).
   - Raw rehearsal outputs go to the main checkout's git-ignored
     `benchmark/results/v080/waveE/`, with a committed `sha256` manifest.

## 1. Interfaces fixed here (shared by two or more lanes)

### 1.1 Index and alias timeline (one rule for every lane)

| Moment | `speakers` alias → | Legacy `speakers_v3` / `_v4` / `_v3_backup` | Writes go to | Matching sees |
|---|---|---|---|---|
| Fresh v0.8.0 install | `speakers_v5` | never created | the alias (→ v5) | v5 |
| First v0.8.0 boot on a v0.7.x install (bootstrap, per process, idempotent) | moved atomically to `speakers_v5` | untouched, read only by the upgrade (concrete names) | the alias (→ v5) | v5: empty at first, then filled profile by profile |
| During the run | `speakers_v5` | read only, by the scope and per-file checks | the alias | v5 (profiles appear as phase 1 finishes) |
| Run `complete` | `speakers_v5` | **deleted** by the finish step | the alias | v5 |

- **`speakers_v5` is created with `_meta`:** `{embedding_model, model_revision, model_sha256,
  dim: 256, math, engine_version, created_at, migrated_from}`.
  - `embedding_model`, `model_revision` and `model_sha256` come from the D2 provisioning manifest
    that L1-F writes: one Python constant, read and never copied.
  - `math` and `engine_version` come from `Admin.Capacity` when the engine is reachable.
    Otherwise they are filled in later by the run's prepare step through
    `PUT speakers_v5/_mapping {"_meta": …}`.
  - `migrated_from` is the concrete index the alias pointed to just before the swap, or `null`
    on a fresh install. **This is how the run learns its source index after the alias has
    moved.** It is written in the same function that creates v5, before the alias action.
- **The alias move is one `_aliases` request:** remove every `speakers_v3*`/`speakers_v4` binding
  of the alias and add `speakers_v5`. It is built by SE-A's `opensearch_service/alias_swap.py`,
  which LE-A adopts; there is never a second helper. The lane cites OpenSearch's "Alias" API page
  for the `remove` / `add` actions and `must_exist`, and checks `must_exist` against the pinned
  OpenSearch version.
- **Why at boot, not "at the end of phase 1"** (master §5.4; deviation DV-1, §15):
  - After v0.8.0 every new voiceprint is a 256-d community-1 vector. Writing one into a 512-d v3
    index fails, and writing one into v4 puts it in an index that is about to be deleted.
  - With the alias on v5 from the first boot, "matching is paused until the profile is migrated"
    needs **no gate code**: an unmigrated profile simply has no document in v5.
  - LE-D's "matching gate" therefore becomes a set of maintenance guards (§7), not a dual read
    path.

### 1.2 Run state machine and phases

```
          (startup detection, elected)
legacy index exists ──► run row created: state=running, phase=prepare
                                │
prepare ─► embed_1 ─► rebuild_profiles_1 ─► embed_2 ─► rebuild_profiles_2 ─► embed_3
        ─► rebuild_clusters ─► rematch ─► catchup ─► verify ─► finish(delete legacy) ─► complete

pause  : finish the in-flight file, then stop scheduling          (running → paused)
stop   : cancel the in-flight Embed, mark its items pending again   (running|paused → stopped)
resume : continue from the cursor                                   (paused|stopped → running)
failure that needs a person (engine model changed, verify mismatch) → paused, with pause_reason
```

- **Phase of a file** (computed once in prepare and stored on the file's items):
  - `1`: any in-scope speaker of the file is linked to a profile by a human
    (`identity_source = 'human'`, or `NULL` with a `profile_id`, because NULL reads as human);
  - `2`: else, any in-scope speaker is linked by a machine (`'voiceprint'`, `'voiceprint_link'`);
  - `3`: else.

  A file is embedded **once**, with all of its in-scope speakers, in its phase. This keeps one
  decode per file (master §5.2 step 4) and still puts every profile-linked speaker first.
- **Within a phase the order is newest file first:** `file_order = -media_file_id`.
- **Cursor:** the keyset `(phase, file_order, speaker_id)` over pending items, stored as JSONB in
  `voiceprint_upgrade_run.cursor`. Never `OFFSET`.
- **Single flight.** One orchestration chain runs per run. It is guarded by a run-scoped Redis
  lease:
  - acquired with `redis_lease.make_lease_lock(key="voiceprint_upgrade:run:<run_uuid>", ttl=300)`;
  - each step adopts it with `redis_lease.adopt_lease_lock(token=run_uuid)` and renews it;
  - a step that cannot adopt it stands down.

  This is the same rule as `embedding_consistency_run.run_lease`. Concurrency 1 is therefore a
  property of the run, not of a worker flag (DV-2).
- **The chain is a continuation.** Each `voiceprint_upgrade.step(run_uuid)` task processes one
  unit (one file in the embed phases, one batch of ≤ 50 profiles or clusters in the rebuild
  phases, one batch of ≤ 200 speakers in rematch). It then re-enqueues itself with
  `apply_async(countdown=pace_s)`. There are no sleeps in a worker.
- **Throttle (duty cycle):** `pace_s = busy_s × (100 − throttle_pct) / throttle_pct`, where
  `busy_s` is the wall time of the step just finished.
  - The default `throttle_pct` is 25, settable from 5 to 100.
  - This is independent of the engine-side protection: every `Embed` call carries
    `priority=BACKFILL` (§1.3), which the engine admits only within its backfill share (§3.5). A
    `RESOURCE_EXHAUSTED` reply re-enqueues the step with `countdown = retry_after_ms/1000 + jitter`,
    and that step does not count as an attempt.

### 1.3 The engine call (`Embed`) Wave E depends on

LE-B and LE-D call **one** Python function, which LE-B adds as `backend/app/engine_client/embed.py`
over the stubs L1-B generates. There is no second client.

```python
@dataclass(frozen=True)
class EmbedItem:            # one speaker of one file
    ref: str                # speaker uuid (opaque to the engine)
    windows: list[tuple[float, float]]   # seconds, already selected (§1.4)

@dataclass(frozen=True)
class EmbedResult:
    ref: str
    status: Literal["ok", "insufficient_speech", "decode_error"]
    vector: list[float] | None           # 256 floats, L2-normalised (engine sets normalised=true)
    quality: float | None                # intra_cosine: mean pairwise raw cosine of windows used
    windows_used: int

@dataclass(frozen=True)
class EmbedFingerprint:
    embedding_model: str; model_revision: str; math: str; engine_version: str

def embed_items(*, bucket: str, key: str, audio_stream_index: int | None,
                items: Sequence[EmbedItem], priority: Priority,
                job_id: str, deadline_s: float) -> tuple[list[EmbedResult], EmbedFingerprint]: ...
```

- **Requirements on the proto.** Master §4.5 defines `Embed` with `source`, `windows[]` and
  `math`, and a reply carrying vectors and `quality`. Wave E additionally needs the following.
  - **Item grouping** (`items[{ref, windows[]}]`, one vector per item). Without it the engine
    could not pool per speaker or report per-item quality, and Python would have to average
    windows itself, which puts the window rule back in two places.
  - `priority` (`INTERACTIVE` or `BACKFILL`), a `job_id` used as the idempotency key, and
    `deadline_s`.
  - The model fingerprint in the reply.
  - The feature `embed.items` advertised in `Admin.Capacity`.
- **At lane start, LE-B reads `engine/proto/ot_engine/v1/engine.proto`.** If any of these is
  missing, LE-B **stops** and reports to the coordinator, who routes a proto change to the
  L1-B/L1-E owners. LE-B never hand-edits the proto or the generated code (the drift hook).
- **Error mapping** (master §4.3):

  | Engine status | Upgrade outcome |
  |---|---|
  | `RESOURCE_EXHAUSTED` | re-enqueue with `retry_after`; not an attempt |
  | `UNAVAILABLE`, `DEADLINE_EXCEEDED` | `attempts += 1`; retry with exponential countdown (cap 10 min); after 5 attempts the items become `failed` |
  | `INVALID_ARGUMENT` or `decode_error` | items `failed`, reason `decode_error` |
  | `NOT_FOUND` for the object | items `skipped_media_missing` |
  | `FAILED_PRECONDITION` (fingerprint ≠ v5 `_meta.model_revision`) | **run → `paused`, `pause_reason = engine_model_changed`**; nothing is written; an admin notification is sent. Vectors from two model revisions never share the index |

### 1.4 Window rule (unchanged, reused)

For each speaker, the existing helpers in `services/audio_segment_utils.py` are applied, exactly as
`speaker_embedding_service.extract_embeddings_for_segments` does today (`:451-455`):

1. `group_segments_by_speaker`;
2. `merge_adjacent_segments`;
3. `select_top_segments(min_duration=SPEAKER_SHORT_SEGMENT_MIN_DURATION, max_segments=5)`.

The selected spans are sent as `windows`. Fitting a window to 10 s (repeat or tile, #571) is the
engine's job (L1-E, with S4b's choice). No Python code fits, pads or tiles a window.

### 1.5 Schema E1 (LE-A; Postgres)

| Table / column | Columns and constraints | Indexes |
|---|---|---|
| `voiceprint_upgrade_run` | `id` int PK, `uuid` uuid UNIQUE (public), `state` text CHECK in (`running`,`paused`,`stopped`,`verifying`,`complete`,`failed`), `pause_reason` text NULL, `phase` text CHECK (the §1.2 names), `cursor` JSONB, `throttle_pct` smallint CHECK 5–100 DEFAULT 25, `legacy_kind` text CHECK in (`v3`,`v4`), `source_index` text, `started_at`, `updated_at`, `finished_at`, `totals` JSONB (`{done, skipped_media_missing, skipped_privacy, failed, review, by_phase{…}}`), `engine_fingerprint` JSONB, `started_by_user_id` int NULL FK `user` ON DELETE SET NULL (NULL = started automatically) | **partial UNIQUE** `(TRUE) WHERE state IN ('running','paused','stopped','verifying')`, so there is at most one open run and startup is idempotent across replicas |
| `voiceprint_upgrade_item` | `id` bigint PK, `run_id` FK CASCADE, `speaker_id` FK `speaker` ON DELETE CASCADE, `media_file_id` FK `media_file` ON DELETE CASCADE, `phase` smallint CHECK 1–3, `file_order` bigint (= −`media_file_id`), `status` text CHECK in (`pending`,`done`,`skipped_media_missing`,`skipped_privacy`,`failed`,`review`), `reason` text NULL (closed vocabulary in `services/voiceprint_upgrade/vocab.py`), `attempts` smallint DEFAULT 0, `quality` real NULL (raw cosine), `updated_at` | UNIQUE `(run_id, speaker_id)`; cursor index `(run_id, status, phase, file_order, speaker_id)`; `(run_id, media_file_id)` for the per-file claim |
| `speaker_identity_review` | `id` int PK, `uuid` UNIQUE, `run_id` FK SET NULL, `speaker_id` FK CASCADE, `media_file_id` FK CASCADE, `owner_user_id` FK `user` CASCADE, `organization_id` NULL FK, `reason` text CHECK in (`rematch_disagrees`,`low_confidence`,`outlier`,`low_quality`,`media_missing`), `current_profile_id` FK `speaker_profile` SET NULL, `candidate_profile_id` FK SET NULL, `confidence` real NULL (**raw cosine**), `created_at`, `resolved_at` NULL, `resolved_by_user_id` FK SET NULL, `resolution` text NULL CHECK in (`kept`,`accepted`,`unlinked`,`gone`) | partial `(owner_user_id, created_at DESC, id DESC) WHERE resolved_at IS NULL`; partial `(organization_id, created_at DESC, id DESC) WHERE resolved_at IS NULL AND organization_id IS NOT NULL`; partial UNIQUE `(speaker_id, reason) WHERE resolved_at IS NULL` (idempotent creation on resume) |
| `speaker_profile.voice_state` | text NOT NULL DEFAULT `'ok'` CHECK in (`ok`,`needs_sample`) | none (it is read with the profile row) |

- **Why a new review table instead of reusing `speaker.suggested_name`.** LE-A verifies this and
  records it in the revision docstring.
  - A `suggested_name` with `suggestion_source` `voice_match`/`profile_match` at confidence
    ≥ 0.75 **becomes the canonical label** (`utils/speaker_labels.canonical_speaker_label`).
    Writing a re-match candidate there would be the silent relabel the ruling forbids.
  - Identity history (`speaker_identity_event`) records what happened. It is not a queue of open
    questions.
  - So no existing surface fits.
- **Revision name:** `v<NNN>_add_voiceprint_upgrade`, where NNN is the next free number after the
  derived head (today `v472`).
- **Detection arm:** the table `voiceprint_upgrade_run` **and** the column
  `speaker_profile.voice_state`, in the newest era module of `app/db/schema_detect/`.
- **Downgrade:** drops the three tables and the column. This destroys only data this revision
  created, and the docstring says so.

### 1.6 The privacy invariants (red-first tests in LE-B; privacy review before merge)

- **P1. Scope is what exists now.** A speaker is an item only if all of these hold at prepare
  time:
  - it has a `document_type = speaker` document in the **source** legacy index;
  - `voiceprints_allowed(file_id)`;
  - the file's `voiceprint_consent != 'declined'`.

  The `speaker_*` documents of the source index are enumerated with a composite aggregation on
  `speaker_id`, 10,000 per page; the same page size as `_get_already_migrated_file_ids`. One
  `INSERT … SELECT … FROM unnest(:ids)` runs per page. There is never a query per row.
- **P2. Re-checked per file at run time**, in the read phase of each step:
  - the speaker row still exists;
  - its source-index document still exists (a fresh `terms` count on `speaker_uuid` against the
    concrete source index);
  - `voiceprints_allowed`;
  - consent is not declined.

  Any failure marks the item `skipped_privacy` with reason `erased_since_scope`, `policy_off` or
  `consent_declined`.
- **P3. Check after write.** Right after the v5 bulk write (phase 2 of the step), P2's checks run
  again. Any speaker that now fails has its just-written v5 document deleted at once and is marked
  `skipped_privacy`.
  - This closes the race in which an erasure or retention sweep deletes vectors while the `Embed`
    call is in flight.
  - The existing purge residual check (`purge_residual.py` counts v5 too, through
    `speaker_embedding_indices()`) is the second net: a purge that raced fails as `unverified` and
    `privacy.purge_reverify` re-runs it.
- **P4. Aggregates exclude declined files**, through `reconcile_speaker_impact`, which applies
  `declined_file_ids` already. The migration adds no averaging code of its own.
- **P5. Writes pass the existing backstop** (`assert_voiceprint_write_allowed` with
  `media_file_id`), because they go through `bulk_add_speaker_embeddings*`, never a raw
  `client.bulk`.
- **P6. Trash, quarantine and holds.** The upgrade preserves data, so it includes trashed and
  quarantined files. Their documents get the availability stamp from `stamp_availability`, like
  any write. Legal holds are open question O-2 (§16).

### 1.7 Settings (DB-backed `SystemSettings`, coded defaults in `core/constants.py`)

| Key | Default | Meaning | Owner |
|---|---|---|---|
| `voiceprint_upgrade.quality_floor` | provisional **0.35** raw cosine; final value = S4b's same-speaker `intra_cosine` p1 (L0-G) | below it, `Embed`'s item is not written; review `low_quality` | LE-B |
| `voiceprint_upgrade.outlier_threshold` | provisional **0.45** raw cosine; final value = S10's τ at FAR 1% for 5 s windows (L0-G) | a human-linked member whose cosine to its rebuilt profile is below this gets review `outlier` | LE-B |
| rematch threshold | **the existing** auto-link threshold the matcher already uses (`speaker_matching/thresholds.py`) | no new knob | — |

The throttle lives on the run row, not in `SystemSettings`: it belongs to a run. There are no new
env vars.

### 1.8 Module map and ownership

| Path | Owner | Content |
|---|---|---|
| `backend/app/models/voiceprint_upgrade.py` | LE-A | the three ORM models |
| `backend/app/services/voiceprint_upgrade/repository.py` | LE-A | **every** SQL statement of the upgrade (claim next file, item updates, counters, review list and insert, CSV page); the repository layer per `rules/database.md` |
| `backend/app/services/voiceprint_upgrade/vocab.py` | LE-A | states, phases, statuses, reasons and resolutions as `StrEnum`s (one vocabulary for DB CHECKs, API and i18n keys) |
| `backend/app/services/opensearch_service/indices.py`, `alias_swap.py` (adopted) | LE-A | v5 body, `_meta`, bootstrap, alias invariant |
| `backend/app/engine_client/embed.py` | LE-B | §1.3 |
| `backend/app/services/voiceprint_upgrade/{scope,embed_file,rebuild,rematch,finish,control}.py` | LE-B | the phase logic (plain functions over plain data) |
| `backend/app/tasks/voiceprint_upgrade/{__init__,step}.py` | LE-B | the continuation task and the reembed-one task |
| `backend/app/api/endpoints/voiceprint_upgrade.py`, `speaker_reviews.py`, `voiceprint_upgrade_wire.py` (as built; see §5.3.1), `services/voiceprint_upgrade/review_actions.py` | LE-C1 | admin and user API; review actions |
| `frontend/src/...` (§6) | LE-C2 | admin page, banner, review queue |
| `backend/app/startup/` detection, `services/voiceprint_extractor.py` engine implementation, maintenance guards | LE-D | §7 |
| `scripts/voiceprint_upgrade_rehearsal/` | LE-F | GE tooling |

## 2. Lane overview and order

| Lane | Can start | Blocks | Model / effort |
|---|---|---|---|
| **LE-A** schema, v5 index, alias, repository | SE-A merged; L1-E merged (so `Embed`'s fingerprint fields exist in the proto) | LE-B, LE-C1, LE-D | sonnet / high |
| **LE-B** migration worker | LE-A merged; L1-F and L2-F (client package) merged; §1.3 proto check passes | LE-C1 (control functions), LE-E | **opus / high** |
| **LE-C1** API and review actions | LE-A merged; LE-B's `control.py` signatures (fixed in §5.2; a stub is fine until LE-B merges) | LE-C2 | sonnet / high |
| **LE-C2** frontend: admin page, banner, review queue | LE-C1 merged (generated types) | ME | sonnet / medium |
| **LE-D** upgrade wiring: startup detection, engine extractor, maintenance guards, docs | LE-A merged | ME | sonnet / high |
| **LE-F** GE rehearsal harness | now (only the CLI shape needs the API, fixed in §5.2) | ME | sonnet / medium |
| **ME** coordinator rehearsal session (not a lane) | LE-A..D, LE-F merged; Wave E sweep green | LE-E | coordinator |
| **LE-E** cleanup + dead-code audit + Alembic E2 | ME green on the v4 and v3 rehearsals; L3-D1 merged | GE close, #779 close | sonnet / high |
| **Privacy review** of LE-B (R7) | LE-B ready to merge | LE-B merge | opus / high (reviewer, given the code, not this plan's conclusions) |

- LE-A goes first.
- LE-B, LE-C1, LE-D and LE-F then run in parallel. Their files are disjoint (§1.8), with one
  exception: LE-B and LE-D both touch `core/celery_routing.py`. LE-B adds its two routes; LE-D
  adds none. If LE-D needs one, it rebases on LE-B.
- LE-C2 follows LE-C1.
- LE-E is last. It is also the last deletion lane of v0.8.0: #779 closes after it.

---

## 3. LE-A: schema E1, `speakers_v5`, the alias invariant, the repository

### 3.1 Why

Every other lane needs three things that must exist exactly once: the tables (§1.5), a v5 index
created by the **single** bootstrap path (master §5.4), and a repository holding all of the
upgrade's SQL (`rules/database.md`). The legacy bootstrap also has two behaviours that are
unsafe once v5 exists:

- it creates `speakers_v3` and `speakers_v4` on every boot, so a fresh install would look like a
  legacy one;
- it runs `_restore_v3_from_backup`, which re-imports the v3 backup whenever v3 is empty. That
  could resurrect erased voiceprints.

### 3.2 Read first (cite)

- `backend/app/services/opensearch_service/indices.py` (whole file), `aliases.py` (`:53-130`,
  `:308-413`), `speaker_maintenance.speaker_embedding_indices`, `client._safe_index_exists`.
- SE-A's `opensearch_service/alias_swap.py`, from `docs/design/v080_search_embeddings_plan.md`
  §3.5. It must be merged; if it is not, stop and report.
- OpenSearch docs for the pinned version: "Alias" API (`_aliases` actions, `must_exist`), "Create
  index" (`mappings._meta`), "Put mapping" (updating `_meta`), "k-NN vector field type"
  (`knn_vector`, `space_type: cosinesimil`, the lucene engine).
- `backend/app/db/CLAUDE.md` "Adding a schema change" and "Startup work and replicas";
  `backend/alembic/CLAUDE.md`; `tests/unit/test_v472_migration_consistency.py`;
  `tests/unit/_migration_detection.py`; `tests/unit/test_schema_detection_ladder.py`
  (`_MODERN_CHAIN`).
- `tests/unit/test_collection_permission_ranks_plan.py` and
  `tests/unit/test_shared_profile_ids_semijoin.py`: the EXPLAIN-based query-plan test pattern.
- `core/embedding_models.py`. LE-A owns any split of it (master §14.1);
  `OPENSEARCH_EMBEDDING_MODELS` stays unchanged.
- The D2 provisioning manifest that L1-F added in place of `transcription/native_provision.py`.
  Find the pinned revision and sha256 constant there; do not copy it.

### 3.3 Changes

1. **Alembic E1** (`backend/alembic/versions/v<NNN>_add_voiceprint_upgrade.py`):
   - DDL from §1.5, idempotent (`CREATE TABLE IF NOT EXISTS`, `DO $$` guards for the CHECKs and
     for `ADD COLUMN`);
   - a docstring stating why, the deployments affected, and why the review surface is a new table;
   - the detection arm, the `_MODERN_CHAIN` step, and the consistency test
     `tests/unit/test_v<NNN>_migration_consistency.py`.
2. **Models** in `backend/app/models/voiceprint_upgrade.py`, registered wherever `models/__init__`
   registers models. Add `SpeakerProfile.voice_state` in `models/speaker.py`. Update the
   `models/README.md` table.
3. **`vocab.py`** (§1.8): string enums whose values equal the CHECK lists. A unit test asserts
   that the CHECK constraint text in the revision equals the enum values, so the two cannot drift.
4. **`repository.py`**: one function per statement, each taking `db` and plain arguments, each
   returning plain data:
   - `insert_items_page(db, run_id, speaker_ids)`: the P1 `INSERT … SELECT … FROM unnest`, which
     computes `phase` per file with a window function and `skipped_privacy` up front for scopes
     the policy denies (`summarize_migration_scopes`' rule, judged per file owner). Returns
     counts.
   - `claim_next_file(db, run_id, cursor) -> FileClaim | None`: the next `media_file_id` by the
     keyset, plus all of its pending items. One statement with `LIMIT 1` for the file, then one
     for its items.
   - `mark_items(db, run_id, updates)`: one `UPDATE … FROM (VALUES …)` statement.
   - `bump_totals(db, run_id, delta)`: an atomic `jsonb` merge in one `UPDATE`.
   - `profiles_to_rebuild(db, run_id, max_phase, after_profile_id, limit)` and
     `clusters_to_rebuild(...)`: keyset paging.
   - `machine_identity_speakers(db, run_id, after_speaker_id, limit)` and
     `human_linked_speakers(...)`.
   - `insert_reviews(db, rows)`: `ON CONFLICT (speaker_id, reason) WHERE resolved_at IS NULL DO
     NOTHING`.
   - `list_reviews(db, viewer_scope, cursor, limit)`: cursor `(created_at, id)` descending.
   - `review_csv_page(db, run_id, kind, cursor, limit)`.
   - `open_run(db)`, `create_run_if_absent(db, legacy_kind, source_index) -> (run, created)`:
     `INSERT … ON CONFLICT DO NOTHING` against the partial unique index.
5. **`speakers_v5` and the bootstrap** (`indices.py`):
   - `speaker_index_body(dimension, meta)` replaces `_speaker_index_body`. It has the same
     fields; `_meta` is added. The v3/v4-only fields are listed for LE-E, not removed here.
   - `ensure_speaker_index_v5() -> V5State`: creates v5 if it is absent, with `_meta` (§1.1).
     `migrated_from` is read as the alias's current concrete target before creation.
     `resource_already_exists` from a racing replica is success: the existing `_meta` is read
     back.
   - `ensure_alias_on_v5()`: if v5 exists and the alias resolves to anything else, it calls
     `alias_swap` with one atomic body. It is idempotent.
   - `ensure_indices_exist()` changes:
     - stop calling `_ensure_versioned_speaker_index` for v3 and v4, and stop calling
       `_restore_v3_from_backup`;
     - call `ensure_speaker_index_v5()` and then `ensure_alias_on_v5()`;
     - leave `migrate_to_alias_based_indices()` and every legacy function for LE-E to delete
       (unreferenced code is LE-E's audit input, not LE-A's to judge).
     - `ensure_v4_index_exists()` callers in the startup table become a no-op shim **only if a
       caller remains**. Otherwise delete the call site; there is no back-compat shim.
   - `core/embedding_models.py`: add `get_speaker_index_v5()` and `SPEAKER_EMBEDDING_DIMENSION =
     256`. `get_active_speaker_index()` / `get_speaker_embedding_dimension()` in `aliases.py`
     resolve to v5 and 256 once v5 exists; they are deleted in LE-E.
   - `speaker_maintenance.speaker_embedding_indices()`: add v5. Erasure, purge and residual
     counts then cover all four indices while legacy ones exist.
   - `opensearch_snapshot.py`: its `speakers*` count pattern already covers v5. Add a unit
     assertion that it does.
   - `opensearch_service/repair.py._speaker_index_config()` and
     `tasks/opensearch_integrity_task.py` read the v5 body from `speaker_index_body`. They keep
     only single-index logic for v5; their v3/v4 rows are deleted in LE-E.
6. **Startup table:** add the row for `ensure_speaker_index_v5` / `ensure_alias_on_v5` ("per
   process; idempotent; a race resolves to the same index") to `backend/app/db/CLAUDE.md` and
   `tests/unit/test_startup_elections.py`.

### 3.4 Tests (red first)

- `tests/unit/test_speaker_index_v5_mapping.py`:
  - the body has `embedding.dimension == 256`, `space_type == "cosinesimil"`, the lucene engine,
    and the tenancy and availability fields;
  - `_meta` carries all seven keys, with the model and revision taken **from the provisioning
    constant** (monkeypatch the constant and assert that it flows through).
- `tests/unit/test_speaker_bootstrap_v5.py` (fake OpenSearch client, the style of the existing
  bootstrap tests):
  - a fresh cluster creates only `speakers_v5` and the alias. **Red on today's tree**, which
    creates v3 and v4.
  - a cluster with `speakers_v4` behind the alias: v5 is created with `migrated_from ==
    "speakers_v4"`, and the alias moves in **one** `_aliases` call. A second boot is a no-op.
  - a cluster with an empty v3 and a populated `speakers_v3_backup`: bootstrap **never writes to
    v3** (the restore is gone). Red on today's tree.
  - a racing create (`resource_already_exists`) reads `_meta` back and still moves the alias.
- `tests/unit/test_voiceprint_upgrade_vocab_matches_checks.py`: the enum values equal the CHECK
  literals parsed from the revision source.
- `tests/unit/test_v<NNN>_migration_consistency.py`: `down_revision`, head, vendor-neutral, and
  detected at or after this revision.
- **Query plans** in `tests/unit/test_voiceprint_upgrade_query_plans.py`, run with
  `--throwaway-db`:
  - seed 20,000 items and 2,000 reviews;
  - `EXPLAIN (FORMAT JSON)` of `claim_next_file`, `list_reviews` (owner and org) and
    `review_csv_page` contains no `Seq Scan` on the three tables, and uses the named index;
  - `insert_items_page` executes one statement per page (a statement-count assertion with a
    SQLAlchemy `before_cursor_execute` listener).
- `scripts/release-tests/lib/alembic-head.py backend` reports one head.

### 3.5 Commands

```bash
cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/LE-A
python3 scripts/release-tests/lib/alembic-head.py backend
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_speaker_index_v5_mapping.py \
  backend/tests/unit/test_speaker_bootstrap_v5.py backend/tests/unit/test_voiceprint_upgrade_vocab_matches_checks.py \
  backend/tests/unit/test_v<NNN>_migration_consistency.py backend/tests/unit/test_schema_detection_ladder.py \
  backend/tests/unit/test_startup_elections.py
scripts/run-backend-tests.sh --throwaway-db backend/tests/unit/test_voiceprint_upgrade_query_plans.py -v
scripts/safe-precommit.sh run --files <every touched path>
```

### 3.6 Commits

1. `feat(db): add voiceprint upgrade run, item and review tables`
2. `feat(voiceprint): add the upgrade vocabulary and repository`
3. `feat(search): create speakers_v5 with a model fingerprint and move the alias at boot`
4. `fix(search): stop re-importing the v3 backup into an empty v3 index`

**Pending wave:** bootstrap against a real OpenSearch on a fresh stack and on a restored v4 copy
(ME, R0).

---

## 4. LE-B: the migration worker

### 4.1 Why

This lane is the owner's rulings 2–4 in code: re-embed every in-scope speaker from stored
timestamps through the engine, rebuild profiles and clusters, re-check machine identities without
ever relabelling, and finish by deleting the legacy indexes. It carries risk R7 (Critical) of the
master plan, so it gets the privacy review (§2) and red-first privacy tests.

### 4.2 Read first (cite)

- Master §5.2 (the nine steps). This plan's §1.2–§1.7 override it where DV-1..DV-6 say so.
- `backend/app/tasks/CLAUDE.md`: "fan-out message carries its own ids", the run-scoped lease, the
  session-lifetime rule, and the `speaker_attribute_task.py` worked example.
- `backend/app/tasks/embedding_consistency_run.py` (lease pattern) and
  `app/utils/redis_lease.py`.
- `backend/app/tasks/migration_pipeline.py` `prepare_file` and `collect_work_items`: what a file
  snapshot needs (storage path, org, owner). **Do not import it.** It is v3/v4 plumbing that LE-E
  deletes, except whatever the speaker-attribute migration still uses.
- `backend/app/services/speaker_cleanup.py` (`SpeakerImpact`, `reconcile_speaker_impact`,
  `clusters_holding_speakers`), `profile_embedding_service.update_profile_embedding`,
  `opensearch_service/{speaker_write,speaker_read,profiles}.py`, and
  `speaker_matching/match_queries.py` / `profiles.msearch_profile_knn_batch`.
- `backend/app/services/speaker_matching/CLAUDE.md` in full: the label provenance rule,
  `identity_source`, blacklist and cannot-link, and autoflush off.
- `backend/app/services/privacy/{gates,policy,migration_scope,purge_voiceprints,purge_residual}.py`.
- `backend/app/utils/cosine_space.py`.
- Celery docs (pinned version): "Calling Tasks" (`countdown`, `apply_async`), "Routing", and
  "Tasks → Retrying". These are cited to justify continuation scheduling over a sleep.
- gRPC Python docs ("Status codes", "Deadlines"), for the error mapping.

### 4.3 Files

- `backend/app/engine_client/embed.py` (§1.3).
- `backend/app/services/voiceprint_upgrade/`:
  - `scope.py`: P1. It pages the source index's `speaker_id` composite aggregation and calls
    `repository.insert_items_page` per page.
  - `embed_file.py`: **the one per-file re-embed implementation.** LE-D's extractor and LE-E's
    consistency repair reuse it.
    - `plan_file(read_data) -> EmbedPlan`, using the §1.4 rule.
    - `run_embed(plan) -> list[EmbedResult]`, with no session.
    - `write_vectors(plan, results) -> WriteOutcome`, with no session. It calls
      `bulk_add_speaker_embeddings` (the version-neutral writer; while it is still named `_v4`,
      call that and let LE-E rename it) with `media_file_id` and `organization_id` from the file
      row.
    - `check_after_write(...)`: P3.
  - `rebuild.py`: profile and cluster rebuilds in batches of ≤ 50 through
    `reconcile_speaker_impact`, then `voice_state` (§4.4 step 5).
  - `rematch.py`: §4.4 step 6.
  - `finish.py`: verify, delete legacy, complete, notify.
  - `control.py`: the functions LE-C1's endpoints call, with the signatures fixed in §5.2.
- `backend/app/tasks/voiceprint_upgrade/step.py`:
  - `voiceprint_upgrade.step(run_uuid: str)`, the continuation;
  - `voiceprint_upgrade.reembed_speaker(speaker_uuid: str, review_uuid: str)`, for review
    resolutions (§5).
  - Both are registered in `core/celery.py`'s `include=` list.
- `core/queues.py`: add `CeleryQueues.VOICEPRINT_UPGRADE = "voiceprint-upgrade"` to `ALL`.
- `core/celery_routing.py`: route both tasks to it.
- `docker-compose.yml`: add `voiceprint-upgrade` to `celery-cpu-worker`'s `-Q` list (DV-2).
  `tests/unit/test_lite_mode_queue_consumers.py` and `test_task_routes_complete.py` must stay
  green.
- `profile_embedding_service.update_profile_embedding`: it sets `voice_state = 'needs_sample'`
  when it erases a profile embedding for lack of members with vectors, and `'ok'` when it writes
  one. This is the **one** place the state changes, so a later upload that adds a member restores
  `ok` with no extra code.
- `services/speaker_identity_detail.py`: add the closed-vocabulary origin
  `voiceprint_upgrade_review`, which LE-C1 uses.

### 4.4 Step behaviour (per phase)

1. **prepare.**
   - Read v5 `_meta.migrated_from`. Set `legacy_kind` (v3 if the source's `dim` is 512, else v4)
     and `source_index`.
   - Call `Admin.Capacity`. Store `engine_fingerprint`. If v5's `_meta.math` or `engine_version`
     is still unset, write them with `PUT _mapping`. If the capacity reply's `model_revision` is
     not v5's, pause with `engine_model_changed`.
   - Run `scope.py`.
   - Totals start at the item counts.
2. **embed_1 / embed_2 / embed_3** (one file per step):
   - **(a) Read session:**
     - `claim_next_file`;
     - the file row (`storage_path`, `audio_stream_index`, `user_id`, `organization_id`);
     - the segments of the claimed speakers, as `start`, `end`, `speaker_id` only (narrow
       columns, `outerjoin`, no lazy loads);
     - P2's database checks.

     The session closes.
   - **(b) No session:**
     - P2's index check;
     - `minio_service.object_exists_and_size(storage_path)`. If it is `None`, the items become
       `skipped_media_missing`, and a review `media_missing` is created **only** for speakers
       that carry an identity (a person must see those; unnamed ones are only counted);
     - the window plan;
     - `embed_items(priority=BACKFILL, job_id=f"vpu:{run_uuid}:{file_uuid}:{model_revision}")`;
     - results with `quality < quality_floor` are **not written**: item `review`, review
       `low_quality`, `quality` stored;
     - `insufficient_speech` → `skipped_media_missing` with reason `insufficient_speech` (no
       vector is possible);
     - the bulk write of `ok` vectors;
     - P3's check after write.
   - **(c) Write session:**
     - `mark_items`;
     - `bump_totals`;
     - insert the reviews;
     - advance the cursor.
   - **(d)** Re-enqueue with the pace countdown.
   - When no file is left in the phase, move to the matching rebuild phase.
3. **rebuild_profiles_1 / _2:**
   - Take ≤ 50 profiles linked to speakers of files with phase ≤ N, by profile id keyset.
   - For each owner group, `reconcile_speaker_impact(db, SpeakerImpact(owner_ids=…,
     profile_ids=…))`, then `raise_if_incomplete` is **not** called: this is a background path.
     Residuals are logged and counted in `totals.residuals`.
   - After rebuild_profiles_1, matching against every human-linked profile is live again.
4. **rebuild_clusters:**
   - `clusters_holding_speakers` for the speaker ids done in this run, in pages;
   - then `reconcile_speaker_impact(cluster_uuids=…)`.
   - The same function and the same rules (singleton, empty, promoted) apply. No centroid code is
     written here.
5. **voice_state** is set by `update_profile_embedding` (§4.3) during the rebuilds. At verify,
   every profile is `ok` with a document in v5, or `needs_sample` without one.
6. **rematch** (≤ 200 speakers per step):
   - **Machine identities** (the item's speaker has `identity_source IN ('voiceprint',
     'voiceprint_link')` **now**; a speaker a person changed since prepare is skipped):
     1. Fetch the v5 vectors with `get_speaker_embeddings_batch`.
     2. Run `msearch_profile_knn_batch` scoped to the file's tenant (`organization_id` from the
        file row). **Read it first** to see whether it returns raw cosine through
        `raw_cosine_from_opensearch_score`. If it returns `_score`, convert at the call site with
        that helper and never inline. If a `min_score` is needed, it is
        `opensearch_score_from_raw_cosine(threshold)`.
     3. Apply the rule:
        - top-1 is the current profile with raw ≥ threshold → **no change, no row**;
        - top-1 is another profile with raw ≥ threshold → review `rematch_disagrees`
          (`candidate_profile_id`, `confidence`);
        - otherwise → review `low_confidence`.
     4. A candidate blocked for this speaker (`speaker_blocked_from_profile`) is never proposed.
        The review becomes `low_confidence` with no candidate.
     5. **Nothing writes `display_name`, `profile_id`, `suggested_name` or `identity_source`.**
   - **Human-linked speakers** (`'human'` or NULL with a profile):
     - `cos = numpy.dot(speaker_vec, profile_vec)`. Both are unit vectors and this is raw cosine,
       so there is **no conversion**.
     - `cos < outlier_threshold` → review `outlier`. The label stays.
7. **catchup.** For files created after `run.started_at` that have speakers with no identity, the
   existing per-file matcher runs (`SpeakerMatchingService.process_speaker_embeddings_native`'s
   matching half on the vectors already in v5). It applies the deployment's normal suggestion
   policy, unchanged. Those uploads were matched against an incomplete profile set at upload
   time; this gives them the same chance as everything else. It writes nothing that a normal
   upload would not.
8. **verify** (state `verifying`):
   - the count of `speaker` documents in v5 for this run's speakers equals the `done` items;
   - every profile is `ok` with a v5 profile document, or `needs_sample` without one;
   - the open runs equal 1;
   - `totals` equals the per-status item counts (recomputed with one grouped query).

   A mismatch → `paused`, `pause_reason = verify_mismatch`, and an admin notification. **Legacy
   indexes are never deleted on a mismatch.**
9. **finish:**
   - Delete `speakers_v3`, `speakers_v4` and `speakers_v3_backup` if they exist, each verified
     absent afterwards.
   - Set state `complete` and `finished_at`.
   - Send an admin notification with the summary: done, skipped by reason, review items by
     reason, residuals, wall time, and throughput in library-hours per wall-hour.
   - Release the lease.

**Restart and crash.** A step that died mid-file left its items `pending`, because the write
session never ran. The next step reclaims the same file. `job_id` is stable, so the engine may
return its cached result (master §4.1 idempotency). Writes are by `speaker_uuid` document id, so a
re-write is an overwrite, never a duplicate. Beat runs `voiceprint_upgrade.watchdog` every 5
minutes, routed to `utility`: if the open run is `running` and the lease is absent for more than
2 × the lease TTL, it re-enqueues one step. That is the only beat entry Wave E adds.

### 4.5 Tests (red first; write each one, watch it fail, then implement)

All are unit tests with a fake engine client, a fake OpenSearch client, and DB rows through the
existing unit fixtures (`--throwaway-db` where a query runs).

1. `test_vpu_never_recreates_erased_voiceprint.py`
   - (a) A speaker whose source document is deleted between prepare and its file step is
     `skipped_privacy/erased_since_scope`, and **nothing is written to v5**.
   - (b) The P3 race: a fake `bulk` succeeds, then the fake erasure deletes the source document
     before the check. The v5 document is deleted and the item is `skipped_privacy`.
   - (c) A file whose consent becomes `declined` mid-run is skipped.
   - (d) A scope with voiceprints off at prepare produces `skipped_privacy` items and no `Embed`
     call.

   **These are the R7 tests. The privacy reviewer reads them first.**
2. `test_vpu_never_changes_a_label.py`: run every phase over fixtures with human, machine and
   unnamed speakers. Assert that `display_name`, `profile_id`, `suggested_name`, `identity_source`
   and the `speaker_identity_event` count are unchanged for every speaker. The catchup phase is
   asserted separately: it only produces what the normal matcher produces.
3. `test_vpu_rematch_reviews.py`: disagreement → `rematch_disagrees` with the candidate; raw
   cosine 0.60 against threshold 0.75 → `low_confidence`. This is the **#674 trap**: the test
   feeds an OpenSearch `_score` of 0.80, which is raw 0.60, and asserts a review. It is red if
   anyone compares the score unconverted. A blocked candidate is never proposed. Re-running the
   phase creates no duplicate rows.
4. `test_vpu_outlier.py`: a human-linked member at raw cosine 0.30 to its profile gets review
   `outlier` and keeps its label.
5. `test_vpu_low_quality.py`: `quality` below the floor → not written, review `low_quality`, and
   the profile rebuild excludes it (it has no v5 document).
6. `test_vpu_media_missing.py`: a missing object → `skipped_media_missing`. Every DB row, name and
   link stays. A profile left with no member vectors is `needs_sample`. A review is created only
   for speakers with an identity.
7. `test_vpu_resume_from_cursor.py`: crash after (b) and before (c), then re-run. The same file is
   reclaimed, there are no duplicate documents, totals stay exact, and the cursor is monotonic.
8. `test_vpu_cursor_no_offset.py`: an AST check that no statement in `services/voiceprint_upgrade/`
   or `repository.py` uses `.offset(` or `OFFSET`; plus the statement-count assertion that one
   step issues a bounded number of queries independent of the speaker count (no query per row).
9. `test_vpu_engine_errors.py`: the §1.3 table, one case per status. `FAILED_PRECONDITION` pauses
   the run and writes nothing.
10. `test_vpu_pacing.py`: `throttle_pct = 25` and busy 4 s → countdown 12 s; 100 → 0;
    `RESOURCE_EXHAUSTED` uses `retry_after` and does not increment `attempts`.
11. `test_vpu_finish.py`: a verify mismatch never deletes the legacy indexes. Success deletes all
    three and asserts they are absent.
12. `test_voiceprint_upgrade_session_lifetime.py`: on the tracker pattern, the engine and
    OpenSearch stubs report depth 0, and ≥ 2 scopes open per step.
13. **The guard tests stay green:** `test_fanout_dispatch_payload_guard.py`,
    `test_task_routes_complete.py`, `test_lite_mode_queue_consumers.py`,
    `test_ws_event_quarantine_discipline.py` (a new allowlist row with its reason),
    `test_speaker_identity_source_discipline.py`, `test_cosine_conversion_discipline.py`,
    `test_voiceprint_average_sites_honour_file_consent.py` (no new averaging site), and
    `scripts/audit-session-lifetime.py`.
    - If the audit has **no detector for `engine_client` calls**, add one in its own commit, with
      a must-fire and a must-stay-clean self-test case, and verify it by mutation (delete the name
      and the self-test breaks). L2-F may have added it already; the first lane to merge owns it.

**Pending wave:** the GE rehearsal (§9).

### 4.6 Commands

```bash
cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/LE-B
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_vpu_*.py \
  backend/tests/unit/test_voiceprint_upgrade_session_lifetime.py backend/tests/unit/test_fanout_dispatch_payload_guard.py \
  backend/tests/unit/test_task_routes_complete.py backend/tests/unit/test_lite_mode_queue_consumers.py \
  backend/tests/unit/test_ws_event_quarantine_discipline.py backend/tests/unit/test_speaker_identity_source_discipline.py \
  backend/tests/unit/test_cosine_conversion_discipline.py backend/tests/unit/test_voiceprint_average_sites_honour_file_consent.py
scripts/run-backend-tests.sh --throwaway-db backend/tests/unit/test_vpu_resume_from_cursor.py backend/tests/unit/test_vpu_cursor_no_offset.py -v
python3 scripts/audit-session-lifetime.py --selftest && python3 scripts/audit-session-lifetime.py
scripts/safe-precommit.sh run --files <every touched path>
```

### 4.7 Commits

1. `feat(engine): add the batched Embed client call`
2. `feat(voiceprint): scope the upgrade from the legacy index and the privacy policy`
3. `feat(voiceprint): re-embed one file per step through the engine`
4. `feat(voiceprint): rebuild profiles and clusters from migrated voices`
5. `feat(voiceprint): re-check machine identities into review items`
6. `feat(voiceprint): verify, delete the legacy indexes and notify`
7. `feat(voiceprint): add the upgrade queue, continuation task and watchdog`
8. *(if needed)* `feat(audit): detect engine calls inside a database session`

---

## 5. LE-C1: admin and user API, review actions

### 5.1 Why

The UI must be thin (`frontend/CLAUDE.md`, "fat backend"): ETA, percentages, labels and
permissions are computed here. The review actions change identities, so they must go through the
existing identity and cleanup services, never through a new write path.

### 5.2 Fixed signatures (LE-B implements `control.py`; LE-C1 may stub it until LE-B merges)

```python
# services/voiceprint_upgrade/control.py
def status(db) -> RunStatus            # state, phase, per-phase done/total, rate_per_min (last 15 min,
                                       # from item updated_at), eta_s, throttle_pct, totals, pause_reason,
                                       # legacy_kind, engine_fingerprint, started_at, finished_at
def pause(db, *, user_id: int) -> RunStatus
def resume(db, *, user_id: int) -> RunStatus      # enqueues one step (lease guards duplicates)
def stop(db, *, user_id: int) -> RunStatus        # sets state; the step in flight sees it and leaves items pending
def set_throttle(db, *, user_id: int, pct: int) -> RunStatus
def banner(db, *, viewer) -> BannerStatus         # state, percent, my_open_reviews (owner scope; org admins: org)
```

### 5.3 Endpoints

| Route | Who | Notes |
|---|---|---|
| `GET /api/admin/voiceprint-upgrade` | admin (read), super_admin | `RunStatus` |
| `POST /api/admin/voiceprint-upgrade/{pause,resume,stop}` | super_admin | audit event through `audit_logger` admin-action pattern, details = action only |
| `PUT /api/admin/voiceprint-upgrade/throttle` | super_admin | `{pct: 5..100}`, 422 outside |
| `GET /api/admin/voiceprint-upgrade/export.csv?kind=skipped\|review` | super_admin | **streamed**, cursor-paged through `repository.review_csv_page`; columns: speaker uuid, file uuid, status/reason, confidence (raw cosine), created_at. No names, no titles, no transcript text |
| `GET /api/voiceprint-upgrade/banner` | any user | `BannerStatus`; `state = none` once complete for more than 7 days (the banner stops) |
| `GET /api/speaker-reviews?cursor=` | owner; an org admin sees the org's | cursor `(created_at, id)`; each item gives the speaker uuid, file uuid, the file title through the existing redacted read helpers, the current and candidate profile names (redacted by `redact_view` / `hide_machine_identities` when the file's voiceprints are off), `confidence`, `reason`, and a snippet URL from the **existing** speaker-preview route (`resolve_playback`; no new media path) |
| `POST /api/speaker-reviews/{uuid}/resolve` | owner or org admin of the file | `{action: keep\|accept\|unlink}`; 409 if already resolved; 404 for no access (never 403, so it is not an existence oracle) |

Review actions (`services/voiceprint_upgrade/review_actions.py`; **each one existing service, no
new write path**):

| Reason | keep | accept | unlink |
|---|---|---|---|
| `rematch_disagrees` | `record_human_identity(origin="voiceprint_upgrade_review", keep_recorded=True)`: a person confirmed the current identity | the existing assign-profile service (the one `assign-profile` calls; it honours the blacklist, `lift_profile_blacklist` is **not** used, and a block → 409 with a fixed message), then `reconcile_speaker_impact` | `speaker_identity_moves.unlink_from_profile` + reconcile |
| `low_confidence`, `outlier`, `media_missing` | as above | not offered (400) | as above |
| `low_quality` | dispatch `voiceprint_upgrade.reembed_speaker` (interactive priority; it writes the vector only if `quality ≥ floor` again; otherwise the review stays open with `resolution = NULL` and the UI says "voice too unclear") | not offered | unlink, then dispatch the re-embed |

- Every resolution sets `resolved_at`, `resolved_by_user_id` and `resolution` in the same commit
  as the identity change.
- A review whose speaker was deleted is resolved `gone` by the FK cascade's absence on read: the
  list query joins `speaker`.

#### 5.3.1 As built (LE-C1, 2026-12-05): what changed from the table above, and why

- **The API says what a person may answer.** Each review item carries `actions` (exactly what
  the resolve route accepts now) and a `note` (`proposal`, `single_window`, `voiceprints_off`,
  or null). One function decides both (`review_queue.situation`), used by the list and by the
  resolve route, so the UI never offers a button the server refuses.
- **A fourth action, `reembed`, replaces "keep dispatches the re-embed".** The re-embed task only
  acts on an OPEN `low_quality` review (LE-B's gate), so "keep" could not both close the review
  and re-embed. `reembed` queues `voiceprint_upgrade.reembed_speaker` and leaves the review open
  (the task closes it as `kept` when a vector lands); `keep` confirms and closes. A person whose
  voice stays too unclear therefore always has a way out (`keep` or `unlink`) instead of a retry
  loop.
- **Single-window voices (quality `None`).** The run stores the quality as the review's
  `confidence`; a single window has none and would come back the same from every re-embed. Such a
  review is offered `keep` (and `unlink` when linked) with `note = single_window`, never
  `reembed`. `keep` confirms the current identity (the voice stays without a v5 vector; the name
  survives); `unlink` removes it. LE-C2 shows the note as "This voice has too little clear speech
  to check again. Keep the current name or unlink it."
- **`unlink` on `low_quality` does not dispatch a re-embed** (the review is closed by then, so the
  task's gate would refuse it, and an unlinked unclear voice gains nothing from one).
- **`keep` records exactly one identity event**: `record_human_identity` is called without
  `keep_recorded` (with it, an already-human speaker writes no event). For a
  `rematch_disagrees`, keep also records the candidate as refused (`record_unassignment`,
  `rejected_by_user`, the verify-reject rule) so no automatic path proposes it again. A speaker
  with no visible identity (a catch-up proposal, an unnamed unclear voice) has only its question
  closed: there is nothing to confirm, so no event.
- **`accept`** uses `SpeakerMatchingService.assign_speaker_to_profile`, extended with
  `origin=` and `override_unassignment=False` (the `assign-profile` route keeps its lift). A
  blocked candidate is refused before anything is written (409, fixed message). The candidate
  must still exist in the file's tenant (409 otherwise).
- **`unlink`** is the unassign rule: `detach_from_cluster` from the profile's promoted clusters,
  `unlink_from_profile`, the profile blacklist, then `reconcile_speaker_impact`.
- **Tenant.** A person sees their OWN reviews of the active tenant, and an org admin also the
  organization's (`ReviewScope.tenant_scoped`, used by the banner count too). A review outside
  that is the same 404 as a missing one. A held file answers the standard hold 409 before any
  write. A support grant is refused on `/speaker-reviews`.
- **Voiceprints off** for the file: candidate, score and a machine-made current link are
  withheld; `accept` and `reembed` are not offered.
- **CSV export** reads each page in its own short session (`_db.session_scope`) after closing the
  request session (audit H4, `test_streaming_routes_release_db_session`).
- **Profiles**: the profile list gains `voice_state`.

### 5.4 Files

- `backend/app/api/endpoints/voiceprint_upgrade.py`, `speaker_reviews.py`, registered in the
  router.
- `backend/app/api/endpoints/voiceprint_upgrade_wire.py` (as built: the wire models import the service vocabulary, which `app.schemas` may not; §5.3.1).
- `services/voiceprint_upgrade/review_actions.py`.
- `backend/openapi.json`, regenerated with `scripts/generate-openapi.py --write`.
- `frontend/src/lib/api/generated/openapi.d.ts`, regenerated with `npm run generate:api-types`.
- `services/speaker_identity_detail.py`'s origin vocabulary already has the LE-B entry.

### 5.5 Tests (red first)

- `tests/api/test_voiceprint_upgrade_admin_api.py`:
  - each route's role matrix (user 403, admin read-only, super_admin write);
  - throttle bounds;
  - the CSV streams with no names (assert that no seeded name or title appears in the bytes);
  - pause/resume/stop transitions are idempotent.
- `tests/api/test_speaker_reviews_api.py`:
  - owner sees only own; org admin sees org; another user gets 404;
  - redaction when voiceprints are off (the candidate name is hidden);
  - `accept` on a blocked candidate → 409, and nothing changes;
  - each action writes exactly one `speaker_identity_event` (red first);
  - a double resolve → 409.
- `tests/unit/test_review_actions_use_existing_services.py`: patch the assign, unlink, reconcile
  and `record_human_identity` call sites and assert they are called. An AST check that
  `review_actions.py` assigns no speaker column directly (the discipline gate covers this too).
- `scripts/generate-openapi.py --check` and `npm run check:api-types` (in `frontend/`).

### 5.6 Commits

1. `feat(voiceprint): add the voiceprint upgrade admin API`
2. `feat(speakers): add the speaker review queue API and actions`
3. `chore(api): regenerate the OpenAPI schema and frontend types`

---

## 6. LE-C2: frontend (admin page, banner, review queue, `needs_sample`)

### 6.1 Read first

- `frontend/CLAUDE.md`: "thin frontend", theming (both rules), i18n (all four traps),
  "Verify UI changes in a browser", and the bundle budget.
- `frontend/src/components/settings/CLAUDE.md`: Data & Storage tabs, aliases (`dataTabFor`,
  `aliasIdsOf`), the lock rule (`locked={!isSuperAdmin}`, no API calls while locked).
- `frontend/src/components/speakers/CLAUDE.md` and `InboxTab.svelte`, `SpeakerInboxItem.svelte`,
  `SpeakerPreviewPlayer.svelte`.
- `src/routes/+layout.svelte` (the lazy `ErasureRequestBanner` pattern).
- `src/lib/notifications/{types,display,titles,progressFrame}.ts` and
  `src/lib/websocket/frameRouting.ts`.

### 6.2 Changes

1. **Admin page.** The "Speaker Embedding System" tab of Data & Storage becomes **"Voiceprint
   upgrade"**.
   - It is a new `VoiceprintUpgradeSettings.svelte`. The `embedding-migration` alias opens it, so
     deep links keep working.
   - It shows state, phase progress bars, rate and ETA (preformatted by the API), and counts by
     skip reason and review reason, with the throttle slider, pause/resume/stop, the CSV export
     links and the engine fingerprint.
   - Admins see it locked; super_admins operate it.
   - Live updates come from the WS frame `voiceprint_upgrade_progress`, with a 30 s poll fallback
     while the tab is visible.
   - `EmbeddingMigrationSettings.svelte` and `EmbeddingConsistencySettings.svelte` are **left in
     place** (they are LE-E's to delete) but unlinked from the tab.
2. **Banner.** `VoiceprintUpgradeBanner.svelte` is lazy-loaded in `+layout.svelte` like
   `ErasureRequestBanner`.
   - It is fetched once on app load from `/api/voiceprint-upgrade/banner` and refreshed on the WS
     frame.
   - It is dismissible per session (`sessionStorage`).
   - Copy (master §5.3): "Speaker voice matching is being upgraded: {percent}% done. Transcripts,
     search and playback work as usual. Automatic speaker suggestions resume as each voice profile
     finishes. {count} speakers need your review."
   - The link opens the review queue.
3. **Review queue.** A "Voice review" section in `InboxTab.svelte`, above the existing items,
   rendered only when there are open reviews.
   - A row per item shows the speaker, the file title, the reason (a sentence per reason), the
     current identity, the candidate with its confidence as a percentage (the API sends the
     display string), the existing `SpeakerPreviewPlayer` for the snippet, and the actions
     (Keep current / Accept candidate / Unlink), shown only when the API says the action is
     offered.
   - It uses cursor paging ("Load more").
   - A 409 shows its fixed message as a toast.
4. **`needs_sample`.** A profile card (`ProfilesSection.svelte`) shows a muted chip "Add a
   recording to re-enable voice matching" when `voice_state == 'needs_sample'`. The API already
   exposes `voice_state`; LE-C1 adds it to the profile schema if it is missing.
5. **Notifications.** New types `voiceprint_upgrade_progress` / `voiceprint_upgrade_complete` in
   `lib/notifications/*` and `frameRouting.ts`, admin-only, aggregate. The old
   `embedding_consistency_*` types stay until LE-E.
6. **i18n.**
   - Every new key goes into all **12** locales, actually translated. `ar` is RTL and is checked in
     the browser.
   - The keys live under `voiceprintUpgrade.*` and `speakers.review.*`.
   - The reason and action keys are a template family (`speakers.review.reason.${reason}`), so
     `check:i18n`'s unused-key check understands them. The values match `vocab.py`, and a vitest
     test asserts the family covers every enum value from the generated OpenAPI enum.
   - Settings-search entries are added only for text the page renders.

### 6.3 Tests (red first)

Vitest:

- `VoiceprintUpgradeSettings.test.ts`: the lock rule, with **no fetch while locked** (spy); the
  buttons call the right endpoints; ETA and percent are rendered from the API strings and not
  computed.
- `VoiceprintUpgradeBanner.test.ts`: hidden when `state = none`; dismiss persists for the session;
  the review count links.
- `InboxTab.review.test.ts`: the actions shown follow the API's offered list; a 409 toast; paging.
- `ProfilesSection.needsSample.test.ts`.
- `reviewReasonKeys.test.ts`: the template family covers the enum.

Commands:

```bash
cd frontend && npm run check && npm run build && npm run test -- <the five files> && npm run check:i18n && npm run test:audit
```

Then `scripts/safe-precommit.sh run --files <paths>`.

**Pending wave:** the browser check, light and dark, en and ar, on `DISPLAY=:11` against the ME
rehearsal stack, with screenshots under `docs/benchmark-results/v080/waveE/ui/`.

### 6.4 Commits

1. `feat(frontend): add the voiceprint upgrade admin tab`
2. `feat(frontend): add the voiceprint upgrade banner`
3. `feat(frontend): add the voice review queue to the speaker inbox`
4. `feat(frontend): show profiles that need a new voice sample`
5. `feat(i18n): add voiceprint upgrade copy in all locales`

---

## 7. LE-D: upgrade wiring

### 7.1 Why

Detection must be automatic and idempotent across replicas. New uploads must produce community-1
vectors through the engine from day one. Maintenance jobs that would misread a half-filled v5 (a
consistency "repair" with the legacy extractor, Re-cluster All) must stand down during the run.
Admins need an upgrade guide that says plainly that there is no rollback.

### 7.2 Read first

- `backend/app/db/CLAUDE.md` "Startup work and replicas" and `utils/boot_once.run_once_per_boot`.
- `app/startup/maintenance.py` (the elected-dispatch shape, e.g. `_run_thumbnail_migration`).
- `services/voiceprint_extractor.py` (the seam built for exactly this swap).
- Every caller of `SpeakerEmbeddingService` / `native_embedding_client`:
  `rg -l 'speaker_embedding_service|native_embedding_client|SpeakerEmbeddingService' backend/app`.
  Today that is 14 modules; the ones owned by L3-D1 (`transcription/diarizer_native.py`,
  `model_manager.py`) are not touched here.
- `tasks/speaker_embedding_consistency.py` (the beat check), the recluster endpoint and service
  entry, and `docs-site/docs/operations/upgrading-to-0-7-0.md` for the guide's shape.

### 7.3 Changes

1. **Detection** (`app/startup/maintenance.py`). `_run_voiceprint_upgrade_detect` is elected with
   `run_once_per_boot("voiceprint_upgrade_detect")`:
   - if v5's `_meta.migrated_from` is non-null **or** any legacy speaker index exists, **and** no
     run exists in `complete` state, then `repository.create_run_if_absent` and dispatch one
     `voiceprint_upgrade.step`;
   - a fresh install (`migrated_from` null and no legacy index) creates nothing;
   - add a row to the startup table and to `test_startup_elections.py`.

   (DV-3: `media_file.embedding_mode` is not a detection input.)
2. **Engine extractor.**
   - `EngineVoiceprintExtractor` implements `VoiceprintExtractor` on top of LE-B's
     `embed_file.run_embed`, at `priority=INTERACTIVE` and with the object key as the source.
   - The protocol's input changes from `audio_path` to `AudioSource(bucket, key,
     audio_stream_index)`, since the engine reads object storage. Callers pass the file's
     `storage_path` and drop the scratch-WAV step that existed only for the in-process model.
   - `get_voiceprint_extractor()` returns it.
   - Route the remaining in-scope callers through it or through `embed_file`:
     - `speaker_embedding_task`;
     - `speaker_embedding_reassignment_task` (segment add/remove becomes "re-embed the speaker
       from its current segments", which is simpler and exact; the weighted-add arithmetic is
       deleted);
     - `transcription/embeddings.py`'s post-stage path;
     - `speaker_profiles.py` and `speaker_profiles_matching.py` (on-demand extraction);
     - `app/scripts/batch_speaker_matching.py`.
   - `voiceprint_facts` records `backend="ot-engine"` and the fingerprint.
   - The inline-centroid path (engine diarization `centroids`) is unchanged: it already writes
     community-1 vectors through the alias.
3. **Write guard.**
   - `bulk_add_speaker_embeddings*` / `add_speaker_embedding` / `store_profile_embedding*` take
     the producing fingerprint and refuse (log an ERROR, return a refusal; never raise into a
     request) when it differs from v5 `_meta.model_revision`, cached 60 s.
   - This stops a stray legacy producer (the PyAnnote fallback before L3-D1 lands) from mixing
     spaces.
   - The per-file voiceprint stage then returns `{"status": "skipped"}` for that step, not
     `success` (post-processing status rule).
4. **Maintenance guards while a run is open:**
   - `speaker_embedding_consistency_check` returns `{"status": "skipped", "reason":
     "voiceprint_upgrade_running"}`;
   - Re-cluster All and `batch_recluster` refuse with 409 and a fixed sentence (i18n key added
     by LE-C2: `speakers.recluster.blockedDuringUpgrade`);
   - `speaker_profile_sync_task` runs (it rebuilds from v5, which is correct);
   - the voiceprint orphan sweep runs (it only deletes documents with no row);
   - voiceprint retention runs (P3 covers its race).

   The guard is one predicate, `voiceprint_upgrade.repository.open_run(db) is not None`, behind a
   function `upgrade_in_progress(db)` in `control.py`.
5. **Release-test interface.**
   - `scripts/release-tests/test-upgrade.sh` gains phase **11c "voiceprint upgrade"**: on the
     upgraded stack it waits (bounded, `timeout`) for the run to reach `complete` on its short
     corpus, then asserts that names survive (`fc_snapshot_speaker_names` diff), that only
     `speakers_v5` exists, and that the alias points at it.
   - For a TO version ≥ 0.8.0, the rollback tail (phases 13–17) skips its speaker-index
     assertions with a recorded `not_offered` line (owner ruling: no rollback).
   - Read `scripts/release-tests/CLAUDE.md` first; `selftest-rollback-fault-injection.sh` must
     stay green.
6. **Docs:**
   - a new `docs-site/docs/operations/upgrading-to-0-8-0.md` "Voiceprint upgrade" section: what
     happens, what works meanwhile (master §5.3), throttle advice, how long it takes (the ME
     numbers, filled in by the coordinator after ME), the review queue, **no rollback** (take
     `./opentr.sh backup` / `opentranscribe.sh backup` plus an OpenSearch snapshot before
     upgrading; the product offers no downgrade path), and `needs_sample`;
   - a release-notes entry;
   - the roadmap edit of D13 (strike "rollback demonstrated", add "voiceprint upgrade rehearsal
     (GE)") in `docs-site/docs/developer-guide/roadmap.md`;
   - a new nested note in `backend/app/services/voiceprint_upgrade/CLAUDE.md` (phases, invariants
     P1–P6, the alias timeline, and "the upgrade is not a post-processing task").

### 7.4 Tests (red first)

- `test_voiceprint_upgrade_detection.py`:
  - fresh → no run (red if detection keyed on `embedding_mode` or created a run);
  - legacy → one run;
  - two replicas → one run (partial unique index; `--throwaway-db`);
  - a `complete` run → nothing.
- `test_engine_voiceprint_extractor.py`: passes the object key, `INTERACTIVE`, and the §1.4
  windows. `Voiceprints.dims == 256` and `backend == "ot-engine"`.
- `test_speaker_write_fingerprint_guard.py`: a mismatched revision is refused; the matching one
  is written.
- `test_maintenance_guards_during_upgrade.py`: the consistency check skips; recluster returns 409.
- `test_file_provenance_hooks.py` and `test_pipeline_execution_matrix.py` stay green.
- `test_release_upgrade_phase_11c.py`: a static scan in the style of
  `test_opentr_bench_gates.py`. Phase 11c exists, its wait is wrapped in `timeout`, and the
  rollback tail records `not_offered` for TO ≥ 0.8.0.

### 7.5 Commits

1. `feat(voiceprint): start the voiceprint upgrade at boot when a legacy index exists`
2. `feat(voiceprint): extract voiceprints through the engine`
3. `fix(search): refuse speaker vectors from another embedding model`
4. `feat(voiceprint): hold consistency repair and re-cluster during the upgrade`
5. `test(release): rehearse the voiceprint upgrade in the upgrade scenario`
6. `docs(operations): document the v0.8.0 voiceprint upgrade`

---

## 8. LE-F: the GE rehearsal harness

### 8.1 Why

GE is a gate. It must be repeatable by a command, not a hand-run checklist (rule "never hand-roll
a check"). It proves what `test-upgrade.sh` phase 11c does not:

- scale (a library of N hours);
- a copy of real data;
- v3 as well as v4;
- a forced worker stop;
- the throttle's effect on interactive jobs;
- migrated-vs-inline cosine;
- throughput.

Phase 11c proves the shipped upgrade path on the published image. These are separate claims, and
neither harness re-does the other's builds: the rehearsal reuses the images the wave already
built (`./opentr.sh build` output, `pull_policy: never`).

### 8.2 Files

- `scripts/voiceprint-upgrade-rehearsal.sh`: a header, `--help`, `set -euo pipefail`, and
  shellcheck-clean. Subcommands:
  - `seed-copy --fresh <name> --from-live` uses `./opentr.sh backup` → `./opentr.sh restore
    --fresh <name>`, `mc mirror --overwrite=false` live → fresh, read-only on the source, plus an
    OpenSearch snapshot of `speakers*` restored into the fresh cluster through
    `opensearch_snapshot.py`'s repository. It asserts the source is never written: it records the
    live `_cat/indices` and MinIO object counts before and after.
  - `seed-corpus --fresh <name> --hours N --from-version v0.7.0` uploads AMI+ICSI meetings from
    `/mnt/nas/datasets/speech/MANIFEST.tsv` to a v0.7.0 fresh stack (a `git worktree` of the tag)
    until N hours, waits for completion with a bounded wait, and names a deterministic subset of
    speakers by API so there are human labels to preserve.
  - `make-v3 --fresh <name>` converts a seeded v4 copy into a v3 one:
    1. it creates `speakers_v3` (512-d);
    2. it writes, for every speaker, profile and cluster document, a **synthetic** unit vector
       (seeded RNG) with the same metadata;
    3. it points the alias at v3 and deletes v4.

    This is legitimate because the migration never reads legacy vector **values**, only which
    documents exist (P1/P2). The script header says so.
  - `snapshot --fresh <name> --out <dir>`: per-speaker display name, profile link,
    `identity_source`, `suggested_name`, the review count, the item status counts, the index
    list, and the alias target.
  - `measure --fresh <name> --out <dir>`: run state polling (bounded), throughput samples, and an
    interactive-job probe (§9.3).
  - `force-stop --fresh <name>`: `./opentr.sh restart-backend --fresh <name> --only
    celery-cpu-worker`. This is a container restart through the script. It never signals a
    process.
  - `compare --before <dir> --after <dir>`: the GE assertions (§14) as exit codes, plus a JSON
    report.
- `scripts/voiceprint_upgrade_rehearsal/` holds the Python helpers (`compare.py`,
  `inline_cosine.py`). `inline_cosine.py` submits ≤ 20 rehearsal files to the engine with
  `asr.family = external` (the stored transcript, `return_centroids = true`). It maps `SPEAKER_XX`
  to stored speakers by maximum time overlap, then reports the cosine between each centroid and
  the speaker's v5 vector. Nothing is written to the DB.
- Tests in `backend/tests/unit/test_voiceprint_upgrade_rehearsal_compare.py`:
  - `compare` fails on a planted renamed speaker, a planted machine identity change with no review
    row, a planted leftover `speakers_v4`, and a planted lost item after a forced stop (red
    first);
  - `--help` works for every subcommand.

### 8.3 Commits

1. `feat(scripts): add the voiceprint upgrade rehearsal harness`
2. `test(scripts): prove the rehearsal comparison fails on planted regressions`

---

## 9. ME: the coordinator rehearsal session (GPU 1; GPU 2 only if idle)

### 9.1 Preconditions

- LE-A..D and LE-F are merged into `release/v0.8.0`.
- The Wave E sweep (§13) is green.
- The engine image is built once by the wave and reused.
- `nvidia-smi` is recorded. No GPU-0 reference appears anywhere.
- No other measurement session (M0, M0-N, M5, SE-W0, TS timing) overlaps.

### 9.2 Runs (each on its own `--fresh` stack with `--gpu-device 1 --no-bindmount`)

| Run | Data | Proves |
|---|---|---|
| R0 | an empty fresh v0.8.0 install | no run is created; only `speakers_v5` and the alias exist |
| R1-v4 | `seed-copy --from-live`: a **copy** of the live dev library (record N_live hours = `SUM(duration)` of completed files) | data preservation on real data, v4 |
| R2-v4 | `seed-corpus --hours 50`, on v0.7.0 | throughput and inline cosine on a known corpus |
| R3-v3 | R2's copy after `make-v3` | the v3 path, which was never live here |
| R4 | R2 again with `force-stop` at ~30% and again during rebuild_profiles_1, plus one engine container restart through `./opentr.sh` during an embed phase | resume loses no work |
| R5 | R2 at throttle 25 (the default) with the interactive probe, then at throttle 100 | the ≤ 10% slowdown at the default; maximum throughput |

### 9.3 Measurements

- **Throughput:**
  - library-hours migrated per wall-hour, overall and per phase;
  - speakers per minute;
  - median and p95 step time split into read, Embed and write;
  - engine `decode_first_audio_s`, `decode` and GPU ms per item from `stage_timings`.

  Each is reported at throttle 25 and at 100.
- **Interactive probe:** the 0.5 h ladder file (`benchmark/test_audio/0.5h_1899s.wav`) is uploaded
  three times with no upgrade running, then three times while R5 runs at throttle 25. The median
  end-to-end time to `completed` is compared. **Pass: ≤ +10%.**
  - The **live** leg cannot run in Wave E, because live is Wave 4. It is recorded `deferred to
    M5`, and M5 adds one mixed-load row with an upgrade running at the default throttle (DV-5).
- **Inline cosine:** run `inline_cosine.py` on 20 R2 files. Record the p1, p5 and median raw
  cosine against S4b's value from `parity_thresholds.json` (`ge.migrated_vs_inline_min`).
- **Extrapolation table:** wall time for 100 h, 1,000 h and 10,000 h libraries, at throttle 25
  and at 100. The provisional acceptance floor is **≥ 100 library-hours per wall-hour at throttle
  100 on the 3080 Ti**, so a 1,000 h library finishes in about 40 h or less at the default 25%.
  - The floor is provisional: if S4b/S12 (G0) show decode-bound numbers that contradict it, L0-G
    re-sets it in `parity_thresholds.json` (`ge.min_library_hours_per_hour`) **before** ME. ME
    then reports against the file, never against this paragraph.

### 9.4 Outputs

- `docs/benchmark-results/v080/waveE/README.md` (every number with its command, commit, stack
  name and the dataset citation for AMI/ICSI, CC BY 4.0).
- `ge-report.json` from `compare` per run.
- The UI screenshots (§6).
- The upgrade guide's "how long it takes" table, edited in the same commit:
  `docs(bench): record the Wave E voiceprint upgrade rehearsal`.

**After the session:** `./opentr.sh fresh-destroy <name> --yes` for every rehearsal stack, the v0.7.0
tag worktree removed, and `fresh-list` showing none of them.

---

## 10. LE-E: cleanup, dead-code audit, Alembic E2

### 10.1 Why

Owner ruling 6, and gate GE's last row: after LE-E, `rg` finds no v3/v4 symbol and only
`speakers_v5` exists. The list in master §5.5 is a **starting point**. The dead-code audit decides
what goes, because several modules are shared:

- `migration_pipeline.py` and `migration_progress_service.py` also serve the speaker-attribute
  (gender) migration;
- the consistency check's repair half is still useful against v5.

### 10.2 Step 1: dead-code audit (before any deletion; its report goes in the PR description)

1. Invoke the `dead-code-audit` skill over `backend/app` with the seed list below. It separates
   truly dead, test-only and over-exported code, with guards for decorators, Celery string names,
   `__all__` and dynamic imports. Celery task **names** and beat keys are string dispatch:
   resolve each one against `core/celery_routing.py`, `core/celery_beat.py` and
   `rg '"<task name>"'`.
2. **Seed list** (master §5.5 plus what this plan found):

   | Area | Items |
   |---|---|
   | Tasks | `embedding_migration_v4.py`, `_v4_scope.py`, `_v4_writer.py`, `_v4_finalize.py`, `speaker_embedding_migration.py` (normalisation), `combined_speaker_analysis_task.py`'s v4 half, `embedding_consistency_repair.py`'s `_v3_result_writer`/`_v4_result_writer`, `speaker_embedding_consistency.py`'s v3/v4 branches, `migration_pipeline.py` (only what no surviving task imports) |
   | Services | `embedding_mode_service.py`, `native_embedding_client.py`, `speaker_embedding_service.py` (if L3-D1 left any of it), `migration_lock_service.py`, `migration_progress_service.py` and `migration_admin_notify.py` / `migration_file_queries.py` (only if the attribute migration does not use them), `opensearch_service/aliases.py` (all of it: `migrate_to_alias_based_indices`, `_reindex_and_alias`, `swap_speaker_alias`, `get_active_versioned_index`, `get_write_index`, the dimension resolvers; the bootstrap keeps `alias_swap`), `indices.py` (`_restore_v3_from_backup`, `_ensure_versioned_speaker_index` for v3/v4, `create_speaker_index_v4`, `ensure_v4_index_exists`), `speaker_write.add_speaker_embedding_v4` / `bulk_add_speaker_embeddings_v4` → renamed to version-neutral names with every caller updated, `profiles.store_profile_embedding_v4` → the same, `speaker_maintenance.speaker_embedding_indices` → `[alias, v5]` |
   | Endpoints | `embedding_migration.py`, `combined_speaker_migration.py`, `migration_stop.py` (if only these use it), `speakers_debug.py`'s mode fields, `search_index_health.py`'s v3/v4 rows |
   | Core | `EMBEDDING_MODE_V3/_V4`, `PYANNOTE_EMBEDDING_DIMENSION`, `_V3`, `_V4`, `get_speaker_index_v3/_v4/_v3_backup`; `celery.py` include entries; `celery_routing.py` routes (`migrate_speaker_embeddings_to_v4`, `migration.normalize_embeddings`, `extract_v4_embeddings*`, `check_migration_status`, `finalize_v4_migration`); `celery_beat.py` entries that only served them; `constants.py` notification types; `settings_search.py` rows |
   | Startup | `_run_one_time_embedding_normalization`, `_dispatch_embedding_normalization`, the `ensure_v4_index_exists` row of the startup table |
   | Env | `USE_NATIVE_SPEAKER_EMBEDDINGS` (with the `env-audit` skill: `.env.example`, compose, docs) |
   | Scripts | `scripts/model_download/pyannote.py`, `backend/tests/unit/test_download_models_pyannote_plan.py` |
   | Frontend | `EmbeddingMigrationSettings.svelte` (+ `.policy.test.ts`, `.locked.test.ts`), `EmbeddingConsistencySettings.svelte` if v3/v4-only, `SpeakerAttributeBulkPanel.svelte`'s combined-migration part, the `lib/notifications/*` and `frameRouting.ts` types, `settingsModalStore.ts`, `settingsSearchIndex.ts`, and the 41 `en.json` keys under the migration/consistency namespaces, removed from **all 12** locales |
   | Docs | `docs-site/docs/configuration/embedding-migration.md`, `developer-guide/speaker-index-aliases.md` (rewritten as the single-index page), the v3/v4 and rollback passages in `operations/runbooks.md`, `backup-restore.md`, `developer-guide/{architecture,diarization-internals,privacy-controls-internals,testing,full-test-matrix,releasing}.md`, `features/speaker-diarization.md`, `user-guide/admin-search-and-data.md`, `configuration/environment-variables.md`; the nested notes `services/speaker_matching/CLAUDE.md` ("two backends, one model" is replaced by a short "one model, from the engine"), `services/search/CLAUDE.md` (the `speakers → v3/v4` line), `tasks/CLAUDE.md`, `services/CLAUDE.md`, `core/CLAUDE.md`, `models/README.md`, `services/README.md`, `tasks/README.md` |
   | Tests | every test whose only subject is deleted code, **plus** its `backend/tests/audit-allowlist.txt` lines in the **same commit** (named: `backend/tests/test_embedding_migration_integration.py`, health plan §2); about 109 unit files mention the surface, and the audit's "test-only" bucket says which go |

3. The output is a table with columns symbol, verdict (dead / test-only / used-by-survivor),
   evidence, and action. **A used-by-survivor verdict is never deleted.** It is refactored to
   version-neutral form or left with a reason.

### 10.3 Step 2: deletions (one commit per area, each one green on its own unit tests)

- The **consistency check survives as a single-index job.** Its "missing vector" repair calls
  LE-B's `embed_file` (one implementation). Its fan-out keeps the payload rule. Its v3/v4 writers
  are deleted.
- Each deletion commit removes the code, its tests and their allowlist lines, then runs
  `python3 scripts/audit-tests.py backend/tests` (a stale allowlist entry fails it) and
  `cd frontend && npm run check:i18n`.
- Rename the `_v4`-suffixed writers to `add_speaker_embedding`, `bulk_add_speaker_embeddings` and
  `store_profile_embedding`. Any file list in `test_cosine_conversion_discipline.py` and
  `services/search/CLAUDE.md`'s read-site table are updated in the same commit.

### 10.4 Step 3: Alembic E2 (`v<NNN>_drop_legacy_voiceprint_state`; one migration lane at a time)

- `ALTER TABLE media_file DROP COLUMN IF EXISTS embedding_mode` (and its index, if any). Update
  `models/media.py` and `schemas/media.py`.
- `DELETE FROM system_settings WHERE key IN (…)`, with the **explicit list derived by the audit**.
  It includes `embedding_normalization_done`, and no `LIKE` pattern is used. Every key is named in
  the docstring.
- The upgrade tables are **kept** (read-only history for support; they are dropped in v0.9.0).
- The detection arm keys on the **absence** of `media_file.embedding_mode` together with the
  presence of `voiceprint_upgrade_run`, in the shape of `v379`.
- The downgrade re-adds the nullable column only (its data is gone, and the docstring says so).
- **Guard:** the revision refuses to run (it raises with a fixed message) if an open
  `voiceprint_upgrade_run` exists. Code that can no longer read the legacy state must not ship
  over an install still migrating. Test: red on a seeded open run.

  A v0.8.x install that is still mid-upgrade when it receives the release carrying E2 stops at
  migrate. That is the intended outcome; the release notes say "let the voiceprint upgrade finish
  before updating past v0.8.0" (DV-6).
- Redis keys (`embedding_mode:cached_mode`, `embedding_migration:*`, `embedding_consistency*`,
  `normalize_embeddings_lock`) are deleted once by an elected startup step
  (`legacy_voiceprint_keys_cleanup`, with a done flag), because they are not schema. A row goes in
  the startup table.

### 10.5 Step 4: the gate `rg` (it becomes a ratchet test, not a one-off)

`backend/tests/unit/test_no_legacy_voiceprint_symbols.py` scans `backend/app`, `frontend/src`,
`scripts`, `docker-compose*.yml`, `.env.example` and `opentr.sh`. It fails on:

```
speakers_v3|speakers_v4|_v3_backup|EMBEDDING_MODE_V[34]|PYANNOTE_EMBEDDING_DIMENSION|get_speaker_index_v[34]
|embedding_mode|embedding_migration|migrate_speaker_embeddings_to_v4|extract_v4_embeddings|finalize_v4_migration
|swap_speaker_alias|USE_NATIVE_SPEAKER_EMBEDDINGS|native_embedding_client|EmbeddingMigrationSettings|embeddingMigration
```

- Exemptions are only for the frozen Alembic revisions, `CHANGELOG.md`, and the E2 revision
  itself, each with a reason. The test lives on, so the symbols cannot come back.
- Watch it fail before the deletions.

### 10.6 Commands and commits

```bash
cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/LE-E
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_no_legacy_voiceprint_symbols.py \
  backend/tests/unit/test_v<NNN>_migration_consistency.py backend/tests/unit/test_task_routes_complete.py \
  backend/tests/unit/test_startup_elections.py backend/tests/unit/test_cosine_conversion_discipline.py
python3 scripts/audit-tests.py backend/tests
cd frontend && npm run check && npm run check:i18n && npm run test -- <touched test files> && cd ..
scripts/safe-precommit.sh run --files <every touched path>
```

Commits:

1. `test(cleanup): fail on any legacy voiceprint symbol`
2. `chore(cleanup): remove the v3 to v4 embedding migration tasks and API`
3. `chore(cleanup): remove the embedding mode service and legacy alias code`
4. `refactor(search): rename the speaker writers without a version suffix`
5. `refactor(voiceprint): repair missing voiceprints through the engine`
6. `chore(cleanup): remove legacy voiceprint settings UI and copy`
7. `feat(db): drop the legacy embedding mode column and settings`
8. `docs(voiceprint): describe the single speaker index`

The dead-code audit table goes in the PR description. Pending wave: the full suite (§13).

---

## 11. Merge order

1. SE-A (search plan) → **LE-A**. LE-A re-derives the Alembic head at merge.
2. **LE-F**, any time; it touches no app code.
3. **LE-D**, then **LE-B**, then **LE-C1**, one at a time. Only LE-B and LE-C1 regenerate the
   OpenAPI schema. LE-B merges after LE-D only because both edit the startup table rows; if LE-D
   is late, LE-B goes first and LE-D rebases.
4. **LE-C2**, after LE-C1. It is the only UI lane merging in Wave E at that moment; locale files
   are one-lane-at-a-time (master §14.1).
5. Wave E sweep (§13) → **ME** (§9).
6. **LE-E** after ME passes and **L3-D1** has merged. It rebases on TS-A1/A2 (allowlist) and runs
   its Alembic E2 as the only migration lane in flight.
7. The wave sweep is re-run for LE-E's changes only, plus GE's last row (§14). Then tag.

## 12. Standards applied in Wave E and how each is checked

| Standard | Lanes | Check |
|---|---|---|
| Database: int PK inside, uuid outside; SQL only in `repository.py`; no query per row; cursor paging, never OFFSET; an index and a query-plan test per query; one session per request | LE-A, LE-B, LE-C1 | `test_voiceprint_upgrade_query_plans.py`, `test_vpu_cursor_no_offset.py`, statement-count assertions; review question |
| Session lifetime (three phases, no `db` across engine or OpenSearch) | LE-B, LE-D, LE-E | `audit-session-lifetime.py` (with the engine detector), `test_voiceprint_upgrade_session_lifetime.py` |
| Fan-out payloads (ids only) | LE-B, LE-E | `test_fanout_dispatch_payload_guard.py` |
| Cosine space, both directions | LE-B, LE-C1 | `test_cosine_conversion_discipline.py`, `test_vpu_rematch_reviews.py` (the #674 case) |
| Identity and label rules (never auto-relabel; helpers only) | LE-B, LE-C1 | `test_vpu_never_changes_a_label.py`, `test_speaker_identity_source_discipline.py`, the identity-event count assertions |
| Privacy (no resurrection; consent; declined files excluded from averages) | LE-B, LE-A | P1–P6 tests; the opus privacy review of LE-B; `test_voiceprint_average_sites_honour_file_consent.py` |
| API: thin handlers, no blocking (actions dispatch tasks), contract generated, frontend types generated | LE-C1, LE-C2 | `generate-openapi.py --check`, `npm run check:api-types`; review question |
| Svelte, i18n (12 locales), light/dark | LE-C2 | `npm run check`, `build`, `check:i18n`, `test:audit`; the untranslated test; browser check in ME |
| Docs before hand-rolling | all | the `Docs:` trailer; review question "is there an existing helper?" (window rule, reconcile, alias_swap, lease, the speaker-preview route: all reused) |
| Tests that can fail (red first) | all | the named red tests; `python3 scripts/audit-tests.py backend/tests` in the sweep |
| Celery routes and lite consumers | LE-B, LE-E | `test_task_routes_complete.py`, `test_lite_mode_queue_consumers.py` |
| Shell | LE-F, LE-D | the shellcheck hook; `--help`; static tests |
| Where files live and cleanup | all | lane cleanup pass; `git worktree list`; ME's `fresh-destroy` |
| GPU safety | ME | GPU 1 only (GPU 2 if idle); no kill; container restarts through `./opentr.sh` |

## 13. Wave E test sweep (coordinator, once, on the merged tree)

After LE-A..D and LE-F merge, before ME. This reuses the images the wave builds once; nothing is
rebuilt per suite:

```bash
cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/release-v0.8.0
scripts/safe-precommit.sh run --all-files
scripts/safe-precommit.sh run --all-files --hook-stage pre-push
python3 scripts/audit-tests.py backend/tests
./scripts/run-integration-tests.sh            # the pre-merge gate (unit/API, FIPS re-run, integration, schema drift)
(cd frontend && npm run check && npm run build && npm run test && npm run check:i18n && npm run test:audit)
```

- `run-integration-tests.sh` needs the dev stack, so the coordinator starts it with
  `./opentr.sh start dev`.
- If this wave shares its sweep window with Wave 2/3 lanes, this is the same single run: never a
  second suite run for Wave E.
- Reds go back to ONE lane as code work, and only the failing tests are re-run.
- After LE-E merges, the re-run is the targeted set (§10.6) plus `run-integration-tests.sh` once,
  because LE-E deletes widely. Green → tag `v0.8.0-wE` (annotated).

## 14. Gate GE (each row is a command exit code or a recorded number)

| # | Criterion | Evidence |
|---|---|---|
| GE-1 | R0: a fresh install creates no run; only `speakers_v5` + alias | `compare` R0 |
| GE-2 | R1–R3: **100%** of human-named speakers keep `display_name` and profile link | `compare` (snapshot diff) |
| GE-3 | No machine identity changed; every disagreement or low confidence has an open review row | `compare` (identity diff ⊆ none; review rows ⊇ the rematch log) |
| GE-4 | Migrated vs inline centroid (20 files): p1 raw cosine ≥ `ge.migrated_vs_inline_min` (S4b) | `inline_cosine.py` |
| GE-5 | Skipped items counted by reason and present in the CSV export | `compare` + CSV row count = DB count |
| GE-6 | R4: after the forced stops and the engine restart, item counts and v5 documents equal an uninterrupted R2 (by speaker uuid set), with no duplicates | `compare R4 vs R2` |
| GE-7 | R5: the interactive median is ≤ +10% at throttle 25; the live leg is recorded `deferred to M5` | `measure` |
| GE-8 | Throughput is recorded; ≥ `ge.min_library_hours_per_hour` at throttle 100; the extrapolation table is published | README |
| GE-9 | No erased voiceprint resurrected: R1 includes a planted GDPR voiceprint erasure **during** the run (through the real API), and its speaker has no v5 document at the end; the purge residual is 0 | `compare` + purge record |
| GE-10 | v3 rehearsal (R3) reaches `complete`; v3 512-d documents are never written to v5 | `compare` R3 + write-guard log count 0 |
| GE-11 | UI: admin page, banner and review queue checked in a browser, light/dark, en/ar | screenshots |
| GE-12 (after LE-E) | `test_no_legacy_voiceprint_symbols.py` green; on R2's stack rebuilt with LE-E, `_cat/indices/speakers*` lists only `speakers_v5` | test + command output |

Any GE failure blocks v0.8.0 (risk R7). #659 is closed as obsolete when GE-12 passes, and #845's
idea is recorded as delivered (v5 `_meta`).

## 15. Deviations from the master plan (for the owner and coordinator)

| # | Master says | This plan | Why |
|---|---|---|---|
| DV-1 | Alias moves at the end of phase 1 (§5.4); LE-D builds a "matching gate for unmigrated profiles" (§9) | The alias moves at the first v0.8.0 boot, with `_meta.migrated_from`; no matching gate code | No window in which 256-d engine vectors meet a 512-d or about-to-be-deleted index; "paused until migrated" falls out of absence; no dual read path to delete later |
| DV-2 | Dedicated queue with concurrency 1 | Dedicated queue `voiceprint-upgrade`, consumed by `celery-cpu-worker`; single flight enforced by the run lease | A worker flag doubles when a replica is added; the lease does not. No new container, so no change to compose, lite or the DB connection budget |
| DV-3 | Detection also when `media_file.embedding_mode` is non-null | Legacy index or `migrated_from` only | A file with a mode but no legacy vector has nothing to migrate; the query would need an index on a column E2 drops |
| DV-4 | The S4 "v4 same-space" optimisation (keep matching against the old index) | **Not built**, whatever S4 shows | It is a dual-mode read path (the thing the owner ruled out), and DV-1 removes the window it optimised |
| DV-5 | GE: live jobs not slowed by > 10% | The interactive leg in GE; the live leg moved to an M5 row | Live (Wave 4) does not exist when GE runs |
| DV-6 | Review reasons: 4 | Adds `low_quality` (from `Embed`'s `quality`); item `phase` and `file_order` columns; E2 refuses to run over an open upgrade | Master §4.5 routes low quality to review but the enum lacked it; one decode per file needs a file-level phase; E2 must not strand a mid-upgrade install |
| DV-7 | Lanes LE-A..LE-E (5) | LE-C split into C1 (API, sonnet/high) and C2 (UI, sonnet/medium); new LE-F (rehearsal harness) | The review actions change identities and need a backend-strength lane; GE needs repeatable tooling. Wave E becomes 7 lanes, so the master's total goes from 65 to 67 |
| DV-8 | Segment reassignment: weighted add/remove of one segment's embedding | Re-embed the speaker from its current segments through the engine | Exact rather than approximate, and one embed path |
| DV-9 | Embed proto per §4.5 (windows, no item grouping) | Requires `items[]`, `priority`, `job_id`, fingerprint, and `embed.items` in `Admin.Capacity` | Per-speaker pooling and quality must happen in the engine (one window rule); routed to L1-B, never hand-edited |

## 16. Open questions for the owner

- **O-1. The default throttle.** This plan uses 25% duty with backfill priority, so a 1,000 h
  library takes about 40 h at the provisional floor. The alternative is 50%, which halves the time
  at the cost of interactive headroom. Recommendation: 25%, and the guide tells admins to set 100%
  overnight.
- **O-2. Legal holds.** The finish step deletes the legacy vectors of held files after their v5
  vectors exist. Recommendation: classify voiceprint vectors as **derived, re-computable index
  data** (like the search index), not frozen content. Record that in
  `test_hold_freeze_coverage.py` with this reason, and rely on the mandated pre-upgrade OpenSearch
  snapshot as the preserved copy. The alternative is to keep the legacy documents of held files in
  a `speakers_legacy_hold` index until release, which reintroduces a legacy index.
- **O-3. Banner audience.** Master §5.3 shows the banner to all users while the run is open.
  Recommendation: keep it for every user, including users with no speakers yet, because it
  explains why speaker suggestions pause for new uploads. The open-review sentence appears only
  when the user's count is non-zero.
