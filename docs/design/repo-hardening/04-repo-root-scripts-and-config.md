# 04 Repo root, scripts and configuration

- Status: in progress. Phase 1 done: ROOT-1 (`inventory/move-map.tsv`,
  `inventory/root-and-scripts.md`) and ENV-0 (`inventory/env-classification.tsv`), verified by
  XL-3
- Requirements: R1, R4, R5, R10, R13, R14, R15, R17, R18 ([list](00-requirements.md))
- Depends on: 02, 12
- Work items: UPG-1, UPG-2, ROOT-1, ROOT-2, ROOT-3, CLI-1, ENV-0, ENV-1, ENV-2a, ENV-2b, ENV-3

Issue #1400. Decisions: [D1, D2, D3, D4, D5](00-structural-decisions.md); layout standard
[L3, L5](00-layout-standards.md). Contracts:
[C1-C10, C16, C17, C19](README.md#upgrade-and-compatibility).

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
| Tracked root entries | 82 | 33 | `guard-root-entries` |
| Compose files at the root | 37 | 1 | same guard |
| Loose files at the top of `scripts/` | 179 (two are the docs that stay) | 0 | `guard-scripts-layout` |
| `.env.example` | 523 names, 1,223 lines | at most 30 names, 80 lines | env-count ratchet |
| Names used by compose but documented nowhere | 75 | 0 | reference-coverage test |
| `opentr.sh` | 3,770 lines | a dispatcher of at most 300 | `guard-file-size` baseline entry removed |
| Move ledger | none | A row for every tracked path under `scripts/`, `backend/app`, `backend/tests`, `frontend/src`, in one ledger file per tree (L5) | `apply-move-map.py --coverage` |
| Files that find others from their own location | 81 of 87 loose shell scripts, 50 of 83 loose Python scripts | Each fixed in the commit that moves it | `apply-move-map.py --self-paths`; the per-script checks of ROOT-3 |

## Work items

Order: UPG-1, UPG-2 (phase 0) → ROOT-1, ENV-0 (phase 1) → ROOT-2, ROOT-3 (phase 2, one at a
time) → CLI-1 (phase 3a) → ENV-1, ENV-2a, ENV-2b, ENV-3 (phase 3b, in that order; ENV-1 after the
SQL work items BE-9a to BE-9c and JOB-4, ENV-2a after FE-7 of plan 08).

In every card, `PY` is `backend/venv/bin/python` and commands run from the root of the work
item's worktree.

### UPG-1 Upgrade rehearsal variants and contract snapshots (R10, R11)

- **Owns:** `scripts/release-tests/test-upgrade.sh`, new `scripts/release-tests/lib/raw-mirror.sh`
  and `lib/contracts.sh`, new `backend/tests/unit/snapshots/contracts/`, new
  `backend/tests/unit/test_user_contracts.py`, `test_release_raw_mirror.py` and
  `test_install_closure.py`; in `release-manifest.txt`, only a row the closure test finds
  missing; in `scripts/release/65-rehearse.sh` the Scenario B call (once per source release),
  with the Scenario B criteria of `scripts/release/release-criteria.yaml` and the Scenario B
  lines of `scripts/release/CLAUDE.md`. REL-1 adds its one `preflight` criterion to the
  criteria file after UPG-1 has merged.
- **What exists (do not write it again):**
  - The tree under test is already served locally: `scripts/release/rehearse-local-source.sh`
    (`rls_start`, `rls_stop`) serves `git archive HEAD` over TLS on 127.0.0.1 with a signed file
    list, and exports `OPENTRANSCRIBE_RAW_BASE` and `OPENTRANSCRIBE_RELEASE_ASSET_BASE`. The
    0.7.0 manager and installer read those two variables, so B-doc needs no shim.
  - The 0.6.x scripts have the release URL written into them and no such variable. That is the
    one place a `curl` shim is needed.
  - Download verification already fails closed: `scripts/lib/release-verify.sh` and
    `backend/tests/unit/test_release_signing_verify.py` (a missing signature, an empty keyring,
    a tampered file, a path missing from the signed list).
  - The row Scenario B records as skipped today is the `as_record SKIP` for the source
    release's `update-full` in `test-upgrade.sh`.
- **Steps:**
  1. `raw-mirror.sh`: a `curl` wrapper placed first on `PATH` for the source release's script
     only. A request for the project's raw-content URL is sent to the local server `rls_start`
     runs (same path after the host); any other request goes to the real `curl`. It starts no
     server of its own.
  2. Snapshot the C2 surface (subcommands and flags of `opentranscribe.sh`) and the C3 surface
     (installer flags, `OPENTRANSCRIBE_*` names) from the v0.6.1 tag (`git show
     v0.6.1:opentranscribe.sh`) and from the current tree, as text files under
     `snapshots/contracts/`. `test_user_contracts.py` fails when an entry of the older snapshot
     is missing from the current tree.
  3. Snapshot C4 and C10: the user chain resolves to the same project name and volume names
     (read from the compose files; no Docker needed).
  4. Add variant **B-doc** to Scenario B: the documented steps (see the release-note text),
     with the assertions listed in the README, in two cases: `OT_IMAGE_TAG` unset, and
     `OT_IMAGE_TAG` pinned to the source release in `.env` (the user edits it to the new
     release first, as the release note says).
  5. Add variant **B-legacy**: the source release's own `update-full` through the wrapper. It
     must fail without data loss; the new `update-full` must then pass every B-doc assertion.
     This replaces the skipped row.
  6. `test-upgrade.sh` is 2,820 lines and in the file-size baseline. The new variants go into
     modules under `scripts/release-tests/lib/`, so the file does not grow; SH-2 splits the
     rest in phase 3a.
  7. **Verification fails closed.** Read `test_release_signing_verify.py` against this list and
     add only a missing case: the signed list is missing; it is empty (zero bytes); it lists no
     file. Each must stop the installer and the manager before any file is replaced.
  8. **Anything an install runs ships.** `test_install_closure.py`: every file the installed
     manager sources or runs, followed through `source` and `.` lines from `opentranscribe.sh`,
     is a row of `release-manifest.txt`. A file the test finds missing is added to the manifest
     in the same commit. The closure also covers the offline package: every file
     `scripts/opentr-offline.sh` and `scripts/install-offline-package.sh` source or run is
     copied by `scripts/build-offline-package.sh`. And every image a shipped script runs by
     name (`docker run <image>`) is one the install already has, or carries a digest: an
     air-gapped install cannot pull anything else. `busybox:latest` and `alpine:3` break that
     rule today (`opentranscribe.sh`, `scripts/common.sh`); they go into the test's exemption
     table with the owner CTR-3, which pins them in phase 4 and empties the table.
  9. **Both sources in the rehearsal.** `scripts/release/65-rehearse.sh` runs Scenario B once
     from v0.6.1 and once from v0.6.0, each with both variants. A criterion added to
     `release-criteria.yaml` and the call that records it change in the same commit: the
     library exits 2 on a mismatch in either direction.
- **Red, then green:** `test_user_contracts.py` fails when one flag is removed from a copy of
  the current snapshot; `test_install_closure.py` fails when one manifest row is removed in a
  temp copy; `test_release_raw_mirror.py`: a project raw URL is rewritten, another host is
  passed through untouched.
- **Checks:** `$PY -m pytest backend/tests/unit/test_user_contracts.py
  backend/tests/unit/test_release_raw_mirror.py backend/tests/unit/test_install_closure.py
  backend/tests/unit/test_release_signing_verify.py -n 0` (`PY` is `backend/venv/bin/python`);
  `scripts/safe-precommit.sh run --files <touched>` (runs `shellcheck` and `shfmt`);
  `scripts/lane-check.sh`. The scenario runs are pending the full test run.
- **Guard:** `test_user_contracts.py`; `test_install_closure.py`; both variants are required rows
  of the rehearsal report.
- **Done:** removing a flag or renaming a volume fails a unit test; B-doc and B-legacy are green
  from v0.6.1 and v0.6.0 in the phase-2 full run.

### UPG-2 The 0.7.0 manager: layout migration and handover (R4, R10)

- **Owns:** `opentranscribe.sh` (new function `migrate_install_layout`; its calls in
  `cmd_update_full`, `cmd_start` and `cmd_restart`; the wait in `perform_phased_restart`); the
  same call in `scripts/install-offline-package.sh`; new
  `backend/tests/unit/test_manager_layout_migration.py`, built on the existing stub
  `backend/tests/unit/manager_update_stub.py`. It hands the upgrade-page text to DOC-1a.
- **Steps:**
  1. `migrate_install_layout`, called from `update-full`, `start`, `restart` and the offline
     installer, doing the steps under "What the 0.7.0 manager does" in the README. The
     overlay name list is fixed in the script: every overlay name any 0.5.x or 0.6.x manifest
     shipped (`git show v0.5.0:release-manifest.txt`, and the same for v0.5.1, v0.6.0, v0.6.1),
     including the four removed ones.
  2. Stop the stack with `down --remove-orphans`. Never `-v`.
  3. The Compose preflight (2.24.0) runs before anything is stopped or moved.
  4. Handover: after the artifacts are downloaded and verified, `exec` the downloaded script with
     `update-full --continue`. `--continue` is a new, additive flag (C2).
  5. `.env` is copied to the backup and never edited.
  6. **Files a release no longer ships are archived, not left behind.** Before the new manifest
     replaces the old one, every path the old `release-manifest.txt` lists and the new one does
     not (and that is not a `preserve` entry) is moved into the same backup folder. This is how
     shipped scripts that move in phase 2 leave an install; no script name list is kept by hand.
  7. **Wait for readiness, not liveness.** `perform_phased_restart` polls `/health` today,
     which answers before the schema is at head. It polls `/health/ready` instead, with the
     same time limit, and names the failing dependency when the limit passes.
- **Red, then green:** each case of `test_manager_layout_migration.py` is written first and seen
  failing on the untouched script: the old layout is archived; a second run changes nothing; a
  backup exists before any move; no `-v` reaches the `docker` stub; the handover runs the new
  file; an old Compose version stops the run before any change; a path dropped from the manifest
  lands in the backup; the wait asks for `/health/ready`.
- **Checks:** `$PY -m pytest backend/tests/unit/test_manager_layout_migration.py
  backend/tests/unit/test_manager_script_operator_safety.py
  backend/tests/unit/test_upgrade_manager_stage_helpers.py
  backend/tests/unit/test_release_signing_verify.py -n 0`; `scripts/safe-precommit.sh run --files
  <touched>`; `scripts/lane-check.sh`. Scenario B is pending the full test run.
- **Guard:** that test; Scenario B-doc and B-legacy.
- **Done:** an install with the 0.6.x layout reaches the 0.7.0 layout with unchanged volumes and
  `.env`. Rows C5, C9, C17, C19.

### ROOT-1 Inventory and move ledger (R4, R10, R11)

- **Owns:** `inventory/move-map.tsv` (the root, `scripts/`, `backend/scripts/`, compose and
  Dockerfile rows), `inventory/root-and-scripts.md`. The other trees have their own
  ledger files and owners ([L5](00-layout-standards.md#l5-the-move-ledger-is-complete)).
- **Steps:**
  1. Start the file from `git ls-files`: one `keep` row for every tracked path under
     `scripts/`, plus a row for every root entry outside D1's allowlist, every file of
     `backend/scripts/`, every compose file and every Dockerfile outlier of D8. Columns: `old
     path`, `new path`, `keep` or `DELETE`, `work item`, `contract row`, `self-paths`, `status`.
  2. For each row list the consumers (CI, hooks, scripts, docs, tests, the manifest, the
     offline package builder and installer, the Windows `.bat` files) and classify: move (target
     from D1, D2, D4, D8, with the naming rule of L3), delete (no consumer; show the search),
     keep.
  3. **`self-paths` column.** Mark every file that finds other files from its own location:
     `rg -l 'BASH_SOURCE|dirname "\$0"|__file__' <file>`. Measured on the 179 loose files: 81
     of 87 shell scripts and 50 of 83 Python scripts do. A move changes the depth, so each such
     file needs its own path fixed in the move commit (ROOT-3).
  4. Rows for references a prefix rewrite cannot match: the backslash compose paths in
     `windows-installer/*.bat`; the installer's overlay list (9 references); the `files:` and
     `exclude:` patterns of `.pre-commit-config.yaml` that name a moved path inside an
     alternation; the `directory:` entries of `.github/dependabot.yml`; the `PACKAGES` tuple of
     `scripts/guards/check_scripts_mypy.py`.
  5. C6: every docs-site page that tells a reader to pass a compose file with `-f`. C19: every
     shipped script a docs-site page or a printed message tells a user to run by path.
  6. Confirm D2 item 7 (the two engine overlays) and find the consumer of the root `package.json`.
  7. Check the ledger: no path twice as `old`; no `new` equal to another row's `old`; every
     tracked path under `scripts/` has exactly one row.
  8. For each `.sql` file and each Windows script: its caller, or the evidence that it has none.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** every row can be approved or rejected on its evidence.

### ROOT-2 Every compose file (R4, R10)

- **Owns:** all 37 compose files; `deploy/compose/**`; the compose rows of `release-manifest.txt`;
  the overlay selector in `opentranscribe.sh` (`get_compose_files`, the `compose_overlay_*`
  functions) and the overlay list in `setup-opentranscribe.sh`; the chain-building parts of
  `opentr.sh` and `scripts/lib/*-overlay*.sh`; `scripts/build-offline-package.sh`; the compose
  paths in `windows-installer/*.bat`; the offline manager and installer
  (`scripts/opentr-offline.sh`, its three fixed overlay paths; `scripts/install-offline-package.sh`
  and `scripts/uninstall-offline-package.sh`, the overlay copies and removals), so the offline
  install layout mirrors the repo like the online one; one `libcst` line in
  `backend/requirements-dev.txt`; new `scripts/dev/apply-move-map.py` and
  `backend/tests/unit/test_apply_move_map.py`; the header line and the missing rows of each
  `inventory/move-map*.tsv` (step 0); new
  `backend/tests/unit/test_compose_config_golden.py`, `test_overlay_table.py`; every file the
  move tool rewrites a compose path in, among them `.pre-commit-config.yaml` (the
  `docker-compose[^/]*\.yml$` part of one `files:` pattern), `.github/dependabot.yml` (the
  `docker-compose` entry), `.github/workflows/pre-commit.yml` and `release-validate.yml`, and
  the docs-site pages of C6. Runs after UPG-2 has merged (both touch `opentranscribe.sh`).
- **Steps:**
  0. **Make the ledger one ledger.** The four phase-1 ledger files disagree on their header:
     `move-map.backend.tsv` has no `action` column, `move-map.backend.tsv` and
     `move-map.frontend.tsv` write column names with underscores, `move-map.tasks.tsv` puts the
     reasons in `status`. Rewrite each header and its rows to ROOT-1's columns, in this order:
     `old_path new_path action work_item contract_row self_paths status`, the reasons in a
     column of their own after `status`. Mark `self_paths` on the five `move-map.frontend.tsv`
     rows that find files from their own location and are not marked. Add `keep` rows for the
     tracked paths no ledger names: `scripts/guards/baselines/ZERO`,
     `scripts/guards/baselines/rust_unused_pub.txt`, `scripts/guards/check_baseline_zero.py`,
     `scripts/guards/check_unused_pub.py`, `scripts/guards/vendor/scip/scip.proto`,
     `backend/app/auth/identity_email_queries.py`, `backend/app/utils/identity_email.py`,
     `backend/.test_durations` (TST-8 rewrites its keys), the `tools/` directory row (RS-2), and
     every file added on `hardening/phase-0` since `b4727ed88`
     (`git diff --name-status --diff-filter=A b4727ed88 hardening/phase-0`), each with the
     domain or folder its tree's rule gives it. One commit, before the tool reads the files.
  1. Write the golden test first: the resolved configuration (`docker compose <chain> config`,
     normalised) for the chain matrix of D2, captured on the untouched tree. It needs Docker
     and no running stack, so it is the one container command this work item runs.
  2. Write `apply-move-map.py` and its test. BE-6 and FE-2 stand on this tool, so it gets a
     session of its own and an independent read of its tests before any row is applied. For
     Python imports it builds on LibCST (`rename.RenameCommand`,
     <https://libcst.readthedocs.io/en/latest/codemods.html>), not on regular expressions;
     LibCST is in the environment already but in no requirements file, so declare it in
     `backend/requirements-dev.txt` at the installed version. It reads every
     `inventory/move-map*.tsv` as one ledger and has four modes:
     - apply (`--rows <work item>`): `git mv` plus a tree-wide rewrite of references: file
       paths **and** Python module paths (imports, `mock.patch("...")` targets, `import-linter`
       contract entries, Celery `include` lists, `python -m` commands), the path keys of
       baseline and allowlist files, relative TypeScript imports (`../axios` and the like: 27
       importers of `lib/axios.ts` use the relative form), path strings written relative to
       `frontend/src/` (32 files), and Python path joins that name a moved file in parts
       (`Path(...) / "scripts" / "<file>"`, `os.path.join(..., "scripts", "<file>")`: 262 sites
       in 195 files, which a prefix rewrite of the whole path never matches);
     - `--check`: reports leftover references to an old path, and reads the syntax tree for the
       parent import form (`from app.services import <moved>`), which a text search misses;
     - `--coverage <tree>`: every tracked path of the tree has exactly one row (L5). It runs
       for `scripts`, `backend/app`, `frontend/src` and `backend/tests`; the last reads
       `move-map.tests.tsv`, which TST-8 writes before this work item starts;
     - `--self-paths`: for each moved file whose depth changes, lists every line that finds
       files from the file's own location. Two Python forms are rewritten by the tool, because
       they are unambiguous: `Path(__file__)...parents[N]` (N moves by the depth change) and a
       `.parent` chain after `__file__`. Shell lines (`BASH_SOURCE`, `dirname "$0"`,
       `"$SCRIPT_DIR/.."`, a `source` of a sibling) are listed for the work item to fix by hand.
     The test has one case per form. Python: an absolute import, the parent form, a relative
     import whose depth changes, `import a.b as c`, `patch` and `setattr` strings, a `caplog`
     logger name, an `include=` list, a baseline path key, a path joined from parts
     (`"scripts" / "<file>"`). Frontend: an alias import, a relative import (`../axios`), a
     `vi.mock` string, a dynamic `import()`, a `readFileSync` path, a path string relative to
     `src/` (`--check` reports one left over), and an `import.meta.glob` pattern (the tool
     reports a pattern that now matches fewer files).
  3. Apply the compose rows to the layout of D2. Create `deploy/compose/overlays.tsv`; both CLIs
     build their chains from it; rows marked shipped are the manifest's compose rows. Every
     compose file keeps the `docker-compose.` prefix in its name, in `services/` and `dev/`
     too: Dependabot's compose updater finds files by that name pattern
     (`.github/dependabot.yml`, the comment above the `docker-compose` entry), and a file
     renamed to `monitoring.yml` would drop out of updates with no error.
  4. `docker-compose.override.yml` becomes `deploy/compose/dev/docker-compose.dev.yml`. Additive
     dev sets are included from it, with profiles. Nothing is included from the base file.
  5. Merge the three embeddings GPU files into the embeddings set.
  5a. Decide whether `scripts/opentr-offline.sh` merges into `opentranscribe.sh` (the offline
     install would then run the same manager) or stays its own file; write the decision and its
     reason in the commit that moves the offline overlay paths.
  6. `.github/dependabot.yml`: the `docker-compose` entry reads one directory. Give it the
     directories that now hold compose files (`/`, `/deploy/compose`, `/deploy/compose/services`,
     `/deploy/compose/dev`) with the `directories` key
     (<https://docs.github.com/en/code-security/dependabot/working-with-dependabot/dependabot-options-reference>).
     Extend `backend/tests/unit/test_dependabot_yml_validity.py`: every tracked compose file
     sits in a watched directory and matches the name pattern.
  7. Read each C6 page ROOT-1 listed after the rewrite and fix any sentence the prefix change
     left wrong.
  8. Run the golden test: the resolved configuration must be equal for every chain.
- **Red, then green:** the golden test fails when one image tag is changed in a temp copy of an
  overlay; `test_overlay_table.py` fails for a compose file missing from the table;
  `test_apply_move_map.py`, on a temp git tree: a moved module's import, a `mock.patch` string, a
  `parents[2]` in a file moved one level down and a leftover reference are each handled or
  reported.
- **Checks:** `$PY -m pytest backend/tests/unit/test_compose_config_golden.py
  backend/tests/unit/test_overlay_table.py backend/tests/unit/test_apply_move_map.py
  backend/tests/unit/test_dependabot_yml_validity.py -n 0`; `$PY scripts/dev/apply-move-map.py
  --check`; `--coverage` for `scripts`, `backend/app`, `frontend/src` and `backend/tests`;
  `scripts/validate-deployments.sh --json`; the CLI and manifest unit tests
  (`$PY -m pytest backend/tests/unit -k "opentr or manifest or manager" -n 4`);
  `scripts/lane-check.sh`; `scripts/safe-precommit.sh run --files <touched>`. Scenario A, B and
  the offline scenario are pending the full test run.
- **Guard:** `test_overlay_table.py` (every compose file is in the table; every row exists;
  shipped rows equal the manifest); the golden test; `guard-root-entries`.
- **Done:** one compose file at the root; every `--with-*` flag of `opentr.sh` and every mode of
  `opentranscribe.sh` resolves as before. Rows C4, C5, C6, C7, C16.

### ROOT-3 Root directories, `scripts/` layout, Dockerfile outliers (R1, R4)

- **Owns:** the D1 rows other than compose; `scripts/**` and `backend/scripts/**` (paths, and
  inside a moved file only the lines that find other files from its own location); the
  non-compose rows of `release-manifest.txt`; the four Dockerfile outliers of D8 with their
  ignore files and the `dockerfile:` lines that name them; the `files:` and `exclude:` patterns
  of `.pre-commit-config.yaml` that name a moved path; the `PACKAGES` tuple of
  `scripts/guards/check_scripts_mypy.py`; the `directory:` entries of `.github/dependabot.yml`
  for the moved Dockerfiles (`/engine/docker`, `/docker/keycloak`), the moved pip folders
  (`/scripts/live_goldens`, `/scripts/model_parity`, `/scripts/perf/load`) and the root npm entry
  if the root `package.json` goes; if it goes, also `NPM_DIRS` in `scripts/dependency-audit.py`,
  `backend/tests/unit/test_dependency_audit.py` and `test_dependency_diff.py`;
  `layout_root.txt` and `layout_scripts.txt`; new
  `backend/tests/unit/test_dockerfile_rules.py`, with the path rule of D8 only (CTR-3 adds every
  other rule in phase 4).
- **Steps:**
  1. Delete what the ledger marks dead, one commit per area, with the evidence in the message.
     Run `guard-markdown --tighten` after deleting `.claude/v0.5.0-release-plan.md` (2 entries).
     The root `package.json` goes only with all of its consumers in the same commit:
     `NPM_DIRS` in `scripts/dependency-audit.py`, the two tests that name it
     (`test_dependency_audit.py`, `test_dependency_diff.py`) and the root npm entry of
     `.github/dependabot.yml`. `README-OFFLINE.md` stays in phase 2: `build-offline-package.sh`
     still copies it and `install-offline-package.sh` names it (AUD-2 replaces both in phase 5).
     A row XL-3 struck from `DELETE` is kept (`backend/scripts/db_inspect.py`,
     `backend/scripts/test_cloud_asr.py`: docs run them).
  2. Apply the root rows (monitoring, demo, Windows installer, security reports, assets and the
     rest), updating bind paths in the same commit.
  3. Apply the `scripts/` rows in groups, one commit per group (dev, test, build, engine, ops,
     security, bench, guards), and the manifest paths in the same commit as the files they name.
  4. **In each group's commit, fix the moved files' own paths.** Run `apply-move-map.py
     --self-paths`: it rewrites the two Python forms and lists the shell lines. Fix each listed
     line by hand (one more `/..` for a repo-root line; the new relative path for a sibling
     `source`). Nothing else in a moved file changes.
  4a. `backend/scripts/`: the six boundary-benchmark files stay (D4 exception: they import
     `app.*`, and `backend/tests` imports them as `scripts.<name>`); their rows are `keep`.
  5. Update by hand what a prefix rewrite cannot reach (ROOT-1 step 4 lists each): the hook
     patterns with alternations, `PACKAGES`, the Dependabot directories.
  6. Write the Dockerfile path rule first (`test_dockerfile_rules.py`) and watch it fail on the
     four outliers; then apply the Dockerfile rows, and it passes. The engine build context
     stays the repo root. A test image's Dockerfile may sit beside its test
     (`deploy/compose/dev/<name>/Dockerfile`, `deploy/helm/tests/<name>/Dockerfile`).
  7. Regenerate the index in `scripts/README.md`.
- **Red, then green:** after each group, for every moved shell script: `bash -n <script>`;
  `shellcheck -x --severity=info --include=SC1090,SC1091 <script>` reports no `source` that
  cannot be found; and, only for a script that has a `--help` branch (`rg -l -- '--help'
  <script>`), `<script> --help` exits 0 from the new path. Never run a script that has no
  `--help` branch: without one it would do its real work. A script with a wrong root line fails
  these at once. `check-hooks-apply` fails for a hook whose pattern no longer matches a file, and
  passes after step 5.
- **Checks:** `$PY scripts/dev/apply-move-map.py --check` and `--coverage scripts`;
  `scripts/safe-precommit.sh run --files <touched>` (runs `shellcheck`, `shfmt`, `hadolint`,
  `check-hooks-apply`, `check-useless-excludes`); `$PY -m pytest
  backend/tests/unit/test_compose_config_golden.py backend/tests/unit/test_dependabot_yml_validity.py
  backend/tests/unit/test_install_closure.py backend/tests/unit/test_lane_check.py
  backend/tests/unit/test_precommit_stage_ci_parity.py -n 0`; the unit tests that run a moved
  script (`$PY -m pytest backend/tests/unit -k "<script name>" -n 4`); `scripts/lane-check.sh`.
  Image builds are pending the full test run.
- **Guard:** `guard-root-entries` and `guard-scripts-layout` with empty baselines, both on the
  `ZERO` list (`guard-root-entries` after RS-2 and AUD-2 remove the last two entries: `tools/`,
  which stays with its reason until the paper benchmark has run, and the offline README); the
  path rule of `test_dockerfile_rules.py`.
- **Done:** the root matches D1; `ls scripts` shows only directories and two docs; every moved
  script still finds its libraries and the repo root. Rows C1, C10, C12, C16, C19.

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
  `backend/app/core/settings_*.py` (under `core/settings/` after BE-6), the admin settings API,
  one Alembic revision, `backend/openapi.json` and `frontend/src/lib/api/generated/`
  (regenerated), and the three `sql_layer.txt` lines of `system_settings_service.py` (12 sites).
  Runs after BE-3 and after BE-9a, BE-9b, BE-9c and JOB-4 have merged.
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
  `guard-raw-env`; `openapi-snapshot` regenerated; `guard-sql-layer --empty` lists nothing for
  `system_settings_service.py`.
- **Guard:** a test that every registry key resolves through the one function; a test over the
  Alembic revisions that none seeds a registry key. With its three lines gone, `sql_layer.txt`
  is empty: ENV-1 adds it to the `ZERO` list.
- **Done:** no (b) name is read anywhere but the resolver; Scenario B shows a v0.6.1 `.env` value
  still in force. Row C8.

### ENV-2a, ENV-2b Admin pages for the moved settings (R5)

Two work items by area, with separate files: **ENV-2a** authentication, security and
organisation settings; **ENV-2b** search, models, tasks and the rest. ENV-2a starts when ENV-1
and FE-7 (plan 08) have merged: FE-6, FE-9 and FE-7 edit the same settings components and FE-7
the same locale files. ENV-2b follows ENV-2a. Both finish before FE-3 starts on the settings
components. A work item starts no stack: each lists the pages to open (light, dark, RTL) in its
report, and the coordinator opens them at the phase exit.

- **Owns:** the settings pages of its area under `frontend/src/components/settings/`; its keys in
  the 12 locale files.
- **Steps:** add each moved setting to its page with the existing form pattern; show the source
  ("set in `.env`", "default"); add copy in all 12 locales; list each page to open in light, dark
  and RTL.
- **Checks:** `npm run check`; related vitest; `i18n-parity`.
- **Guard:** a test that every registry key marked editable has a form field.
- **Done:** every (b) setting of the area is editable in the UI. Layout changes wait for the UX
  audit; adding fields to existing pages does not.

### ENV-3 The short `.env.example` and the reference page (R5, R10)

- **Owns:** `.env.example`; `docs-site/docs/configuration/environment-variables.md` and its
  generator (and, for step 8 only, new `docs-site/docs/operations/task-recovery.md`); compose
  default expressions; the installer's `.env` writer; the env report of `update-full`;
  `scripts/lib/stale-env-values.sh`; the default line of `scripts/lib/engine-overlay.sh`;
  `backend/tests/unit/test_opentr_engine_overlay.py` and `test_compose_engine_scale.py`; the
  lines that name `ENABLE_VRAM_PROFILING`. Runs after UPG-2, ROOT-2 and ENV-1.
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
  6. Names that are still read stay: `FLOWER_URL_PREFIX` (compose, `opentr.sh`,
     `scripts/gpu-scale-smoke.sh`) and `DETECTED_DEVICE` (`setup-opentranscribe.sh`) keep their
     reference rows. `ENABLE_VRAM_PROFILING` is read by nothing: delete it from `.env.example`
     and the reference page, and the lines that name it in the benchmark scripts.
  7. The engine GPU default of the shipped compose files is `0`, the first card, as on any
     single-GPU host (`docker-compose.engine-gpu.yml`, `docker-compose.gpu.yml`:
     `${ENGINE_GPU_DEVICE_ID:-0}`). The rule "never GPU 0" is this development host's policy and
     lives in the dev launcher only (`scripts/lib/engine-overlay.sh` exports its own default).
     Move the assertion of `test_engine_gpu_overlay_never_names_gpu_zero` from the compose file
     to the launcher, and update `test_compose_engine_scale.py`. Red first: the moved test fails
     on a launcher that defaults to `0`.
  8. If the reference page is regenerated before AUD-10 runs (phase 5), apply the `Task
     Recovery` split row of `inventory/docs-structure.tsv` first: the section moves verbatim to
     `operations/task-recovery.md`, and its inbound anchors are re-pointed.
- **Checks:** the golden config test (an empty `.env` resolves as before); installer unit tests.
- **Guard:** env-count ratchet; reference-coverage test; default-equality test; hook
  `env-reference-current`.
- **Done:** 30 names or fewer in 80 lines or fewer; a v0.6.1 `.env` resolves to the same
  configuration in Scenario B. Rows C8, C9.

## Release note text

For `CHANGELOG.md` under v0.7.0 and the upgrade page. DOC-1a places it; the anchor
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
> grep '^OT_IMAGE_TAG=' .env          # 4. if this prints a 0.6.x tag, edit .env: OT_IMAGE_TAG=v0.7.0
> ./opentranscribe.sh update-full     # 5. downloads 0.7.0, archives the old overlays, migrates, starts
> ./opentranscribe.sh download-models # 6. provision the engine's models
> ./opentranscribe.sh restart && ./opentranscribe.sh status
> ```
>
> Your `.env`, data, volumes and certificates are not changed by the upgrade (step 4 is your own
> edit: `update-full` takes its files from the release `OT_IMAGE_TAG` names). Instead of steps 3
> to 5 you can re-run the installer command in the same folder; it checks every file against the
> release's signed file list before it writes one. **If you already ran `update-full` with the
> 0.6.x script** and it stopped with an error, your data is intact and the 0.7.0 manager is on
> disk: run `./opentranscribe.sh update-full` once more, then step 6. Scripts under `scripts/`
> moved into subfolders; the old copies are in `backups/layout-<time>/`. If you start compose by
> hand with `-f docker-compose.<name>.yml`, those files are now under `deploy/compose/`;
> `./opentranscribe.sh compose-files` prints the chain.

The release is signed (`release-artifacts.sums` and its signature; the upgrade page already has
a "Signed downloads" section). The manager fetched in step 3 is the one file the user downloads
before any check can run, which is why the note names the installer command as the alternative.
The section of `operations/upgrading-to-0-7-0` headed "Update with `update-full`, not `update`"
tells a 0.6.x user to run the old `update-full`; DOC-1a replaces it with this text.

## Depends on

Phase 0 of plan 12 (guards) and plan 02 (trusted tests). Plans 05, 11 and 14 build on its layout.
`doctor` and the `footprint` command are FP-4 in plan 05.
