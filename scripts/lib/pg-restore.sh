#!/bin/bash
# Database restore helpers (issues #599, #600): replay, verify and the restart decision.
# Sourced by scripts/lib/common.sh, which holds the helpers these call (read_env_value and the
# rest). A shipped file: a release-manifest.txt row and an offline-package copy.

[[ -n "${_OT_PG_RESTORE_SH_LOADED:-}" ]] && return 0
_OT_PG_RESTORE_SH_LOADED=1

#######################
# DATABASE RESTORE HELPERS (issue #599, extended for #600)
#######################
#
# Pure helpers factored out of opentr.sh's restore_database so the integration tests
# (backend/tests/integration/test_opentr_restore_roundtrip.py,
# backend/tests/integration/test_scheduled_backup_restore_roundtrip.py) drive the exact code
# the CLI ships, not a re-implementation that could silently diverge from it.
#
# Each takes an *exec prefix* — a command that runs a psql/pg_dump/pg_restore client with
# stdin attached — so production passes "docker compose exec -T postgres" and a test passes
# "docker exec -i <throwaway-container>". Word-splitting the prefix is intentional,
# the same pattern $COMPOSE_FILES uses elsewhere in this repo.
#
# Two dump formats reach this file, with two independent helper families:
#
# - Plain-SQL (`./opentr.sh backup`, and the mandatory pre-restore safety dump) — replayed
#   with `psql`. Background: a plain `pg_dump` file has no DROP/--clean statements, so
#   replaying it into an already-populated database makes every statement fail — and without
#   `ON_ERROR_STOP`, `psql` exits 0 anyway. Worse, the dump's `alembic_version` INSERT does
#   NOT collide on primary key with a drifted row already there, so it succeeds while every
#   other statement fails — leaving TWO rows in `alembic_version`, which Alembic can no longer
#   migrate from. The fix is to guarantee an empty target: drop and recreate the database,
#   then replay inside a single transaction so any failure rolls back to nothing rather than a
#   hybrid schema.
# - Custom-format `-Fc` (the scheduled/S3 backup feature, `backup_service.run_pg_dump`) —
#   replayed with `pg_restore` (issue #600). Same guarantee, different tool: `pg_restore`
#   also needs a guaranteed-empty target and a single-transaction replay, but its own
#   quirks — `-j`/`--single-transaction` are mutually exclusive, and it can exit 1 while
#   having ALREADY committed partial damage — are documented beside `pg_replay_custom_dump`
#   below. Both formats share one comparison routine, `_pg_verify_against`, so "does the
#   restored database match the backup" cannot drift into two different definitions.

# Drop and recreate a database so a restore always lands in a guaranteed-empty
# target, regardless of schema drift between backup time and restore time.
# Must connect via `-d postgres` — you cannot drop the database you are connected
# to. `WITH (FORCE)` (PostgreSQL 13+) also terminates any connection holders
# (flower, the monitoring postgres-exporter, a stray psql session) that a
# stop-list of services could miss.
#
# $1 exec_prefix  e.g. "docker compose exec -T postgres" or "docker exec -i <container>"
# $2 user
# $3 db
pg_drop_and_recreate_database() {
    local exec_prefix="$1"
    local user="$2"
    local db="$3"
    # shellcheck disable=SC2086 # the exec prefix is a pre-split command word list (`docker compose exec -T postgres`) that must split here
    $exec_prefix psql -v ON_ERROR_STOP=1 -U "$user" -d postgres \
        -c "DROP DATABASE IF EXISTS \"$db\" WITH (FORCE);" &&
        $exec_prefix psql -v ON_ERROR_STOP=1 -U "$user" -d postgres \
            -c "CREATE DATABASE \"$db\" OWNER \"$user\";"
}

# Replay a plain-SQL pg_dump file into what must already be an empty database.
# `--single-transaction` is what turns a mid-dump failure into a full rollback
# rather than a hybrid schema — measured: a failure partway through the dump
# leaves zero tables with this flag, versus however far the dump got without it.
#
# $1 exec_prefix
# $2 user
# $3 db
# $4 sql_file
pg_replay_dump() {
    local exec_prefix="$1"
    local user="$2"
    local db="$3"
    local sql_file="$4"
    # shellcheck disable=SC2086 # the exec prefix is a pre-split command word list (`docker compose exec -T postgres`) that must split here
    $exec_prefix psql -v ON_ERROR_STOP=1 --single-transaction -U "$user" "$db" <"$sql_file"
}

