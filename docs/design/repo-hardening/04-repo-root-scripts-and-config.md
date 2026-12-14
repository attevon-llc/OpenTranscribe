# 04 Repo root, scripts and configuration

- Status: planned
- Requirements: R1, R4, R5, R10 ([list](00-requirements.md))
- Depends on: 02, 12
- Lanes: UPG-1, UPG-2, UPG-3, ROOT-1, ROOT-2, ROOT-3, ROOT-4, ROOT-5, CLI-1, CLI-2, ENV-0, ENV-1, ENV-2, ENV-3

Issue #1400. Decisions: [D1, D2, D3, D4, D5](00-structural-decisions.md). Contracts:
[C1-C10, C17](README.md#upgrade-and-compatibility).

## Goal

A visitor sees a short root with one compose file. A homelab user edits a `.env` that fits on one
screen. An existing install upgrades without noticing any of it.

## Targets

| What | Today | Target | Guard |
|---|---|---|---|
| Tracked root entries | 82 | 32 (44 while C5 holds) | `guard-root-entries` |
| Compose files at the root | 37 | 13 after phase 2, 1 after ROOT-5 | same guard |
| Loose files at the top of `scripts/` | 178 | 0 | `guard-scripts-layout` |
| `.env.example` | 523 names, 1,223 lines | at most 30 names, 80 lines | env-count ratchet |
| Names used by compose but documented nowhere | 75 | 0 | reference-coverage test |
| `opentr.sh` | 3,770 lines | dispatcher of at most 300 | `guard-file-size` baseline entry removed |

## Lanes

Order: UPG-1, UPG-2, UPG-3 (phase 0) → ROOT-1, ENV-0 (phase 1) → ROOT-2, ROOT-3, ROOT-4 (phase 2,
serial) → CLI-1, ENV-1, ENV-2, ENV-3 (phase 3) → CLI-2 (phase 4) → ROOT-5 (later release).

### UPG-1 Run the old release's own updater in the rehearsal (Sonnet, medium; R10, R11)

- **Owns:** `scripts/release-tests/test-upgrade.sh`, new `scripts/release-tests/lib/raw-mirror.sh`,
  `backend/tests/unit/test_release_raw_mirror.py`.
- **Steps:**
  1. Read `scripts/release-tests/CLAUDE.md` and phase 07-08 of `test-upgrade.sh`.
  2. Write `raw-mirror.sh`: a `curl` wrapper placed first on `PATH`. A request for the project's
     raw-content URL at any ref is answered from a `git archive HEAD` tree; every other request
     goes to the real `curl`.
  3. Add phase 08a: in the source release's install tree, run that release's own
     `./opentranscribe.sh update-full` with the wrapper. Record which compose chain it restarted
     with and whether the stack reached healthy.
  4. Replace the recorded SKIP row with the measured result.
- **Checks:** the unit test drives the wrapper against a fixture tree; `shellcheck`; `lane-check`.
  The scenario itself is pending the wave.
- **Guard:** the report row is required: a run without it exits "not measured".
- **Done:** W0 shows a green or red row for the v0.6.1 and v0.6.0 hops. A red row is a finding for
  S1, not a lane failure.

### UPG-2 Updater handover and layout migration (Sonnet, medium; R10)

- **Owns:** `opentranscribe.sh` (the update functions only), `backend/tests/unit/test_manager_update_handover.py`.
- **Steps:**
  1. In `update-full`, after the artifacts are downloaded and verified, `exec` the downloaded
     `./opentranscribe.sh update-full --continue`. The `--continue` half does the env report,
     migrations, chain selection and restart.
  2. Add `migrate_install_layout`: idempotent; copies what it will touch to
     `backups/layout-<timestamp>/` first; removes root overlays named in a fixed list that the
     current manifest no longer ships; rewrites an overlay path inside `.env` only after a prompt
     (or `--yes`). In this release the list is empty, so the function does nothing.
  3. Add a Compose version preflight to `update-full` and to the installer, before anything is
     stopped (the minimum comes from D2's bounded check).
- **Checks:** the unit test uses the existing manager stub (`manager_update_stub.py`) to prove the
  handover runs the new file, a second run changes nothing, and a backup exists before a delete.
- **Guard:** that unit test, plus Scenario B phase 08a.
- **Done:** a source release that contains the handover upgrades through the target's code. Row C5.

### UPG-3 Contract snapshots (Sonnet, medium; R10)

- **Owns:** new `scripts/release-tests/lib/contracts.sh`, `backend/tests/unit/snapshots/contracts/`,
  `backend/tests/unit/test_user_contracts.py`.
- **Steps:**
  1. Snapshot the C2 surface (subcommands and flags of `opentranscribe.sh`) and the C3 surface
     (installer flags and `OPENTRANSCRIBE_*` names), from v0.6.1 and from the current tree. The
     test fails when an entry of the older snapshot is missing.
  2. Snapshot C4 and C10: `docker compose -f docker-compose.yml -f docker-compose.prod.yml config`
     gives the same project name and volume names.
  3. In Scenario B, after the upgrade: project and volume names equal to before; `.env` unchanged
     or a backup present (C9); the C5 files a published selector names all exist.
- **Checks:** unit tests; `lane-check`.
- **Guard:** `test_user_contracts.py` in the unit suite; the rehearsal rows.
- **Done:** removing a flag or renaming a volume fails a unit test (proved by planting one).

### ROOT-1 Inventory and move map (Opus, high, read-only; R4, R10, R11)

- **Owns:** `docs/design/repo-hardening/inventory/move-map.tsv`, `inventory/root-and-scripts.md`.
- **Steps:**
  1. For every root entry outside D1's allowlist and every loose file in `scripts/`,
     `backend/scripts/` and each compose file: list the consumers (`rg` over CI, hooks, scripts,
     docs, tests, the manifest).
  2. Classify each: move (target from D1, D2, D4), delete (no consumer; show the search), or keep.
  3. C6: list every docs-site page that tells a reader to pass a compose file with `-f`. Each
     such file joins the C5 set.
  4. Confirm D2 item 7 (the two engine overlays) and find the consumer of the root `package.json`.
  5. Write the ledger. Check: no path twice as `old`; no `new` equal to another row's `old`.
- **Done:** the owner can approve the ledger at S1 row by row.

### ROOT-2 Compose: dev and test overlays, the overlay table (Sonnet, medium; R4, R10)

- **Owns:** the 23 non-contract compose files and `docker-compose.override.yml`; `deploy/compose/**`;
  the chain-building parts of `opentr.sh` and `scripts/lib/*overlay*.sh`; new
  `scripts/dev/apply-move-map.py`; `backend/tests/unit/test_compose_config_golden.py`,
  `test_overlay_table.py`.
- **Steps:**
  1. Write the golden test first: resolved config for the chain matrix of D2, captured on the
     untouched tree.
  2. Write `apply-move-map.py` (`git mv` plus tree-wide reference rewrite, driven by the ledger;
     `--check` reports leftover references).
  3. Apply the compose rows. Create `deploy/compose/overlays.tsv`; make `opentr.sh` build its
     chain from it.
  4. Turn the additive sets into profiled services (`include:`), only if D2's bounded check
     passed. Merge the three embeddings GPU files.
  5. Run the golden test: the resolved config must be equal.
- **Checks:** golden test (needs Docker, no stack); `opentr.sh` unit tests; `lane-check`;
  `safe-precommit.sh run --files`.
- **Guard:** `test_overlay_table.py`; the golden test; `guard-root-entries` allowlist tightened.
- **Done:** 13 compose files at the root; every `--with-*` flag of `opentr.sh` works unchanged
  (wave run). Rows C4, C7.

### ROOT-3 Root directories (Sonnet, low; R4)

- **Owns:** the D1 rows other than compose and scripts; the root allowlist file.
- **Steps:** apply each ledger row with `apply-move-map.py`, one commit per row group; update
  bind paths in the monitoring overlay in the same commit; delete what the ledger marks.
- **Checks:** `apply-move-map.py --check`; golden test; `lane-check`.
- **Guard:** `guard-root-entries` at 44.
- **Done:** the root matches D1 except the C5 overlays. Rows C10, C16.

### ROOT-4 `scripts/` layout (Sonnet, medium; R1, R4)

- **Owns:** `scripts/**` (paths only, not content), `backend/scripts/**`, `release-manifest.txt`.
- **Steps:**
  1. Delete the scripts the ledger marks dead, one commit, with the evidence in the message.
  2. Apply the move rows in groups (dev, test, build, engine, ops, security, bench, guards).
  3. Update `release-manifest.txt` paths in the same commit as the files they name.
  4. Regenerate the index in `scripts/README.md`.
- **Checks:** `apply-move-map.py --check`; `shellcheck` on moved files (sourced paths);
  `scripts/lane-check.sh`; the manifest tests in `backend/tests/unit`.
- **Guard:** `guard-scripts-layout` with an empty baseline.
- **Done:** `ls scripts` shows only directories and two docs. Scenario A and B pass in W2
  (manifest paths). Row C1.

### CLI-1 Split `opentr.sh` (Sonnet, medium; R1, R2)

- **Owns:** `opentr.sh`, new `scripts/cli/**`.
- **Steps:**
  1. Characterise first: capture `--help` and the compose chain printed for a matrix of flags.
  2. Move each command group to `scripts/cli/<group>.sh`; the root file parses and dispatches.
  3. Tests that read the script's text are pointed at the module that now holds it.
- **Checks:** the captures are equal before and after; `shellcheck`; CLI unit tests.
- **Guard:** the `opentr.sh` entry leaves the file-size baseline.
- **Done:** at most 300 lines in `opentr.sh`; no flag changed.

### ENV-0 Classify every setting (Opus, high, read-only; R5)

- **Owns:** `inventory/env-classification.tsv` (adds a `final_class` and a `target` column).
- **Steps:**
  1. For each of the 523 rows, confirm the reader in code, not by token match.
  2. Mark shadowed names: a database value always wins, or the coded default cannot be reached.
  3. For each (b) row, name the admin page it belongs on and whether a setting key exists.
  4. Pick the basic tier: at most 30 names.
- **Done:** every row has a final class and a target; counts per class in the file header.

### ENV-1 One resolver, settings moved to the admin tier (Sonnet, medium; R5, R10)

- **Owns:** `backend/app/services/system_settings_service.py`, the settings registry it reads,
  `backend/app/core/settings_*.py`, the endpoints of the admin settings API. Runs after BE-3.
- **Steps:**
  1. Add one resolver with the precedence of D5 item 5 (database, `.env`, coded default) and a
     "source" field in the API answer.
  2. Move the (b) rows to it in batches by area (search, auth providers, tasks, and so on), one
     commit per area. A value the process needs before the database is up stays where it is.
  3. Delete the (c) rows' fields and their dead branches.
- **Checks:** unit tests per area: database value wins; `.env` value is used when no row exists;
  the default applies last. `guard-raw-env`; `openapi-snapshot` regenerated.
- **Guard:** a test that every key of the registry resolves through the one function.
- **Done:** no (b) name is read anywhere but the resolver. Row C8.

### ENV-2 Admin pages for the moved settings (Sonnet, medium; R5)

- **Owns:** `frontend/src/components/settings/**` files it adds or extends, the 12 locale files.
- **Steps:** add each moved setting to its admin page with the existing form pattern; show the
  source ("set in `.env`", "default"); add copy in all 12 locales; open each page in a browser in
  light, dark and RTL.
- **Checks:** `npm run check`; related vitest; `i18n-parity`.
- **Guard:** a test that every registry key marked editable has a form field.
- **Done:** every (b) setting is editable in the UI. Layout questions wait for the UX audit (S3);
  adding fields to existing pages does not.

### ENV-3 The short `.env.example` and the reference page (Sonnet, medium; R5, R10)

- **Owns:** `.env.example`, `docs-site/docs/configuration/environment-variables.md`, compose
  default expressions, `scripts/lib/stale-env-values.sh`, new guard files.
- **Steps:**
  1. Generate the reference page from the settings classes and the compose files (name, default,
     tier, what reads it).
  2. Cut `.env.example` to the basic tier.
  3. Make each compose default equal the coded default, or remove it.
  4. `update-full` lists the `.env` lines that are now editable in the admin UI. It never edits
     the file.
- **Checks:** golden config test (defaults unchanged for an empty `.env`); installer unit tests.
- **Guard:** env-count ratchet; reference-coverage test; default-equality test.
- **Done:** 30 names or fewer, 80 lines or fewer; a v0.6.1 `.env` still yields the same resolved
  configuration in Scenario B. Rows C8, C9.

### CLI-2 `doctor` (Sonnet, medium; R1)

- **Owns:** `scripts/cli/doctor.sh`, its wiring in both CLIs, the manifest row.
- **Steps:** check Docker and Compose versions, GPU and driver, free disk, ports in use, the model
  cache, service health and the active footprint; print one fix per failed check; exit non-zero
  on a failure.
- **Checks:** unit tests with stubbed commands.
- **Guard:** the C2 snapshot gains `doctor`.
- **Done:** `./opentranscribe.sh doctor` and `./opentr.sh doctor` give the same answers.

### ROOT-5 Shipped overlays (Sonnet, medium; a later release; needs S5; R4, R10)

- **Gate:** every upgrade source the rehearsal derives contains UPG-2's handover, and UPG-1's hop
  is green for each.
- **Owns:** the 12 shipped overlays, `release-manifest.txt`, the selector in `opentranscribe.sh`,
  the name list of `migrate_install_layout`, the docs pages found under C6.
- **Steps:** apply the ledger rows; fill the name list; add a redirect note on each docs page;
  rerun the golden test.
- **Guard:** `guard-root-entries` at 32; Scenario B asserts the stale root files are gone and a
  backup exists.
- **Done:** one compose file at the root; upgrades from both derived sources are green. Rows C5, C6.

## Depends on

Phase 0 of plan 12 (guards) and plan 02 (trusted tests). Plans 05, 11 and 14 build on its layout.
