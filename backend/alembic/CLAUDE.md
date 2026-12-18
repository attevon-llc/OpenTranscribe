# backend/alembic — writing a migration revision

## Purpose

Alembic is the sole schema authority (the legacy `database/init_db.sql` was removed in
v0.7.0). The 5-step change procedure (revision → model → schema → detection guard →
test both paths) lives in `app/db/CLAUDE.md` — **do not duplicate it here**. This file is about
authoring the revision file itself.

## ⚠️ PARALLEL BRANCHES — TAKE YOUR RESERVED NUMBER (table re-derived 2026-10-27)

Branches are worked in parallel, each in its own worktree. **Two branches that add
the same revision number MERGE CLEANLY** — different filenames means no textual conflict, so
nothing in the conflict list warns you. The fork exists only in the `down_revision` graph and
surfaces later as a failed `alembic upgrade head`, which in dev aborts backend startup and reads
as a broken stack rather than a bad merge. This has already happened **twice** (see "Renumbering
note 2" and "Renumbering note 3" in `app/db/CLAUDE.md`); the recovery is an hour of mechanical
renumbering across four places per revision.

| Work | Branch | Holds | **Take** |
|---|---|---|---|
| v0.7.0 data-safety cluster (#1091, the data-safety design notes) | `v070/dsafety-*` | v463 trash, v464 erasure grace index, v465 hidden media, v468 organization owner (v466 left unused); v462 is the identity-history branch's | the number your branch holds; chain after the derived head, it is re-chained at merge |
| v0.7.0 legal holds (the legal hold design notes) | `v070/legal-hold-operator` | v467 content hold authority | v467; chain after the derived head, it is re-chained at merge |
| v0.10.0 bring your own model and format (the v0.10.0 design notes) | `v0100/*` | v490 task assignment, v491 connection health + `provider_options`, v492 `usage_event.llm_config_id`; v493 template fields (re-chained after v492 at merge); v494 `media_file.source_kind`; v495 `user_llm_settings.is_enabled` (connection Disable/Enable) | the number your branch holds; chain after the derived head, it is re-chained at merge |
| #1132 privacy | `fu/p1132-*` (`fu/priv-l1`) | v498 voiceprint consent record, v499 data subject request + export | v498, v499; chained after v497 |
| Document ingestion | `feat/doc-ingestion` | v394–v399 (v394–v396 renumbered from v393–v395, see note 3) | not applicable to master: this branch already uses `v397`–`v399`, and `master` ALSO has a `v397` (`v397_add_platform_super_admin_link_authorized`) — a number collision to resolve when the branch merges |

The RAG / chat branch (`feat/rag-corpus-scale-403`, v390–v392) and the test-hardening branch
(`chore/test-suite-perf-and-quality-overhaul`, v389) have both **merged**; those branches no longer
exist. `master` has since moved well past them — use the derived head, not a branch table.

`master` itself published `v393_add_overlap_timing_columns` — the document-ingestion branch's
original `v393` collided with it exactly the way the paragraph above warns, and was renumbered.

The chain will be re-linearised at the final merge to `master`, so these blocks are a
coordination convenience rather than a guarantee — but observe them, because the cost of not
doing so lands on whoever merges last. **Derive the current head from the `down_revision` graph
(`scripts/release-tests/lib/alembic-head.py`), never from a number written in prose** — including
the one in the next section, which rots.

## Key files

- `versions/` — `v010_baseline` … the current head (count: `ls backend/alembic/versions/*.py | wc -l`;
  head: `python3 scripts/release-tests/lib/alembic-head.py backend`).
- `env.py` — takes its URL from `migration_database_url()` (owner role, honours `DATABASE_URL` and `POSTGRES_SSLMODE`), `target_metadata =
  Base.metadata`. No `compare_type`, no naming convention.
- `script.py.mako` — **stock alembic template**: it emits neither the `v###` id nor idempotent
  SQL. `alembic.ini`'s `script_location = alembic` is **cwd-relative** (run from `backend/`).
- `README.md` — prose; its range table stops at v373 (a rough map only) and it defers to the derived head.

## Conventions / patterns

- **Revision ids are descriptive, not hashes**: `v<NNN>_<snake_description>`, filename ==
  revision id. Pick the next free number, hand-write the file, and set the `revision` /
  `down_revision` string literals yourself. `alembic revision --autogenerate` produces a hash id
  and non-idempotent `op.add_column` — never ship its output as-is. (The runner widens
  `alembic_version.version_num` to `VARCHAR(128)` on every start to fit these names.)
- **All SQL must be idempotent.** Nearly every revision is raw `op.execute` (only the early
  `v010`–`v040` files use `op.create_table`/`add_column`/`create_index`; `v386`/`v387` merely name
  them in docstrings explaining why they don't); most use `IF NOT EXISTS`, and many wrap DDL in
  `DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM information_schema.columns …) THEN … END IF; END $$;`.
  Reason: the startup runner stamps *untracked* production DBs by schema fingerprint, so a
  revision routinely re-runs against a database that already has part of its changes. Read
  `v373` for the plain additive shape, `v371` for the guarded rename/backfill shape, and
  `v374` for a data-splitting backfill, and `v379` for a **pure data migration with no
  DDL at all** (its `RENAME_SQL` is a module-level constant so the consistency test can
  replay it against seeded rows; because it adds no schema, its detection arm keys on
  the *absence* of the old data rather than on a column).
- `downgrade()` mirrors with `DROP … IF EXISTS`. Repair revisions may deliberately implement
  only the additive half — say so in the docstring (see `v371`).
- **One downgrade in this chain destroys data, and it is deliberately untested.**
  `v382_scim_tokens.NARROW_SOURCE_CHECKS_SQL` (lines 111-112) runs
  `DELETE FROM group_mapping WHERE source NOT IN ('ldap','oidc')` and
  `DELETE FROM user_group_member WHERE source NOT IN ('manual','ldap','oidc')` before
  re-narrowing the CHECKs — scoped, and unavoidable if the old constraint is to be
  re-addable, but it silently deletes every `scim`-sourced membership, i.e. exactly the
  source `models/group.MEMBERSHIP_SOURCES_PROTECTED` says no pass may ever delete. There is
  **no downgrade test, and it must not be given one that executes** (a suite that ran it
  against the shared dev database would delete real provisioning rows — savepoint rollback
  covers the DB, but the deletion is the *point* of the statement, so a green test would be
  proof the data loss works). Resolving it is a **design decision** — refuse to downgrade
  while non-`manual` rows exist, or move them to `manual` instead of deleting — not a test
  to write. Same question applies to any future narrowing revision.
- **`v389_add_erasure_ledger`'s downgrade destroys compliance evidence.** `DROP TABLE
  erasure_ledger` is the correct mirror of its upgrade, and the revision's docstring says so
  out loud: running it after any erasure has occurred loses the Art. 30 record of it. The
  on-disk journal (`DATA_DIR/gdpr/erasure-journal.jsonl`) is what survives that, which is
  why the journal is not merely a nicety. Unlike `v382`'s, this downgrade IS executed by
  its consistency test — it destroys a table this branch created, not user data.
- Docstring first: **why**, which deployments are affected, and what "community edition"
  behaviour is. These docstrings are the change log for the schema.
- Core stays vendor-neutral: the CI seam guard greps for `clerk|stripe`. A migration mentioning
  them fails the build (`tests/unit/db/test_v373_migration_consistency.py` asserts this).

## Data migrations on protected audit tables

A migration that rewrites or deletes rows of a table in `app.db.audit_protection.PROTECTED_TABLES`
(v379 did, on `auth_config_audit`) runs under the maintenance setting
`opentranscribe.audit_maintenance`, which the runner and `alembic/env.py` set on every migration
connection (`app/db/migration_connection.py`) and which only the table owner may use. An idempotent
re-run that touches no rows needs nothing. Revisions before v453 predate the trigger.

## How it connects

- Every new revision **must** get a detection arm in `_detect_schema_version()`'s ladder
  (`app/db/schema_detect/`: a probe in the newest era module and an arm at the TOP of its
  `ARMS`), keyed on a marker column/table/constraint unique to the revision. Skip it and untracked DBs are mis-stamped to
  the previous version and never get your DDL.
- Pair the revision with a consistency test modelled on
  `tests/unit/test_v37{7,8}_migration_consistency.py`: asserts `down_revision`, that the
  revision is head, vendor-neutrality, and — via
  `tests/unit/support/_migration_detection.assert_detected_at_or_after` — that
  `_detect_schema_version()` never stamps the live schema *earlier* than this revision.
  Do not write `== REVISION`: it goes red the day the next revision lands.
- The advisory-lock guard (key 42) in the runner is **fixed** (dedicated connection held
  across `command.upgrade()`, issue #284 A1.4; bounded wait via `MIGRATION_LOCK_TIMEOUT_S`)
  and documented in `app/db/CLAUDE.md` — don't re-diagnose it here. Outside dev, revisions
  are applied by the one-shot `migrate` compose service (`python -m app.startup.migrate`), so
  a revision that misbehaves shows in `docker compose logs migrate`, not the backend's log.

## Gotchas

- **Never reuse a revision id that has reached anyone's DB.** `v367_add_cloud_seams` was
  rewritten in place after weeks on public master; Alembic won't re-run an id a DB already
  recorded, which is why
  `v371_repair_cloud_seams_columns` exists purely to repair the divergent shape. Always add a
  new revision instead.
- **The chain is not numerically contiguous and once branched.** `v270_add_profile_avatar`
  revises `v260`, and `v270_add_asr_provider_support` revises `v270_add_profile_avatar` — two
  files sharing the `v270` prefix. Trust `down_revision`, not the filename number: run
  `alembic history` before choosing a parent, and check `alembic heads` returns exactly one.
- That pre-linearisation `v250 → v270` branch could skip `v230_add_auto_labeling`, so
  `_repair_skipped_v230()` runs as a **permanent post-hook after every successful migration**
  and imports `versions/v230_add_auto_labeling.upgrade` directly. Don't rename, restructure, or
  delete that revision module.
- Dev applies migrations automatically on backend startup; `alembic upgrade head` by hand is
  **production-only**. Test a new revision both ways: `./opentr.sh reset dev` (full chain from
  scratch) and a rebuild-and-restart over an existing DB.