# Shared comparison routine behind both pg_verify_restore (plain-SQL) and
# pg_verify_custom_restore (-Fc). The two public functions differ ONLY in how they obtain
# expected_head/expected_tables from their respective archive format — everything here (the
# alembic-head match, the exactly-one-row check, the public BASE TABLE count comparison, the
# "no head found -> warn and skip, don't fail" allowance) is format-independent. Keeping this
# as one function is deliberate: two verifiers with independently drifting comparison logic
# is exactly the "two paths doing the same job" this repo's conventions forbid.
#
# $1 exec_prefix
# $2 user
# $3 db
# $4 expected_head    (may be empty — see above)
# $5 expected_tables
# $6 caller_name       (for error-message prefixes only, e.g. "pg_verify_restore")
# Returns 0 on pass, 1 on failure (mismatch detail printed to stdout).
_pg_verify_against() {
    local exec_prefix="$1"
    local user="$2"
    local db="$3"
    local expected_head="$4"
    local expected_tables="$5"
    local caller_name="$6"

    local ok=1

    if [ -z "$expected_head" ]; then
        echo "⚠️  $caller_name: no alembic_version head found in the backup — skipping head check (fine for a hand-trimmed dump)."
    else
        local actual_head
        actual_head="$($exec_prefix psql -tA -U "$user" "$db" -c "SELECT version_num FROM alembic_version;" 2>/dev/null | tr -d '[:space:]')"
        if [ "$actual_head" != "$expected_head" ]; then
            echo "❌ $caller_name: alembic_version mismatch — expected '$expected_head', got '$actual_head'"
            ok=0
        fi

        local head_count
        head_count="$($exec_prefix psql -tA -U "$user" "$db" -c "SELECT count(*) FROM alembic_version;" 2>/dev/null | tr -d '[:space:]')"
        if [ "$head_count" != "1" ]; then
            echo "❌ $caller_name: alembic_version has $head_count row(s), expected exactly 1"
            ok=0
        fi
    fi

    local actual_tables
    actual_tables="$($exec_prefix psql -tA -U "$user" "$db" -c \
        "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE';" 2>/dev/null | tr -d '[:space:]')"
    if [ "$actual_tables" != "$expected_tables" ]; then
        echo "❌ $caller_name: public table count mismatch — expected $expected_tables, got $actual_tables"
        ok=0
    fi

    [ "$ok" -eq 1 ]
}

# Verify a restore actually reproduced the dump's content — the regression
# detector for issue #599's exact failure mode (a restore that reports success
# while leaving TWO conflicting `alembic_version` rows and every data table
# untouched).
#
# Checks, against the live database:
#   - exactly one `alembic_version` row, matching the dump's own head (if the
#     dump's head can't be determined — e.g. a hand-trimmed dump with no
#     alembic_version COPY block — this check is skipped with a warning, not
#     treated as failure; a hand-trimmed dump is a legitimate input)
#   - the public schema's BASE TABLE count matches the dump's `CREATE TABLE`
#     count (assumes no partitioned tables — OpenTranscribe has none today;
#     `CREATE TABLE ... PARTITION OF` would need a different count)
#
# $1 exec_prefix
# $2 user
# $3 db
# $4 sql_file
# Returns 0 on pass, 1 on failure (mismatch detail printed to stdout).
pg_verify_restore() {
    local exec_prefix="$1"
    local user="$2"
    local db="$3"
    local sql_file="$4"

    local expected_head
    expected_head="$(awk '/^COPY public\.alembic_version /{getline; print; exit}' "$sql_file")"

    local expected_tables
    expected_tables="$(grep -c '^CREATE TABLE ' "$sql_file" || true)"

    _pg_verify_against "$exec_prefix" "$user" "$db" "$expected_head" "$expected_tables" "pg_verify_restore"
}

# Replay a custom-format (`pg_dump --format=custom`, i.e. `-Fc`) dump into what must
# already be an empty database — the `-Fc` sibling of pg_replay_dump, for the scheduled/S3
# backup feature's artifacts (issue #600).
#
# `--single-transaction` implies `--exit-on-error`, but both are passed explicitly so that
# dropping one later is a visible edit rather than a silent loss of atomicity.
# `--no-owner --no-privileges` is belt-and-braces given the dump was taken with `pg_dump
# --no-owner --no-acl` (backup_service.run_pg_dump) — and is what makes a dump taken
# *without* those flags still restorable here.
# `-j`/`--jobs` (parallel restore) is DELIBERATELY ABSENT: measured, it is mutually
# exclusive with `--single-transaction` (`pg_restore: error: cannot specify both
# --single-transaction and multiple jobs`). This is an accepted, documented cost of the
# safe path, not a bug — an operator who knowingly needs `-j` can run pg_restore by hand.
#
# ⚠️ pg_restore's exit code is NOT a safety property the way psql's would be here: a
# corrupted/truncated archive can exit 1 having already committed partial work within the
# transaction before failing (measured, issue #600). --single-transaction still guarantees
# the *whole* thing rolls back on failure — verify that with pg_verify_custom_restore /
# the public table count, never by trusting the exit code alone.
#
# $1 exec_prefix
# $2 user
# $3 db
# $4 dump_file
pg_replay_custom_dump() {
    local exec_prefix="$1"
    local user="$2"
    local db="$3"
    local dump_file="$4"
    # shellcheck disable=SC2086 # the exec prefix is a pre-split command word list (`docker compose exec -T postgres`) that must split here
    $exec_prefix pg_restore -U "$user" -d "$db" --exit-on-error --single-transaction --no-owner --no-privileges <"$dump_file"
}

