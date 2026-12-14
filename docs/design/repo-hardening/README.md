# Repo hardening

The backend and frontend were made modular, the media pipeline was rewritten in Rust, and the
database layer was redone. This work gives everything around those rewrites the same pass, so the
repo serves the people who install and use it, the people who deploy it for others, and the
people who change it.

**Start with the [requirements](00-requirements.md) (R1-R14).** Every plan and work item names the
requirement ids it serves. The [traceability table](#traceability) maps each requirement to its
work items and to the guard or test that proves it. Cross-cutting choices are in the
[structural decisions](00-structural-decisions.md) (D1-D10), each with the published guideline it
follows.

## Plans and status

The plan files are the tracker for this work. Each opens with a status header (`Status: planned |
in progress | in review | done`, requirements, dependencies, work items). Issues #1397-#1405
exist and are closed when their plan is complete. Plans 10-14 are tracked in their files only.

| # | Plan | Tracked in | Status | Owns |
|---|---|---|---|---|
| 01 | [Documentation truth](01-documentation-truth.md) | #1397 | planned | Claims in docs, the `docs/` folder, the `CLAUDE.md` guides |
| 02 | [Test suite and harness](02-test-suite-and-harness.md) | #1398 | planned | Tests, gate scripts, CI pipeline shape |
| 03 | [Dependencies and supply chain](03-dependencies-and-supply-chain.md) | #1399 | planned | Manifests, licence, advisory and SBOM gates, acknowledgements |
| 04 | [Repo root, scripts and configuration](04-repo-root-scripts-and-config.md) | #1400 | planned | Root entries, compose paths, the CLIs, `scripts/`, `.env`, the upgrade path |
| 05 | [Deployment footprints](05-deployment-footprints.md) | #1403 | planned | Home and scale-out layouts |
| 06 | [Backend code structure](06-backend-code-structure.md) | #1401 | planned | `backend/app` except tasks |
| 07 | [Background jobs](07-background-jobs.md) | #1402 | planned | `backend/app/tasks`, Celery wiring |
| 08 | [Frontend structure and accessibility](08-frontend-structure-and-accessibility.md) | #1404 | planned | `frontend/` |
| 09 | [Observability](09-observability.md) | #1405 | design only | A tracing design note; the build is feature work for a later release |
| 10 | [Rust workspace](10-rust-workspace.md) | its plan file | planned | `engine/`, `tools/engine-spikes/` |
| 11 | [Containers](11-containers.md) | its plan file | planned | Dockerfiles, build contexts, image hygiene |
| 12 | [Cross-language drift audit](12-cross-language-drift-audit.md) | its plan file | planned | The audits and the all-language guards |
| 13 | [Audience paths](13-audience-paths.md) | its plan file | planned | READMEs, docs-site structure, density and screenshots |
| 14 | [Kubernetes Helm chart](14-kubernetes-helm-chart.md) | its plan file | planned | `deploy/helm/`, its test leg |

Measured lists that work starts from are in [`inventory/`](inventory/): every `.env` name with a
first-pass class, and every docs-site page with its size, flags and target section.

## Four priorities

| Priority | Today | Target | Work items | Guard |
|---|---|---|---|---|
| An inviting root README | 230 lines, 24 headings; a 622-line offline README beside it | At most 80 lines: what it is, one neutral image, three strengths, a quickstart of three steps or fewer, links out | AUD-2 | `guard-readme-budget` |
| One compose file at the root | 37 | 1, in v0.7.0 | ROOT-2, UPG-2 | `guard-root-entries`, golden config test |
| A small `.env` | 523 names, 1,223 lines | At most 30 names in 80 lines; 294 names become admin settings; about 90 go to a reference page | ENV-0 to ENV-3 | env-count ratchet, coverage and default tests |
| A lean docs site | 130 pages, 279K words, 55 pages over 200 lines, 31 screen pages with no image | Nine sections plus a "Run it for a team" path; every page at most 200 lines; every screen page shows its screen | AUD-1, AUD-3 to AUD-9 | `guard-docs-pages` |

## Measured starting point (2026-12-13, branch off `release/v0.7.0`)

| What | Count |
|---|---|
| Tracked root entries | 82 (62 files, 37 of them `docker-compose*.yml`; 20 directories) |
| `scripts/` | 881 files; 178 loose files and 37 directories at its top level |
| Other script homes | `backend/scripts` 22, `backend/app/scripts` 71, `frontend/scripts` 20 |
| Shell | 254 files, 68.8K lines; three root CLIs total 8,835 lines |
| `.env.example` | 1,223 lines, 523 names (302 active, 221 commented) |
| Compose | 209 interpolated names, 75 of them not in `.env.example`; 415 inline defaults |
| Backend app / tests (Python) | 1,663 files, 358K lines / 3,259 files, 714K lines |
| Frontend `src/` (no tests) | 1,084 files, 237K lines; 919 test files |
| Engine (Rust) | 33 crates plus `xtask`, 1,206 files, 278K lines |
| Dockerfiles | 10, in 6 directories |
| READMEs | 52 tracked; the longest outside the root are 986, 509, 493, 423 and 421 lines |
| `CLAUDE.md` guides | 100 files, 13,534 lines; 13 files within 12 lines of the 400-line cap; none in `engine/` |
| `docs/` | about 556 files, 65 MB (60 MB is one profile-data folder); 57 loose files |
| Docs site | 130 pages, 32K lines |
| Pre-commit hooks | 98 ids; 28 ratchet baselines, 13 of them empty |

## What already guards the repo

No work item adds a guard that exists. `scripts/lane-check.sh --list` prints the fast ones.

| Concern | Existing guard |
|---|---|
| Python layering | `import-linter` contracts in `backend/pyproject.toml` (145 recorded edges, 105 marked for removal); `guard-api-boundary`; `guard-sql-layer` |
| Dead code | `guard-vulture` (Python), `guard-knip` plus madge cycles (frontend), `engine-shear` and rustc lints, `unreachable_pub` denied (Rust) |
| Duplicates | `guard-duplicates` (jscpd; Python, TypeScript, Svelte only) |
| Size | `guard-file-size` (1,000 lines; Svelte script 600; `CLAUDE.md` 400) |
| Suppressions | `guard-suppressions`, `guard-hidden-mypy`, Rust `allow_attributes = "deny"` |
| Unused packages | `guard-deptry`, `guard-knip`, `engine-shear` |
| Advisories | `engine-deny` blocks; the Python and npm audits report only; OSV, CodeQL, Scorecard, dependency review and secret scanning run |
| Docs paths | `guard-doc-references` |
| Settings | `guard-raw-env` (baseline empty), `test_settings_fields_documented.py` |
| Contracts | `openapi-snapshot`, `api-types-current`, `live-types-current`, `engine-proto-drift`, `buf-breaking` |
| Tests | `audit-tests` (21 detectors), frontend `test:audit`, mutation ratchet, coverage floor |
| Shell, Docker, CI | `shellcheck`, `shfmt`, `hadolint`, `actionlint`, `zizmor` |

The gaps are closed by XL-G ([plan 12](12-cross-language-drift-audit.md)) and DEP-5
([plan 03](03-dependencies-and-supply-chain.md)).

## Order of work

| Phase | Work items | Why here | Hands on |
|---|---|---|---|
| 0 Safety net | UPG-1, UPG-2; XL-G; DEP-5; DOC-1; TST-1 | Nothing moves until the upgrade path, the contracts and the guards can catch a break | Contract snapshots, the new manager's migration, all-language ratchets, blocking audits, true user docs |
| 1 Inventory (read-only) | ROOT-1, ENV-0, XL-1, XL-2, XL-3, BE-1, JOB-1, DEP-1, RS-1, CTR-1, FE-1, AUD-1 | One measured, verified list per area before anything changes | The move ledger, deletion lists, findings under `inventory/` |
| 2 Delete, then move (one change at a time) | ROOT-2, ROOT-3, DOC-2, RS-2 | Dead files are deleted, never moved; shared references are rewritten by one change at a time | The final paths; one compose file at the root |
| 3a Code structure, first half | BE-2 to BE-6, BE-9; JOB-2, JOB-3; RS-3, RS-4; SH-1; CLI-1; TST-3, TST-4 | Each owns a separate directory | Clean modules, the queue map, a modular CLI |
| 3b Code structure, second half | BE-7, BE-8; RS-5; XL-4; DEP-2; TST-5; ENV-1, ENV-2a, ENV-2b, ENV-3; FE-2 to FE-8 | Follows 3a's splits; settings follow the constants split | Tiered settings, typed packages, the frontend passes |
| 4 Deployment | FP-1, FP-2, FP-4, FP-5; K8S-1 to K8S-4; CTR-3; DEP-3, DEP-4; OBS-1 (design note) | Needs the queue map, the compose layout and the settings tiers | Footprints, the chart, image rules, acknowledgements |
| 5 Docs last | AUD-2 to AUD-9; DOC-3a to DOC-3c | Paths, commands and settings are final only now | Audience paths, shorter `CLAUDE.md` guides |
| 6 Converge | XL-5, TST-6; then the one release rehearsal | Re-audit until nothing new is found | The standards page with end values |

Screen-level frontend work (FE-3 to FE-5) waits for the owner's UX audit (#125).

Each phase lands on `release/v0.7.0` as one merge commit, phase 3 as two. The code before this
work is kept on the local branch `backup/pre-hardening` (commit b3f5f2d42), and a return-point
branch `backup/hardening-phase-<n>` is made after each green phase. Rolling back to a phase means
resetting the unpublished release branch to that return point; later phases build on earlier
moves, so a single phase is not reverted from the middle.

## How a file is never moved twice

1. **One ledger.** ROOT-1 writes `inventory/move-map.tsv`: `old path`, `new path` or `DELETE`,
   `work item`, `contract row`, `status`. Every plan's moves are rows in it. A path appears once
   as `old`, and no `new` path is another row's `old`.
2. **Delete before move.** Dead scripts, overlays and docs are deleted first, with evidence.
3. **Move before split.** A file is split or refactored only after its move has merged. A split
   writes its parts straight into their final package (BE-4, BE-5).
4. **Moves are pure.** A move commit holds `git mv` and reference updates only.
5. **One tool.** `scripts/dev/apply-move-map.py` (ROOT-2) applies ledger rows and rewrites
   references tree-wide, including the backslash paths of the Windows scripts, which get their
   own rows.

## Upgrade and compatibility

Installed users run `opentranscribe.sh`, installed by `setup-opentranscribe.sh`, with their own
`.env`. The rule "no backwards-compatibility shims" is about internal code paths; the rows below
are a public contract. Versioning follows [Semantic Versioning](https://semver.org/): a `0.y`
release may break things, and this plan chooses to avoid that wherever it can.

Approaches, in order of preference: **(a)** keep stable; **(b)** migrate automatically, once,
idempotently, with a backup first; **(c)** deprecate with a warning and a dated removal;
**(d)** breaking change with exact manual steps in the release notes.

| # | Contract | Measured | Approach |
|---|---|---|---|
| C1 | `opentranscribe.sh`, `setup-opentranscribe.sh`, `release-manifest.txt`, `.env.example` at the root | Fetched by path by every published updater and the install command | (a) Never moved or renamed. Fetching the 0.7.0 manager first is part of the 0.6.x upgrade (C5) |
| C2 | `opentranscribe.sh` subcommands and flags | 18 subcommands, 22 flags | (a) Snapshot test; a removal fails |
| C3 | Installer inputs | 19 flags, 10 `OPENTRANSCRIBE_*` variables | (a) Snapshot test |
| C4 | Base file `docker-compose.yml` at the install root | First `-f` of every chain; its directory sets the project name and every volume name | (a) Never moved |
| C5 | Shipped overlays at root paths | 11 in the manifest, plus the offline overlay | (d) for the 0.6.x updater: it cannot upgrade to 0.7.0, with or without this move (below). (b) in the 0.7.0 manager: it archives the old root overlays and uses `deploy/compose/` |
| C6 | Overlays a docs page tells users to pass with `-f` | ROOT-1 lists them | (d) The pages are updated in v0.7.0; `./opentranscribe.sh compose-files` prints the chain |
| C7 | Dev, test and bench overlays | 23 files | Not a user contract; `opentr.sh` flags stay |
| C8 | `.env` variable names | 523 names | (a) A value a user has set is honoured after upgrade. A setting that moves to the admin UI resolves database, then `.env`, then coded default (D5), and a seeded default row never hides a `.env` value. The name then leaves the shipped `.env.example`. A forced rename is (c): the old name is read for two minor releases |
| C9 | The `.env` file | User-owned | (a) Never rewritten without a backup and a prompt; byte-identical across the upgrade |
| C10 | Named volumes and bind paths | 13 named volumes; `./models`, `./nginx/ssl`, `./secrets`, `./backups` | (a) `nginx/` stays at the root: it holds user certificates |
| C11 | Service and container names | Used by `logs`, `restart`, dashboards | (a) Existing installs stay on the `standard` footprint |
| C12 | Image names, tags and override variables | `opentranscribe-{backend,backend-lite,frontend,docs,engine}`, `OT_IMAGE_TAG` | (a) |
| C13 | Ports and API routes | Port variables; the OpenAPI snapshot | (a) |
| C14 | Docs URLs | 130 pages; 10 URLs printed by scripts or the app | (a) No file moves; a merged or moved page gets a redirect (b). The `upgrading#common-upgrade-issues` anchor that 0.6.x prints stays and carries the recovery line |
| C15 | Backup, restore and rollback | Scenario B | (a) |
| C16 | Windows installer files | 10 files; two `.bat` files hard-code compose paths | (a) Names stay; the compose paths inside them are ledger rows |
| C17 | Minimum Docker Compose version | The installer checks only that Compose exists; the shipped base file already needs 2.24.0 (`env_file` with `required`) | (a) No new floor. The 0.7.0 manager checks for 2.24.0 before it changes anything |
| C18 | Helm chart values | New | Chart version `0.x`, marked experimental; SemVer allows changes until `1.0`, each recorded in the chart's changelog |

### The 0.6.x updater cannot upgrade to 0.7.0

Read from the v0.6.1 tag: its `update-full` downloads every path in the new manifest, then
restarts the stack **in the same process** with its own in-memory list of root overlay names. It
never runs the script it just downloaded. That restart fails against the 0.7.0 base file whatever
the layout: the base file needs an engine secret file that only the 0.7.0 manager creates, and
the old selector still adds overlays 0.7.0 no longer ships. So a "fetch the new manager first"
step is required in any case, and moving the overlays in the same release costs users nothing
more.

### What the 0.7.0 manager does (UPG-2)

On every `update-full`, `start` and `restart`, and in the offline installer:

1. Detect the old layout: any root `docker-compose.*.yml` other than the base file.
2. Copy those files and `.env` to `backups/layout-<UTC timestamp>/`.
3. `docker compose -p <project> down --remove-orphans`. Volumes are untouched; `-v` is never used.
4. Move the old root overlays into the backup folder, by a fixed list of every overlay name any
   0.5.x or 0.6.x release shipped.
5. Create the engine secret and the live keys.
6. Check the Compose version (2.24.0) and stop before anything else changes if it is too old.
7. Continue the normal update.

A second run changes nothing. `update-full` also hands over: after the download it re-executes
the downloaded script, so later releases can change layout with no manual step.

### How the rehearsal proves it

Scenario B (`scripts/release-tests/test-upgrade.sh`) is extended, from v0.6.1 and v0.6.0, in two
variants. Both use a `curl` shim that serves the tree under test at the release URL.

- **B-doc, the documented path:** back up, stop with the old script, fetch the new manager,
  `update-full`. Assert: project and volume names unchanged; data counts unchanged; `.env`
  byte-identical; `backups/layout-*` holds the old overlays; no root compose file but the base;
  no container of a removed service; the chosen chain names `deploy/compose/` paths; the engine
  is ready; the C2 and C3 surfaces hold.
- **B-legacy, the user who ran the old `update-full` first:** it fails without data loss
  (volumes present, rows intact). Running the new `update-full` then passes everything B-doc
  asserts.

Scenario A proves the layout for fresh installs, and the offline scenario proves the offline
path. They run with the layout move and again in the release rehearsal.

### Breaking changes for the v0.7.0 release notes

Recorded in `CHANGELOG.md` under v0.7.0 ([Keep a Changelog](https://keepachangelog.com/)) and on
the upgrade page. The full text with commands is in
[plan 04](04-repo-root-scripts-and-config.md#release-note-text).

1. The 0.6.x `update-full` cannot upgrade to 0.7.0. Fetch the 0.7.0 `opentranscribe.sh` first,
   then run its `update-full`. If the old one was already run, run the new one once more.
2. Compose overlays moved to `deploy/compose/`. A hand-written `-f docker-compose.<name>.yml`
   needs the new path.

## Rules for every work item

- **Owned files.** A work item writes only the paths it lists. Two items never write one file at
  the same time; where they share a file, the plan gives the order.
- **Checks before hand-in:** `scripts/lane-check.sh`; `scripts/safe-precommit.sh run --files`;
  unit tests for the code touched. Tests that need a database, the stack or a GPU are listed as
  pending the full test run. A read-only item states "n/a, read-only" and is verified by XL-3.
- **Every guard is proven and wired:** plant a violation and watch it fail; run it in
  pre-commit, in CI and in `lane-check.sh` alike.
- **Findings are fixed, not silenced.** No `_unused` renames, no blanket ignores. Code is deleted,
  or kept with a written reason. A baseline only shrinks. A bug found while cleaning gets a test
  that fails first, in its own commit.
- **Replace means delete:** the old internal path goes in the same change. User-facing contracts
  follow the table above.
- **Published guidelines first (R14):** each design choice cites the official doc or guide it
  follows; a departure is stated with its reason.
- **Stack** only through `./opentr.sh`; no process is killed; `.env` is never read.
- **Commits:** one concern each, conventional message with one scope, hooks on.
- **UI copy** lands in all 12 locales.
- **Status:** the last commit of a work item updates its plan's `Status` line and the table above.

## Traceability

| Requirement | Phases | Work items | Guard or test that proves it |
|---|---|---|---|
| R1 Whole-repo review and organisation | 1-5 | Every inventory (ROOT-1, BE-1, JOB-1, FE-1, RS-1, CTR-1, XL-1, XL-2, DEP-1, AUD-1); ROOT-3, DOC-2, DOC-3a..c, RS-2, RS-3, RS-5, CTR-3, BE-6, FE-2, FE-7, DEP-2, CLI-1 | `guard-root-entries`, `guard-scripts-layout`, the `docs/` layout test, the layering test with the crate map, `test_dockerfile_rules.py`; XL-5's end value for every starting metric |
| R2 Drift fixed in every language | 0, 1, 3, 6 | XL-G, XL-1..5, SH-1; BE-1..7, BE-9; JOB-1..3; FE-1, FE-3..6, FE-8; RS-1, RS-4, RS-5; TST-3, TST-4; CLI-1; DEP-2 | `guard-duplicates` over Python, TypeScript, Svelte, Rust and shell; `guard-vulture`, `guard-knip` in both modes, `engine-shear`, the unused-`pub` ratchet, the shell-helper guard, `import-linter`; every baseline only shrinks |
| R3 READMEs | 5 | AUD-2 | `guard-readme-budget`: root at most 80 lines; every tracked README in a shrinking baseline; no offline README at the root |
| R4 Compose files and root | 0-2 | XL-G, ROOT-1, ROOT-2, ROOT-3, RS-2, UPG-2 | `guard-root-entries` (82 to 32, one compose file); `test_overlay_table.py`; `test_compose_config_golden.py` |
| R5 A small `.env` | 1, 3b | ENV-0, ENV-1, ENV-2a, ENV-2b, ENV-3 | Env-count ratchet (30 names, 80 lines); reference-coverage and default-equality tests; resolver precedence tests, including a seeded row; form-field test; `i18n-parity`; `guard-raw-env` |
| R6 Docs site | 0, 1, 5 | DOC-1, DOC-2, AUD-1, AUD-3..9; pages from FP-5, K8S-4, DEP-4 | `guard-docs-pages` (routes, 200-line budget, image on screen pages); `guard-doc-references` with commands; the docs build |
| R7 Acknowledgements | 4, 5 | DEP-3, DEP-4, AUD-2 | Hook `acknowledgements-current` |
| R8 Kubernetes and Helm | 4, 6 | K8S-1..4 | Hook `helm-static`; the CPU and GPU install as a test-matrix stage and rehearsal scenario; the GPU UUID assertion; `test_helm_compose_parity.py` |
| R9 Deployment footprints | 3a, 4, 6 | JOB-3, FP-1, FP-2, FP-4, FP-5 | Queue-coverage test; the footprint data file test; the fresh-install scenario per footprint with a measured row |
| R10 Existing users keep working | 0, 2, 3b, 6 | UPG-1, UPG-2, ROOT-1, ROOT-2, ENV-1, ENV-3, FP-2, FP-4, JOB-3, AUD-3 | `test_user_contracts.py`; the handover and migration tests; Scenario B-doc and B-legacy from v0.6.1 and v0.6.0; the route snapshot |
| R11 Execution-ready plans | all | Each work item states owned files, steps, checks, guard and done; bounded deep-dives are the tables in D2 and plans 05, 11, 14 | XL-3's adversarial pass; TST-1 and TST-5 keep tests falsifiable and the harness honest; an independent review per phase |
| R12 Process and standards | all | The phase order, the move ledger, one change at a time in phase 2; TST-6; BE-2, BE-8, BE-9, CTR-3; FE-3..5 after the UX audit | The ledger check at each merge; the "How each standard is checked" tables in plans 06, 08, 10, 11; both pre-commit stages in every full test run |
| R13 Quality and security gates | 0, 3, 4, 6 | XL-G (duplicates in Rust and shell, knip production mode, unused Rust `pub`, endpoint and task usage); DEP-5 (blocking audits, one allowlist, release preflight, Dependabot coverage); RS-1, RS-4; FE-8; CTR-3; XL-5 | Each gate fails on a planted defect and runs in pre-commit, CI and `lane-check.sh`; `test_precommit_stage_ci_parity.py`; the release preflight refuses a known high advisory; Scorecard before and after |
| R14 Cited guidelines | all | "Guidelines followed" in the structural decisions; a "Sources" line in each plan | The phase review asks: does every new convention cite a published guideline, and is every departure stated? |
