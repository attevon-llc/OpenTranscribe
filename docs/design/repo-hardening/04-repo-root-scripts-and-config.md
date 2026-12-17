# 04 Repo root, scripts and configuration

- Status: planned
- Requirements: R1, R4, R5, R10, R13, R14, R15, R17, R18 ([list](00-requirements.md))
- Depends on: 02, 12
- Work items: UPG-1, UPG-2, ROOT-1, ROOT-2, ROOT-3, CLI-1, ENV-0, ENV-1, ENV-2a, ENV-2b, ENV-3

Issue #1400. Decisions: [D1, D2, D3, D4, D5](00-structural-decisions.md); layout standard
[L3, L5](00-layout-standards.md). Contracts:
[C1-C10, C16, C17](README.md#upgrade-and-compatibility).

Sources: the Compose merge, profiles and include pages (D2); the Twelve-Factor App, "Config"
(<https://12factor.net/config>); the Google Shell Style Guide
(<https://google.github.io/styleguide/shellguide.html>); Semantic Versioning (<https://semver.org/>)
and Keep a Changelog (<https://keepachangelog.com/>) for the contract table and release notes;
pydantic-settings for how a set field is told from a default.

## Goal

A visitor sees a short root with one compose file. A homelab user edits a `.env` that fits on one
screen. An existing install upgrades with its data, `.env` and certificates untouched.

## Targets

| What | Today | Target | Guard |
|---|---|---|---|
| Tracked root entries | 82 | 32 | `guard-root-entries` |
| Compose files at the root | 37 | 1 | same guard |
| Loose files at the top of `scripts/` | 179 (two are the docs that stay) | 0 | `guard-scripts-layout` |
| `.env.example` | 523 names, 1,223 lines | at most 30 names, 80 lines | env-count ratchet |
| Names used by compose but documented nowhere | 75 | 0 | reference-coverage test |
| `opentr.sh` | 3,770 lines | a dispatcher of at most 300 | `guard-file-size` baseline entry removed |
| Move ledger | none | A row for every tracked path under `scripts/`, `backend/app`, `backend/tests`, `frontend/src` (L5) | `apply-move-map.py --coverage` |

## Work items

Order: UPG-1, UPG-2 (phase 0) → ROOT-1, ENV-0 (phase 1) → ROOT-2, ROOT-3 (phase 2, one at a
time) → CLI-1 (phase 3a) → ENV-1, ENV-2a, ENV-2b, ENV-3 (phase 3b, in that order).

### UPG-1 Upgrade rehearsal variants and contract snapshots (R10, R11)

- **Owns:** `scripts/release-tests/test-upgrade.sh`, new `scripts/release-tests/lib/raw-mirror.sh`
  and `lib/contracts.sh`, `backend/tests/unit/snapshots/contracts/`,
  `backend/tests/unit/test_user_contracts.py`, `test_release_raw_mirror.py`.
- **Steps:**
  1. `raw-mirror.sh`: a `curl` wrapper placed first on `PATH`. A request for the project's
     raw-content URL at any ref is answered from a `git archive HEAD` tree; any other request
     goes to the real `curl`.
  2. Snapshot the C2 surface (subcommands and flags of `opentranscribe.sh`) and the C3 surface
     (installer flags, `OPENTRANSCRIBE_*` names) from v0.6.1 and from the current tree. A test
     fails when an entry of the older snapshot is missing.
  3. Snapshot C4 and C10: the user chain resolves to the same project name and volume names.
  4. Add variant **B-doc** to Scenario B: the documented steps (see the release-note text),
     with the assertions listed in the README.
  5. Add variant **B-legacy**: the source release's own `update-full` through the wrapper. It
     must fail without data loss; the new `update-full` must then pass every B-doc assertion.
     This replaces the row the scenario records as skipped today.
  6. `test-upgrade.sh` is 2,820 lines and in the file-size baseline. The new variants go into
     modules under `scripts/release-tests/lib/`, so the file does not grow; SH-2 splits the
     rest in phase 3a.
  7. **Verification fails closed.** A test that the installer and the manager refuse to
     continue when the checksum list they verify downloads against is missing or empty,
     instead of passing every file.
  8. **Anything an install runs ships.** New `test_install_closure.py`: every file the
     installed manager sources or runs, followed through `source` lines, is a row of
     `release-manifest.txt`.
- **Checks:** unit tests for the wrapper and the snapshots; `shellcheck`; `scripts/lane-check.sh`.
  The scenario runs are pending the full test run.
- **Guard:** `test_user_contracts.py`; `test_install_closure.py`; both variants are required rows
  of the rehearsal report.
- **Done:** removing a flag or renaming a volume fails a unit test; B-doc and B-legacy are green
  from v0.6.1 and v0.6.0.

### UPG-2 The 0.7.0 manager: layout migration and handover (R4, R10)

- **Owns:** the update, start and restart paths of `opentranscribe.sh`; the same migration call in
  `scripts/install-offline-package.sh`; `backend/tests/unit/test_manager_layout_migration.py`.
  It hands the upgrade-page text to DOC-1.
- **Steps:**
  1. `migrate_install_layout`, called from `update-full`, `start`, `restart` and the offline
     installer, doing the seven steps under "What the 0.7.0 manager does" in the README. The
     overlay name list is fixed in the script: every overlay name any 0.5.x or 0.6.x manifest
     shipped, including the four removed ones.
  2. Stop the stack with `down --remove-orphans`. Never `-v`.
  3. The Compose preflight (2.24.0) runs before anything is stopped or moved.
  4. Handover: after the artifacts are downloaded and verified, `exec` the downloaded script with
     `update-full --continue`.
  5. `.env` is copied to the backup and never edited.
  6. **Wait for readiness, not liveness.** The manager's start wait polls `/health` today,
     which answers before the schema is at head. It polls `/health/ready` instead, with the
     same time limit, and names the failing dependency when the limit passes.
- **Checks:** the unit test, on the existing manager stub: the old layout is archived; a second
  run changes nothing; a backup exists before any move; no `-v` reaches `docker`; the handover
  runs the new file; an old Compose version stops the run before any change.
- **Guard:** that test; Scenario B-doc and B-legacy.
- **Done:** an install with the 0.6.x layout reaches the 0.7.0 layout with unchanged volumes and
  `.env`. Rows C5, C9, C17.

### ROOT-1 Inventory and move ledger (R4, R10, R11)

- **Owns:** `inventory/move-map.tsv`, `inventory/root-and-scripts.md`.
- **Steps:**
  1. For every root entry outside D1's allowlist, every loose file in `scripts/` and
     `backend/scripts/`, every compose file and every Dockerfile outlier of D8: list the
     consumers (CI, hooks, scripts, docs, tests, the manifest, the offline package builder and
     installer, the Windows `.bat` files).
  2. Classify each: move (target from D1, D2, D4, D8), delete (no consumer; show the search), keep.
  3. Rows for references a prefix rewrite cannot match: the backslash compose paths in
     `windows-installer/*.bat`, and the installer's overlay list (9 references).
  4. C6: every docs-site page that tells a reader to pass a compose file with `-f`.
  5. Confirm D2 item 7 (the two engine overlays) and find the consumer of the root `package.json`.
  6. Check the ledger: no path twice as `old`; no `new` equal to another row's `old`.
  7. **Complete coverage (L5).** Start the ledger from `git ls-files`: one `keep` row for every
     tracked path under `scripts/`, `backend/app`, `backend/tests` and `frontend/src`. ROOT-1 settles
     the `scripts/` rows, with the naming rule of L3; BE-1, JOB-1 and FE-1 settle theirs.
  8. For each `.sql` file and each Windows script: its caller, or the evidence that it has none.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** every row can be approved or rejected on its evidence.

### ROOT-2 Every compose file (R4, R10)

- **Owns:** all 37 compose files; `deploy/compose/**`; the compose rows of `release-manifest.txt`;
  the overlay selector in `opentranscribe.sh` and the overlay list in `setup-opentranscribe.sh`;
  the chain-building parts of `opentr.sh` and `scripts/lib/*overlay*.sh`;
  `scripts/build-offline-package.sh`; the compose paths in `windows-installer/*.bat`; new
  `scripts/dev/apply-move-map.py`; `backend/tests/unit/test_compose_config_golden.py`,
  `test_overlay_table.py`. Runs after UPG-2 has merged (both touch `opentranscribe.sh`).
- **Steps:**
  1. Write the golden test first: the resolved configuration for the chain matrix of D2,
     captured on the untouched tree.
  2. Write `apply-move-map.py` (`git mv` plus tree-wide reference rewrite from the ledger;
     `--check` reports leftover references). It rewrites file paths **and** Python module
     paths: imports, `mock.patch("...")` targets, `import-linter` contract entries, Celery
     `include` lists, `python -m` commands. `--coverage <tree>` checks that every tracked
     path of a tree has exactly one row (L5).
  3. Apply the compose rows to the layout of D2. Create `deploy/compose/overlays.tsv`; both CLIs
     build their chains from it; rows marked shipped are the manifest's compose rows.
  4. `docker-compose.override.yml` becomes `deploy/compose/dev/docker-compose.dev.yml`. Additive
     dev sets are included from it, with profiles. Nothing is included from the base file.
  5. Merge the three embeddings GPU files into the embeddings set.
  6. Run the golden test: the resolved configuration must be equal for every chain.
- **Checks:** the golden test (needs Docker, no running stack); CLI and manifest unit tests;
  `scripts/lane-check.sh`. Scenario A, B and the offline scenario are pending the full test run.
- **Guard:** `test_overlay_table.py` (every compose file is in the table; every row exists;
  shipped rows equal the manifest); the golden test; `guard-root-entries`.
- **Done:** one compose file at the root; every `--with-*` flag of `opentr.sh` and every mode of
  `opentranscribe.sh` resolves as before. Rows C4, C5, C6, C7, C16.

### ROOT-3 Root directories, `scripts/` layout, Dockerfile outliers (R1, R4)

- **Owns:** the D1 rows other than compose; `scripts/**` and `backend/scripts/**` (paths, not
  content); the non-compose rows of `release-manifest.txt`; the four Dockerfile outliers of D8
  with their ignore files and the `dockerfile:` lines, hook patterns and Dependabot `directory:`
  entries that name them; the root allowlist file.
- **Steps:**
  1. Delete what the ledger marks dead, one commit per area, with the evidence in the message.
  2. Apply the root rows (monitoring, demo, Windows installer, security reports, assets and the
     rest), updating bind paths in the same commit.
  3. Apply the `scripts/` rows in groups (dev, test, build, engine, ops, security, bench,
     guards), and the manifest paths in the same commit as the files they name.
  4. Apply the Dockerfile rows; the engine build context stays the repo root.
  5. Regenerate the index in `scripts/README.md`.
- **Checks:** `apply-move-map.py --check`; the golden test; `shellcheck` on moved files;
  `hadolint`; `scripts/lane-check.sh`; the manifest unit tests. Image builds are pending the full
  test run.
- **Guard:** `guard-root-entries` at 32; `guard-scripts-layout` with an empty baseline, both on
  the `ZERO` list; the path rule of `test_dockerfile_rules.py`.
- **Done:** the root matches D1; `ls scripts` shows only directories and two docs. Rows C1, C10,
  C12, C16.

### CLI-1 Split `opentr.sh` (R1, R2)

- **Owns:** `opentr.sh`, new `scripts/cli/**`. Follows the Google Shell Style Guide for function
  layout, a `main` function and quoting; the departure from its "over 100 lines, use another
  language" advice is stated in D3.
- **Steps:** capture `--help` and the compose chain printed for a matrix of flags; move each
  command group to `scripts/cli/<group>.sh`; point tests that read the script's text at the
  module that now holds it.
- **Checks:** the captures are equal before and after; `shellcheck`; `shfmt`; CLI unit tests.
- **Guard:** the `opentr.sh` entry leaves the file-size baseline; the C2-style capture of
  `opentr.sh --help` stays as a snapshot test.
- **Done:** at most 300 lines in `opentr.sh`; no flag changed.

### ENV-0 Classify every setting (R5)

- **Owns:** `inventory/env-classification.tsv` (adds `final_class` and `target`).
- **Steps:**
  1. Confirm each of the 527 rows in code, not by token match.
  2. Apply the rule: a name the manager reads, the installer writes, or a shipped compose file
     interpolates is never class (b).
  3. Mark shadowed names: a database value always wins, or the coded default cannot be reached.
  4. For each (b) row, name the admin page and whether a setting key and a seeded row exist.
  5. Pick the basic tier, at most 30 names. The other port names go to the reference page with
     their defaults; provider keys go to the admin tier.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** every row has a final class and a target; counts per class in the file header.

### ENV-1 One resolver; settings moved to the admin tier (R5, R10)

- **Owns:** `backend/app/services/system_settings_service.py`, the settings registry,
  `backend/app/core/settings_*.py`, the admin settings API, one Alembic revision. Runs after BE-3.
- **Steps:**
  1. One resolver with the precedence of D5: database, then `.env`, then the coded default.
  2. **Seeded rows must not hide a `.env` value.** Seven existing migrations seed
     `system_settings` rows. The revision of this work item deletes, for each moved key, a row
     whose value equals the seeded default while the environment sets that name to another
     value, and logs one line per key. A row an admin has changed is kept.
  3. No revision seeds a row for a key that has a coded default.
  4. The API reports each value's source. "Set in `.env`" is read from the settings object's
     `model_fields_set`, since reading the attribute cannot tell a `.env` value from a default.
  5. Move the (b) rows in batches by area, one commit per area. A value needed before the
     database is up stays where it is. Delete the fields of (c) rows.
- **Checks:** per area: a database value wins; a `.env` value is used when no row exists; a
  `.env` value wins over a seeded default after the revision; the default applies last.
  `guard-raw-env`; `openapi-snapshot` regenerated.
- **Guard:** a test that every registry key resolves through the one function; a test over the
  Alembic revisions that none seeds a registry key.
- **Done:** no (b) name is read anywhere but the resolver; Scenario B shows a v0.6.1 `.env` value
  still in force. Row C8.

### ENV-2a, ENV-2b Admin pages for the moved settings (R5)

Two work items by area, with separate files: **ENV-2a** authentication, security and
organisation settings; **ENV-2b** search, models, tasks and the rest. Both finish before FE-3
starts on the settings components.

- **Owns:** the settings pages of its area under `frontend/src/components/settings/`; its keys in
  the 12 locale files.
- **Steps:** add each moved setting to its page with the existing form pattern; show the source
  ("set in `.env`", "default"); add copy in all 12 locales; open each page in light, dark and RTL.
- **Checks:** `npm run check`; related vitest; `i18n-parity`.
- **Guard:** a test that every registry key marked editable has a form field.
- **Done:** every (b) setting of the area is editable in the UI. Layout changes wait for the UX
  audit; adding fields to existing pages does not.

### ENV-3 The short `.env.example` and the reference page (R5, R10)

- **Owns:** `.env.example`; `docs-site/docs/configuration/environment-variables.md` and its
  generator; compose default expressions; the installer's `.env` writer; the env report of
  `update-full`; `scripts/lib/stale-env-values.sh`. Runs after UPG-2, ROOT-2 and ENV-1.
- **Steps:**
  1. Generate the reference page from the settings classes' JSON schema (`model_json_schema`)
     and the compose files: name, default, tier, reader. No hand-kept list.
  2. Cut `.env.example` to the basic tier. The installer's writer appends a missing key, so a
     shorter file is safe; its key list is cut to the same tier.
  3. Make each compose default equal the coded default, or remove it.
  4. `update-full` lists the `.env` lines now editable in the admin UI. It never edits the file.
     The list it reads is generated from the settings registry, with a `--check` hook
     (`env-reference-current`) that also covers the reference page: one source, one generator,
     no hand-kept copy.
  5. Only if ENV-0 finds a name whose installer default changed between releases: the
     installer records the values it wrote, so a later run can tell its own default from a
     user's choice. Otherwise `scripts/lib/stale-env-values.sh` stays as it is.
- **Checks:** the golden config test (an empty `.env` resolves as before); installer unit tests.
- **Guard:** env-count ratchet; reference-coverage test; default-equality test; hook
  `env-reference-current`.
- **Done:** 30 names or fewer in 80 lines or fewer; a v0.6.1 `.env` resolves to the same
  configuration in Scenario B. Rows C8, C9.

## Release note text

For `CHANGELOG.md` under v0.7.0 and the upgrade page. DOC-1 places it; the anchor
`operations/upgrading#common-upgrade-issues`, which the 0.6.x script prints on failure, carries
the "run `update-full` once more" line.

> **Upgrading from 0.6.x: run these steps in order. Do not run your current `update-full` first.**
> The 0.6.x updater keeps running its own old code after it downloads the new files, and that
> code cannot start 0.7.0. The 0.7.0 manager moves the compose overlays to `deploy/compose/` and
> creates the engine's secret, so get it first.
>
> ```bash
> cd /path/to/opentranscribe          # the folder that holds opentranscribe.sh and .env
> ./opentranscribe.sh backup          # 1. back up the database
> ./opentranscribe.sh stop            # 2. stop with the old script
> cp opentranscribe.sh opentranscribe.sh.0.6.bak
> curl -fsSL https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/v0.7.0/opentranscribe.sh \
>      -o opentranscribe.sh && chmod +x opentranscribe.sh   # 3. fetch the 0.7.0 manager
> ./opentranscribe.sh update-full     # 4. downloads 0.7.0, archives the old overlays, migrates, starts
> ./opentranscribe.sh download-models # 5. provision the engine's models
> ./opentranscribe.sh restart && ./opentranscribe.sh status
> ```
>
> Your `.env`, data, volumes and certificates are not changed. Instead of steps 3 and 4 you can
> re-run the installer command in the same folder. **If you already ran `update-full` with the
> 0.6.x script** and it stopped with an error, your data is intact and the 0.7.0 manager is on
> disk: run `./opentranscribe.sh update-full` once more, then step 5. If you start compose by
> hand with `-f docker-compose.<name>.yml`, those files are now under `deploy/compose/`;
> `./opentranscribe.sh compose-files` prints the chain.

If the release publishes a signed checksum file, step 3 gains the verify line.

## Depends on

Phase 0 of plan 12 (guards) and plan 02 (trusted tests). Plans 05, 11 and 14 build on its layout.
`doctor` and the `footprint` command are FP-4 in plan 05.