# Echo a custom-format dump's own alembic head, the -Fc sibling of pg_verify_restore's
# `awk` extraction over a plain-SQL file. `pg_restore --data-only --table=alembic_version
# -f -` emits a plain-SQL fragment containing a literal `COPY public.alembic_version
# (version_num) FROM stdin;` block, so the SAME awk line reads it — one convention for
# "read the head out of a backup", two producers.
#
# $1 exec_prefix
# $2 user
# $3 dump_file
pg_custom_dump_expected_head() {
    local exec_prefix="$1"
    local user="$2"
    local dump_file="$3"
    # shellcheck disable=SC2086 # the exec prefix is a pre-split command word list (`docker compose exec -T postgres`) that must split here
    $exec_prefix pg_restore -U "$user" --data-only --table=alembic_version -f - <"$dump_file" |
        awk '/^COPY public\.alembic_version /{getline; print; exit}'
}

# Verify a custom-format restore — the -Fc sibling of pg_verify_restore, sharing the same
# comparison logic via _pg_verify_against. The one real difference is HOW the expected facts
# are read out of the archive:
#   - expected_head: pg_custom_dump_expected_head (above).
#   - expected_tables: the archive's own TOC (`pg_restore --list`), filtered on the type
#     field. ⚠️ Measured gotcha: the naive `grep -c ' TABLE '` OVERCOUNTS, because `TABLE
#     DATA` entries also match ' TABLE ' (4 vs the correct 2, on a two-table archive) — a
#     verifier built on that filter fails on every correct restore. The type field is
#     column 4 of the TOC line and `TABLE DATA` sets column 5 to `DATA`, so `$4 == "TABLE"
#     && $5 != "DATA"` counts only the real CREATE TABLE entries.
#
# $1 exec_prefix
# $2 user
# $3 db
# $4 dump_file
# Returns 0 on pass, 1 on failure (mismatch detail printed to stdout).
pg_verify_custom_restore() {
    local exec_prefix="$1"
    local user="$2"
    local db="$3"
    local dump_file="$4"

    local expected_head
    expected_head="$(pg_custom_dump_expected_head "$exec_prefix" "$user" "$dump_file")"

    local expected_tables
    # shellcheck disable=SC2086 # the exec prefix is a pre-split command word list (`docker compose exec -T postgres`) that must split here
    expected_tables="$($exec_prefix pg_restore --list <"$dump_file" |
        awk '$4 == "TABLE" && $5 != "DATA"' | wc -l | tr -d '[:space:]')"

    _pg_verify_against "$exec_prefix" "$user" "$db" "$expected_head" "$expected_tables" "pg_verify_custom_restore"
}

# Decide whether a completed restore should restart the app services `restore_database`
# stopped, or leave them stopped because the schema the app is about to see does not
# match what it expects (issue #610).
#
# The backend runs `alembic upgrade head` on every startup (`app/main.py` lifespan ->
# `app/db/migrations.py:run_migrations`). Restarting the CURRENTLY-RUNNING image over a
# database that was just restored to a DIFFERENT alembic head silently re-migrates the
# backup forward (or, for a newer dump onto an older image, crashes on an unknown
# revision) -- destroying the very state the restore recovered. Direction is
# deliberately not computed: either mismatch is unsafe to auto-restart, so one rule
# covers both.
#
# Pure: no docker, no psql, no globals -- every input is a parameter, which is what
# makes this directly testable (backend/tests/unit/tooling/test_restore_restart_decision.py)
# without spinning up Postgres.
#
# $1 dump_head        the restored backup's own alembic head (may be empty)
# $2 current_head      the live database's alembic head, read BEFORE the restore touched
#                       anything. Because the backend migrates on startup, this is a
#                       faithful proxy for "what head does the currently-running image
#                       expect" -- no container introspection needed. Empty or the
#                       literal string "unknown" (opentr.sh's placeholder when the read
#                       itself failed, or the #599 two-row corruption shape) both fail
#                       closed.
# $3 migrate_forward   "true" if the operator passed --migrate-forward (explicitly
#                       accepts the running image migrating this backup forward)
# $4 no_restart        "true" if the operator passed --no-restart (never restart,
#                       regardless of the head comparison)
#
# Echoes exactly one of: restart | hold:no-restart | hold:schema-mismatch
# Returns 1 (nothing echoed) if migrate_forward and no_restart are both "true" -- the
# caller's arg parser should already refuse that combination before this is ever
# called, but the function stays correct if called directly.
pg_restore_restart_decision() {
    local dump_head="${1:-}"
    local current_head="${2:-}"
    local migrate_forward="${3:-false}"
    local no_restart="${4:-false}"

    if [ "$migrate_forward" = true ] && [ "$no_restart" = true ]; then
        return 1
    fi

    if [ "$no_restart" = true ]; then
        echo "hold:no-restart"
        return 0
    fi

    local relationship="different"
    if [ -n "$dump_head" ] && [ -n "$current_head" ] && [ "$current_head" != "unknown" ] &&
        [ "$dump_head" = "$current_head" ]; then
        relationship="same"
    fi

    if [ "$relationship" = "same" ] || [ "$migrate_forward" = true ]; then
        echo "restart"
        return 0
    fi

    echo "hold:schema-mismatch"
}
