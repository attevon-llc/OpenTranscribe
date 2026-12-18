# Repo hardening

The backend and frontend were made modular, the media pipeline was rewritten in Rust, and the
database layer was redone. This work gives everything around those rewrites the same pass, so the
repo serves the people who install and use it, the people who deploy it for others, and the
people who change it.

**Start with the [requirements](00-requirements.md) (R1-R18).** Every plan and work item names the
requirement ids it serves. The [traceability table](#traceability) maps each requirement to its
work items and to the guard or test that proves it. Cross-cutting choices are in the
[structural decisions](00-structural-decisions.md) (D1-D10) and the
[layout standards](00-layout-standards.md) (L1-L6), each with the published guideline it
follows.

**Version 2 of this plan (2026-12-17).** Re-checked against the release branch at 874949b7d,
after the dependency-advisory gate merged. Added: R15 (every baseline ends at zero), R16 (hooks
pass on the whole repo at every phase exit), R17 (layout standards and a complete move ledger),
R18 (fix what is broken today and prove the app works). [Plan 15](15-cleanup-to-zero-and-gates.md)
holds the measurements, the baseline table, the phase exit gates and the release round. The
[lessons adopted](#lessons-adopted) table maps a sister project's lessons to work items.

## Plans and status

The plan files are the tracker for this work. Each opens with a status header (`Status: planned |
in progress | in review | done`, requirements, dependencies, work items). Issues #1397-#1405
exist and are closed when their plan is complete. Plans 10-15 are tracked in their files only.
No new issue is opened for this work.

| # | Plan | Tracked in | Status | Owns |
|---|---|---|---|---|
| 01 | [Documentation truth](01-documentation-truth.md) | #1397 | planned | Claims in docs, the `docs/` folder, the `CLAUDE.md` guides |
| 02 | [Test suite and harness](02-test-suite-and-harness.md) | #1398 | planned | Tests, gate scripts, CI pipeline shape |
| 03 | [Dependencies and supply chain](03-dependencies-and-supply-chain.md) | #1399 | in progress (phase-1 audit done) | Manifests, licence, advisory and SBOM gates, acknowledgements |
| 04 | [Repo root, scripts and configuration](04-repo-root-scripts-and-config.md) | #1400 | in progress (phase-1 audit done) | Root entries, compose paths, the CLIs, `scripts/`, `.env`, the upgrade path |
| 05 | [Deployment footprints](05-deployment-footprints.md) | #1403 | planned | Home and scale-out layouts |
| 06 | [Backend code structure](06-backend-code-structure.md) | #1401 | in progress (phase-1 audit done) | `backend/app` except tasks |
| 07 | [Background jobs](07-background-jobs.md) | #1402 | in progress (phase-1 audit done) | `backend/app/tasks`, Celery wiring |
| 08 | [Frontend structure and accessibility](08-frontend-structure-and-accessibility.md) | #1404 | in progress (phase-1 audit done) | `frontend/` |
| 09 | [Observability](09-observability.md) | #1405 | design only | A tracing design note; the build is feature work for a later release |
| 10 | [Rust workspace](10-rust-workspace.md) | its plan file | in progress (phase-1 audit done) | `engine/`, `tools/engine-spikes/` |
| 11 | [Containers](11-containers.md) | its plan file | in progress (phase-1 audit done) | Dockerfiles, build contexts, image hygiene |
| 12 | [Cross-language drift audit](12-cross-language-drift-audit.md) | its plan file | in progress (phase-1 audit done) | The audits and the all-language guards |
| 13 | [Audience paths](13-audience-paths.md) | its plan file | in progress (phase-1 audit done) | READMEs, docs-site structure, density and screenshots |
| 14 | [Kubernetes Helm chart](14-kubernetes-helm-chart.md) | its plan file | planned | `deploy/helm/`, its test leg |
| 15 | [Clean-up to zero, gates and the release round](15-cleanup-to-zero-and-gates.md) | its plan file | in progress (phase-1 audit done) | The baseline-to-zero table, suppressions, the language-gap guards, hook wiring, phase exit gates, the release round |

Measured lists that work starts from are in [`inventory/`](inventory/): the phase-0 and phase-1
audits, one file per work item, each row with a `verified` column from XL-3, and the move
ledger (`move-map*.tsv`, one file per tree).

## Four priorities

| Priority | Today | Target | Work items | Guard |
|---|---|---|---|---|
| An inviting root README | 230 lines, 24 headings; a 622-line offline README beside it | At most 80 lines: what it is, one neutral image, three strengths, a quickstart of three steps or fewer, links out | AUD-2 | `guard-readme-budget` |
| One compose file at the root | 37 | 1, in v0.7.0 | ROOT-2, UPG-2 | `guard-root-entries`, golden config test |
| A small `.env` | 523 names, 1,223 lines | At most 30 names in 80 lines; 294 names become admin settings; about 90 go to a reference page | ENV-0 to ENV-3 | env-count ratchet, coverage and default tests |
| A lean docs site | 130 pages, 279K words, 55 pages over 200 lines, 31 screen pages with no image | Nine sections plus a "Run it for a team" path; every page at most 200 lines; every screen page shows its screen | AUD-1, AUD-3 to AUD-10 | `guard-docs-pages` |

## Measured starting point (2026-12-13; re-measured 2026-12-17 at 874949b7d)

| What | Count |
|---|---|
| Tracked root entries | 82 (62 files, 37 of them `docker-compose*.yml`; 20 directories) |
| `scripts/` | 882 files; 179 loose files and 37 directories at its top level |
| Other script homes | `backend/scripts` 22, `backend/app/scripts` 72, `frontend/scripts` 20 |
| Shell | 254 files, 68.8K lines; three root CLIs total 8,835 lines |
| `.env.example` | 1,223 lines, 523 names (302 active, 221 commented) |
| Compose | 209 interpolated names, 75 of them not in `.env.example`; 415 inline defaults |
| Backend app / tests (Python) | 1,663 files, 358K lines / 3,259 files, 714K lines |
| Frontend `src/` (no tests) | 1,084 files, 237K lines; 919 test files |
| Engine (Rust) | 33 crates plus `xtask`, 1,206 files, 278K lines |
| Dockerfiles | 10, in 6 directories |
| READMEs | 52 tracked; the longest outside the root are 986, 509, 493, 423 and 421 lines |
| `CLAUDE.md` guides | 100 files, 13,534 lines; 13 files within 12 lines of the 400-line cap; none in `engine/` |
| `docs/` | 575 files, 65 MB (61 MB is one profile-data folder, `docs/diarization-vram-profile/`); 57 loose files |
| Docs site | 130 pages, 32K lines |
| Pre-commit hooks | 98 entries (70 at commit by default, 4 pinned to commit, 23 at push, 1 at `commit-msg`); 73 scan the whole tree, 25 receive staged files. No hook formats the 567 `.svelte` files |
| Ratchet baselines | 28 files, 13 empty; the other 14 debt files hold 3,010 entries (largest: docstrings 1,580, SQL layer 433, duplicates 266, markdown 242, unchecked index access 193) |
| Suppressions in source | `noqa` 158, `nosec` 122, `fmt: skip` 320, `type: ignore` 39, `shellcheck disable` 114, Rust `#[expect]` 343 (no `#[allow]`), frontend 21; conditional test skips 346; `TODO` and `FIXME` 26 |
| Layout | Flat files against the standards: backend 531, frontend 252, `backend/tests/unit` 2,290 |
| CI workflows | 14 |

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
| Advisories | `scripts/dependency-audit.py` blocks on npm (high and above), pip and cargo advisories, on every pull request, weekly and in the release `verify` stage; `engine-deny`; OSV, CodeQL, Scorecard, dependency review and secret scanning run |
| Docs paths | `guard-doc-references` |
| Settings | `guard-raw-env` (baseline empty), `test_settings_fields_documented.py` |
| Contracts | `openapi-snapshot`, `api-types-current`, `live-types-current`, `engine-proto-drift`, `buf-breaking` |
| Tests | `audit-tests` (21 detectors), frontend `test:audit`, mutation ratchet, coverage floor, `test_alembic_chain.py`, `guard-migration-safety` |
| Tool config | `test_tooling_config_paths.py`, `test_precommit_tool_pin_parity.py`, `test_precommit_mypy_env_parity.py`, `test_prettier_hook_version_parity.py`, `test_precommit_stage_ci_parity.py`; `scripts/mypy-hook-negative-control.sh` (the mypy hook must reject mistyped code) |
| Private names | `check-lan-hostnames`, `guard-process-ids`, the vendor-name scan in CI |
| Release gates | `scripts/test-matrix.sh` (stages 1 to 4), `scripts/release.sh` (12 stages), the scan stage with three outcomes |
| Shell, Docker, CI | `shellcheck`, `shfmt`, `hadolint`, `actionlint`, `zizmor` |
| Images | `test_compose_third_party_images_pinned.py`, `test_compose_image_pins_watched.py`, `test_object_store_image_pin.py`, `test_image_hygiene.py`, `test_image_security_patching.py`, `test_frontend_dev_dockerfile_non_root.py`, `test_backend_image_probes_use_no_curl.py` |

The gaps are closed by XL-G ([plan 12](12-cross-language-drift-audit.md)), the guard work items
of [plan 15](15-cleanup-to-zero-and-gates.md), TST-7 ([plan 02](02-test-suite-and-harness.md)),
MIG-1 ([plan 06](06-backend-code-structure.md)) and DEP-6
([plan 03](03-dependencies-and-supply-chain.md)).

## Order of work

| Phase | Work items | Why here | Hands on |
|---|---|---|---|
| 0 Safety net | XL-B, first and alone; then UPG-1, UPG-2; TST-1; DEP-5; RED-1; the guard authors XL-G, XL-S, XL-N, XL-H, LAY-1, TST-7, MIG-1, PY-1a; REL-1; then DOC-1a and DOC-1b (after XL-G) and TST-9 (after RED-1); then PY-1b alone; then XL-W, last and alone | Nothing moves until the upgrade path, the contracts and the guards can catch a break, and what is red today is listed | Contract snapshots, the new manager's migration, guards in every language, the known-red list, one golden-path test, a round runner |
| 1 Inventory (read-only) | ROOT-1, ENV-0, XL-1, XL-2, BE-1, JOB-1, DEP-1, RS-1, CTR-1, FE-1, AUD-1, SUP-1a, SUP-1b; XL-G5 once RS-1 has reported; then XL-3 | One measured, verified list per area before anything changes | The complete move ledger, deletion lists, the suppression verdicts, findings under `inventory/` |
| 2 Delete, then move (one change at a time) | ROOT-2, ROOT-3, DOC-2, BE-6, FE-2, TST-8, in that order. RS-2 is held until the paper benchmark has run, then runs alone | Dead files are deleted, never moved; a move rewrites references across the tree, so each runs alone | The final paths in every tree; one compose file at the root; every Svelte file formatted once (FE-2's last commit); every layout baseline empty but the root list, which keeps two reasoned entries: the offline README until phase 5 and `tools/` until RS-2 runs |
| 3a Code structure | BE-3 first and alone; then BE-7 beside JOB-2; then BE-2; then BE-4 alone; then BE-5; then JOB-3. Beside that chain: RS-3, then RS-4; SH-1, SH-2; CLI-1; CMP-1; SCR-1 and TST-3 (both merged before BE-4 starts) | Dead code goes before restructuring; each chain owns a separate tree | Clean modules, the queue map, a modular CLI, no oversize shell file |
| 3b Placement and settings | BE-9a, BE-9b, BE-9c and JOB-4 side by side; then ENV-1, ENV-2a, ENV-2b, then ENV-3 beside BE-10; XL-4; DEP-2; TST-5; RS-5; FE-6, then FE-9, then FE-7, all before ENV-2a; FE-3 to FE-5 after the UX audit | SQL placement by tree first, since the settings move touches the same files | SQL in the repository layer, tiered settings, one home per frontend helper |
| 3c Polish | BE-8a to BE-8d, JOB-5, FE-8, TST-4 | Typing, docstrings and suppressions last, on code that will not move again | Strict typing, no docstring or suppression debt, no duplicate tests |
| 4 Deployment | FP-1, FP-2, FP-4, FP-5; K8S-1 to K8S-4; CTR-3 and CTR-4, then DEP-6; DEP-3, DEP-4; OBS-1 (design note) | Needs the queue map, the compose layout and the settings tiers | Footprints, the chart, image rules, the image scan gate, acknowledgements |
| 5 Docs last | AUD-3 and AUD-2; AUD-10 (structure, alone); AUD-4 to AUD-7 (text); AUD-9; AUD-8; DOC-3a to DOC-3c | Paths, commands and settings are final only now | Audience paths, shorter `CLAUDE.md` guides |
| 6 Converge | XL-5, TST-6; then the release round | Re-audit until nothing new is found | Every baseline empty; the standards page with end values |

Screen-level frontend work (FE-3 to FE-5) waits for the owner's UX audit (#125). A baseline entry
inside one of those nine screens is the one thing that may outlast phase 3c; it goes when the
audit lands. Comment-only and test-only fixes inside the nine screens do not wait. Only if the
audit is not in before the release round do the held entries ship, as allowlist entries with
the reason "waits on #125" ([plan 08](08-frontend-structure-and-accessibility.md)).

**Every phase exit has the same two-part gate**
([plan 15](15-cleanup-to-zero-and-gates.md#phase-exit-gates-r16-r18)), run once on the phase's
integration branch: (A) both hook stages on all files and the dependency audit; (B) the app
proven end to end on a stack started from a clean checkout. A work item runs hooks on the files
it touched only.

**The work ends with one gated release round**
([plan 15](15-cleanup-to-zero-and-gates.md#the-release-round-r18)): G0 (hooks, release checks,
image build and scan, database tier), the full round (installs, upgrade from the last release,
GPU, browser), one fix round, the final build and install. Nothing is tagged until the owner has
driven the app.

Each phase lands on `release/v0.7.0` as one merge commit, phase 3 as three. The code before this
work is kept on the local branch `backup/pre-hardening` (commit b3f5f2d42), and a return-point
branch `backup/hardening-phase-<n>` is made after each green phase. Rolling back to a phase means
resetting the unpublished release branch to that return point; later phases build on earlier
moves, so a single phase is not reverted from the middle.

## How a file is never moved twice

1. **One ledger, and it is complete.** The ledger is the set of files
   `inventory/move-map*.tsv`, one per tree, each with one writer
   ([L5](00-layout-standards.md#l5-the-move-ledger-is-complete)): `old path`, `new path`,
   `keep` or `DELETE`, `work item`, `contract row`, `self-paths`, `status`. Every plan's moves
   are rows in it. A path appears once as `old`, and no `new` path is another row's `old`,
   across all the files. Every tracked path under `scripts/`, `backend/app`, `backend/tests`
   and `frontend/src` has a row.
2. **Delete before move.** Dead scripts, overlays and docs are deleted first, with evidence.
3. **Move before split.** A file is split or refactored only after its move has merged. A split
   writes its parts straight into their final package (BE-4, BE-5).
4. **Moves are pure.** A move commit holds `git mv`, reference updates, and one kind of content
   change: the lines by which a moved file finds other files from its own location
   (`Path(__file__)...parents[N]`, `"$SCRIPT_DIR/.."`), which break when the depth changes.
   Most loose scripts and 814 unit test files have such a line.
5. **One tool.** `scripts/dev/apply-move-map.py` (ROOT-2) applies ledger rows and rewrites
   references tree-wide, including the backslash paths of the Windows scripts, which get their
   own rows, and Python module paths (imports, `mock.patch` targets, contract entries). Its
   `--self-paths` mode rewrites the unambiguous Python forms of item 4 and lists the rest for
   a fix by hand in the same commit.
6. **Names that are contracts do not move with the file.** A Celery task keeps its registered
   name, a route keeps its path and position, a logger name that a dashboard reads is listed
   before the move (BE-6). The task names are explicit already; the registration list
   (`include=`) moves with the modules.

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
| C10 | Named volumes and bind paths | 11 named volumes in the base file; `./models`, `./nginx/ssl`, `./secrets`, `./backups` | (a) `nginx/` stays at the root: it holds user certificates |
| C11 | Service and container names | Used by `logs`, `restart`, dashboards | (a) Existing installs stay on the `standard` footprint. The home footprints keep the same service and container names; four services run zero replicas there |
| C12 | Image names, tags and override variables | `opentranscribe-{backend,backend-lite,frontend,docs,engine,engine-lite,engine-rtx40,engine-rtx50,engine-sm90,engine-sm75}`, `OT_IMAGE_TAG` | (a) |
| C13 | Ports and API routes | Port variables; the OpenAPI snapshot | (a) |
| C14 | Docs URLs | 130 pages; 10 URLs printed by scripts or the app | (a) No file moves; a merged or moved page gets a redirect (b). The `upgrading#common-upgrade-issues` anchor that 0.6.x prints stays and carries the recovery line |
| C15 | Backup, restore and rollback | Scenario B | (a) |
| C16 | Windows installer files | 10 files; two `.bat` files hard-code compose paths | (a) Names stay; the compose paths inside them are ledger rows |
| C17 | Minimum Docker Compose version | The installer checks only that Compose exists; the shipped base file already needs 2.24.0 (`env_file` with `required`) | (a) No new floor. The 0.7.0 manager checks for 2.24.0 before it changes anything |
| C18 | Helm chart values | New | Chart version `0.x`, marked experimental; SemVer allows changes until `1.0`, each recorded in the chart's changelog |
| C19 | Shipped scripts a user runs by path | ROOT-1 lists every `scripts/...` path a docs page or a printed message tells a user to run (model download, certificates, permissions) | (b) and (d). Where the manager has a subcommand for the job (`download-models`), the docs name the subcommand. Otherwise the file moves like any other and the release notes list the new path. The 0.7.0 manager archives the copy at the old path, so a stale script is never run |
| C20 | Frontend paths the managed-edition overlay imports | 6 paths: `$lib/edition`, `$lib/axios`, `$stores/locale`, `$stores/capabilities`, `$stores/toast`, `$stores/settingsModalStore`. The overlay build replaces `frontend/src/lib/cloud/` and imports these core modules by alias (`lib/cloud/README.md`) | (a) Never moved (each ledger row is `keep`); pinned by `seamContract.test.ts`, which also pins the seam's own surface |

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
5. Move every other file the installed manifest lists and the new manifest does not (shipped
   scripts that changed folder) into the same backup folder.
6. Create the engine secret and the live keys.
7. Check the Compose version (2.24.0) and stop before anything else changes if it is too old.
8. Continue the normal update.

A second run changes nothing. `update-full` also hands over: after the download it re-executes
the downloaded script, so later releases can change layout with no manual step.

### How the rehearsal proves it

Scenario B (`scripts/release-tests/test-upgrade.sh`) is extended, from v0.6.1 and v0.6.0, in two
variants. Both use a `curl` shim that serves the tree under test at the release URL.

- **B-doc, the documented path:** back up, stop with the old script, fetch the new manager,
  `update-full`, once with `OT_IMAGE_TAG` unset and once pinned (the user sets the new tag
  first). Assert: project and volume names unchanged; data counts unchanged; `.env`
  byte-identical apart from that one user edit; `backups/layout-*` holds the old overlays; no root compose file but the base;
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
3. Endpoints removed because nothing called them (the list is filled by BE-7 at the phase-3a
   exit).
4. Background task names removed (the list is filled by JOB-3 at the phase-3a exit). A queued
   message that names one is dropped with a logged error.
5. Integer ids replaced by public ids on the wire: `PUT` and `DELETE
   /api/custom-vocabulary/{term_id}` take the public id, and five response fields change type
   or go (BE-10).

## Rules for every work item

- **Owned files.** A work item writes only the paths it lists. Two items never write one file at
  the same time; the [owned-files table](15-cleanup-to-zero-and-gates.md#owned-files-per-phase)
  gives the one owner of each shared file per phase, and the coordinator checks for overlap
  before a phase starts.
- **One worktree per work item**, inside the repo, sharing the main checkout's Python and Node
  environments. A work item never installs dependencies, never pushes, never merges.
- **Checks before hand-in:** `scripts/lane-check.sh`; `scripts/safe-precommit.sh run --files`;
  unit tests for the code touched. Tests that need a database, the stack or a GPU are listed as
  pending the full test run. A read-only item states "n/a, read-only" and is verified by XL-3.
  If pytest stops with exit 3 and names the schema head, the running stack is on another
  schema: rerun a test that needs no database with `ST_ALLOW='schema-head=<reason>'`, and list
  one that needs a database as pending.
- **Every card names its red-then-green proof.** The new test or the guard is seen failing
  first, and the failing output goes into the commit message.
- **A work item installs nothing.** A tool a card needs is installed by the coordinator before
  the item starts, and the card pins its version.
- **A formatter is not a ratchet.** The commit that widens a formatter's scope also formats
  the files it now covers, as a format-only commit.
- **The whole-repo gate belongs to the phase exit.** Both hook stages on all files, the
  dependency audit and the functional proof run once, on the integration branch (R16, R18). A
  hook is never bypassed.
- **Every guard is proven and wired:** plant a violation and watch it fail; run it in
  pre-commit, in CI and in `lane-check.sh` alike.
- **Findings are fixed, not silenced.** No `_unused` renames, no blanket ignores. Code is deleted,
  or kept with a written reason. A baseline only shrinks, ends empty, and then joins the `ZERO`
  list (R15). A baseline is never emptied by adding a suppression. A bug found while cleaning
  gets a test that fails first, in its own commit.
- **Baselines can hide hits.** "Clean" is checked by running the guard with an empty baseline,
  not the committed one. A report from a work item is a claim until the coordinator re-runs the
  check.
- **A test is never deleted or renamed without a parity-ledger row** (TST-7). Skip counts only
  fall.
- **Anything an install runs ships:** in `release-manifest.txt` if the installed manager runs
  it, in the image if a container runs it. Two tests check it (UPG-1, CTR-3).
- **Splits:** characterisation tests first, then the code moved verbatim, then callers and
  `mock.patch` targets re-pointed in the same commit, then any decomposition. Two helpers are
  not merged because they look alike: compare behaviour first. A split of a module imported
  across the tree (over about 50 files) runs alone, like a move.
- **Paths in a card are those of 874949b7d.** A work item in phase 3 or later resolves each
  through the move ledger before it starts.
- **Where a new test goes.** A new test of repo tooling goes in `backend/tests/unit/tooling/`;
  any other new unit test goes in its domain package under `backend/tests/unit/`, never at the
  top of `unit/` (`guard-tests-layout` fails on it).
- **A test that cannot run in the gate container** is marked `host_venv_only` with its reason;
  it is never left to skip.
- **Generated contracts.** A work item that changes an API regenerates `backend/openapi.json`
  and the frontend types in the same commit. After merging several such work items the
  coordinator regenerates both once on the merged tree.
- **Worktree dependencies.** A work item's worktree gets `frontend/node_modules` as a hardlink
  copy of the main checkout's (`cp -al`), never a symlink: through a symlink knip reports
  about 350 false findings and `svelte-check` fails on `$types`. The lane-creation step does
  it.
- **A work item starts no stack.** Where a screen must be looked at, the work item lists it
  (path, theme, direction) and the coordinator opens it once at the phase exit.
- **Plans name symbols, not line numbers.** A work item re-finds its target by name.
- **Replace means delete:** the old internal path goes in the same change. User-facing contracts
  follow the table above.
- **Published guidelines first (R14):** each design choice cites the official doc or guide it
  follows; a departure is stated with its reason.
- **Stack** only through `./opentr.sh`; no process is killed; `.env` is never read.
- **Commits:** one concern each, conventional message with one scope, hooks on. The
  commit-msg hook accepts the types `feat`, `fix`, `docs`, `style`, `refactor`, `test`,
  `build`, `chore`, `perf`, `ci` and `revert` (not `security`). `git commit` and `git merge`
  are never wrapped in `timeout`: a killed merge leaves a half-merged tree.
- **UI copy** lands in all 12 locales.
- **Lessons go back.** At each phase exit the coordinator writes what the phase taught into the
  shared standards kit, as a rule, a guard or a skill.
- **Status:** the last commit of a work item updates its plan's `Status` line and the table above.

## Traceability

| Requirement | Phases | Work items | Guard or test that proves it |
|---|---|---|---|
| R1 Whole-repo review and organisation | 1-5 | Every inventory (ROOT-1, BE-1, JOB-1, FE-1, RS-1, CTR-1, XL-1, XL-2, DEP-1, AUD-1, SUP-1a, SUP-1b); ROOT-3, DOC-2, DOC-3a..c, RS-2, RS-3, RS-5, CTR-3, CTR-4, BE-6, FE-2, FE-7, DEP-2, CLI-1 | `guard-root-entries`, `guard-scripts-layout`, the `docs/` layout test, the layering test with the crate map, `test_dockerfile_rules.py`; XL-5's end value for every starting metric |
| R2 Drift fixed in every language | 0, 1, 3, 6 | XL-G, XL-1..5, SH-1, SH-2, SCR-1, CMP-1; BE-1..7, BE-9a..c; JOB-1..4; FE-1, FE-3..6, FE-8, FE-9; RS-1, RS-4, RS-5; TST-3, TST-4; CLI-1; DEP-2 | `guard-duplicates` over Python, TypeScript, Svelte, Rust, shell, YAML, SQL, Dockerfiles and Markdown; `guard-vulture`, `guard-knip` in both modes, `engine-shear`, the unused-`pub` ratchet, the shell-helper guard, `import-linter`; every baseline ends empty (R15) |
| R3 READMEs | 5 | AUD-2 | `guard-readme-budget`: root at most 80 lines, every other README at most 60, baseline empty; no offline or telemetry file at the root |
| R4 Compose files and root | 0-2 | XL-G, ROOT-1, ROOT-2, ROOT-3, RS-2, UPG-2 | `guard-root-entries` (82 to 33, one compose file); `test_overlay_table.py`; `test_compose_config_golden.py` |
| R5 A small `.env` | 1, 3b | ENV-0, ENV-1, ENV-2a, ENV-2b, ENV-3 | Env-count ratchet (30 names, 80 lines); reference-coverage and default-equality tests; resolver precedence tests, including a seeded row; form-field test; `i18n-parity`; `guard-raw-env` |
| R6 Docs site | 0, 1, 5 | DOC-1a, DOC-1b, DOC-2, AUD-1, AUD-3..10; pages from FP-5, K8S-4, DEP-4 | `guard-docs-pages` (routes, 200-line budget, image on screen pages); `guard-doc-references` with commands; the docs build |
| R7 Acknowledgements | 4, 5 | DEP-3, DEP-4, AUD-2 | Hook `acknowledgements-current` |
| R8 Kubernetes and Helm | 4, 6 | K8S-1..4 | Hook `helm-static`; the static step as test-matrix leg 1.11; the CPU and GPU installs as one rehearsal scenario; the GPU UUID assertion; `test_helm_compose_parity.py` |
| R9 Deployment footprints | 3a, 4, 6 | JOB-3, FP-1, FP-2, FP-4, FP-5 | Queue-coverage test; the union test of the home overlay; the footprint data file test; the fresh-install scenario per footprint with a measured row |
| R10 Existing users keep working | 0, 2, 3b, 6 | UPG-1, UPG-2, ROOT-1, ROOT-2, ENV-1, ENV-3, FP-2, FP-4, JOB-3, AUD-3 | `test_user_contracts.py`; the handover and migration tests; Scenario B-doc and B-legacy from v0.6.1 and v0.6.0; the route snapshot |
| R11 Execution-ready plans | all | Each work item states owned files, steps, checks, guard and done; bounded deep-dives are the tables in D2 and plans 05, 11, 14 | XL-3's adversarial pass; TST-1 and TST-5 keep tests falsifiable and the harness honest; an independent review per phase |
| R12 Process and standards | all | The phase order, the move ledger, one change at a time in phase 2; TST-6; BE-2, BE-8a..d, BE-9a..c, BE-10 (public ids on the wire), CTR-3; FE-3..5 after the UX audit; the owned-files table | The ledger check at each merge; the "How each standard is checked" tables in plans 06, 08, 10, 11; both pre-commit stages on all files at every phase exit |
| R13 Quality and security gates | 0, 1, 3, 4, 6 | XL-G (duplicates in more languages, knip production mode, endpoint and task usage); XL-G5 (unused Rust `pub`); XL-N (naming leaks); TST-7 (test integrity); MIG-1 (migrations); XL-W (wiring, planted proofs); DEP-5 (the merged advisory gate, verified); DEP-6 (image scan gate at high and critical); RS-1, RS-4; FE-8; CTR-3; XL-5 | Each gate fails on a planted defect and runs in pre-commit, CI and `lane-check.sh`; `test_precommit_stage_ci_parity.py`; the release `verify` stage refuses a known advisory (criterion `dependency-audit-clean`); Scorecard before and after. Stated departure: the dependency audit needs the network, so it runs in CI, the release and every phase exit, not as a hook |
| R14 Cited guidelines | all | "Guidelines followed" in the structural decisions; a "Sources" line in each plan; the tool page beside every pick in plan 15 and the layout standards | The phase review asks: does every new convention cite a published guideline, and is every departure stated? |
| R15 Full clean-up, baselines to zero | 0-6 | The baseline table of plan 15 names the owner of each file: BE-7, BE-8a..d, BE-9a..c, ENV-1, JOB-3..5, SCR-1, SH-1, SH-2, CLI-1, CTR-3, CTR-4, CMP-1, FE-6, FE-8, FE-9, RS-4, TST-3..5, DOC-1a, DOC-1b, DOC-2, DOC-3a..c, AUD-2, AUD-4..8. SUP-1a, SUP-1b (audit of every suppression and allowlist entry); XL-S (the guard); XL-5 (the final check) | `guard-baseline-zero` and the `ZERO` list; `guard-suppressions` with a count per kind; each guard run with an empty baseline at the phase exit; a phase review accepts each surviving allowlist entry |
| R16 Hooks pass on all the code | every exit | XL-B (hook pins, stock hooks, the `--empty` run), XL-W (wiring), XL-H (YAML, SQL, shell dead code, docs-site scripts), PY-1a (one Python lint base; every file in a tool's scope), PY-1b (rule families), REL-1 (the push stage in the gate script), CMP-1 (YAML formatted), FE-2 (Svelte formatted) | `scripts/safe-precommit.sh run --all-files` and `--all-files --hook-stage pre-push`, green at every phase exit; `test_tool_scope_complete.py`; the coverage table of plan 15 with no gap but the stated exemptions |
| R17 Organisation | 0-2 | The layout standards (L1-L6); LAY-1 (the guard); ROOT-1, BE-1, JOB-1, FE-1 (complete ledger rows); ROOT-3, BE-6, FE-2, TST-8 (the moves) | `guard-root-entries`, `guard-scripts-layout`, `guard-backend-layout`, `guard-frontend-layout`, `guard-tests-layout`, each with an empty baseline after phase 2 (the root list when its two reasoned entries go: the offline README in phase 5, `tools/` with RS-2); the ledger coverage check |
| R18 Fix what is broken; prove the app works | 0, every exit, the end | RED-1 (the known-red list and the functional-proof map); TST-9 (the golden-path test); UPG-1, UPG-2 (the upgrade path, readiness, verification that fails closed); TST-5 (the harness defect); MIG-1; REL-1 (the round runner); the release round | Every row of `inventory/known-red.tsv` closed by a fix; part B of each phase exit (`run-dev-tests.sh --full` on a fresh stack, `scripts/e2e/run-e2e.sh --fresh <name> -m golden_path`, the identity-provider leg, the smoke); the verdict file of the release round; the owner's own run before any tag |

## Lessons adopted

A sister project finished the same kind of clean-up and a gated release round, and wrote down
what caught real bugs. Each lesson is mapped below: what this repo already has, and the work
item that adds the rest, or why it is not copied. Where its settings differ from ours, the
choice is made from the tool's own docs
([plan 15, configuration decisions](15-cleanup-to-zero-and-gates.md#configuration-decisions)).

**From its release round.**

| Lesson | Have today | Added by, or skipped because |
|---|---|---|
| Strict hooks on the whole repo at the integration branch; work items run touched files only; never bypassed | CI runs both stages (`.github/workflows/pre-commit.yml`); `test_precommit_stage_ci_parity.py`. No gate script runs the push stage on all files | REL-1 (leg 1.1b); part A of every phase exit; TST-6 times each hook and moves a slow one to the push stage |
| Ratchets whose baselines only shrink: file size, complexity, broad except, suppressions, unused code, duplicates, a naming-leak scan | `guard-file-size`, `guard-ruff-ratchet`, `guard-suppressions`, `guard-vulture`, `guard-knip`, `engine-shear`, `guard-duplicates`, `check-lan-hostnames` | XL-G (knip production mode, duplicates in six more formats); XL-G5 (unused Rust `pub`); XL-S (every suppression kind); XL-N (one naming-leak scan); R15 takes each baseline to zero |
| Test integrity: a deleted or renamed test needs a ledger row; every test asserts; skips only fall; every test has a tier | `audit-tests` (`no-assertion`, `bare-return`, `conditional-skip`, `skipped-test`); `--strict-markers`; `check_shard_coverage.py` | TST-7 (parity ledger, skip counts, tier map) |
| Generated artifacts carry sync checks | `openapi-snapshot`, `api-types-current`, `live-types-current`, `engine-proto-drift`, `engine-model-catalog-drift`, `architecture-diagram-drift`, `version-consistency` | ENV-3 (`env-reference-current`: the reference page and the manager's list from one source); JOB-3 (`queue-map-current`); DEP-4 (`acknowledgements-current`); AUD-9 (the CLI reference); ROOT-2 (the overlay table) |
| Docs name only routes, settings and links that exist; a URL with a placeholder goes in a code span | `guard-doc-references` (paths); `docs-build` at the push stage; `test_settings_fields_documented.py` | XL-G part 3 (commands, routes, setting names); DOC-1a and DOC-1b (the placeholder rule; the docs build is its check); ENV-3 (every name a compose file reads is documented and read) |
| One worktree per work item, shared environments, merge with `--no-ff`, one test run per merged batch; never `timeout` around a commit or merge; an independent review of each plan before coding | The work order in the root guide; `docs/agent-workflow/` | The rules above; the owned-files table (plan 15); the independent review after each phase |
| A gated round on a pinned commit, in order, with one fix round; nothing tagged until the owner has driven the app | `scripts/test-matrix.sh` (stages, `--only`); `scripts/release.sh` (12 stages, a ledger) | REL-1 (`--expect-head`, one verdict file); the release round (plan 15) |
| A scan gate at high and critical with a reasoned allowlist; bases pinned by digest; prebuilt Go tools rebuilt from checksummed source | The scan stage with three outcomes, `scan-not-a-pass`, OpenVEX exceptions; 5 of 11 bases pinned. No Go binary is copied into a shipped image today (the test image copies the Docker CLI) | DEP-6 (the gate level); CTR-3 (digests: Dockerfiles, compose images, images that scripts and the lint hook run); CTR-1 lists prebuilt binaries, so the rebuild rule applies the day one is found. Image size budgets stay a report (DEP-2, CTR-3), as the lesson says |
| Migrations: a fresh-database upgrade and a round trip in the gate; one head; released revisions frozen; `op.f()` under a naming convention | `guard-migration-safety`; `test_alembic_chain.py` (one head, one base); every throwaway-database run upgrades an empty database | MIG-1 (round trip, upgrade from released schema dumps, no application import in a revision, explicit names). **`op.f()` is not copied:** the models use no naming convention, by design |
| Build notes: tests pick a Dockerfile stage by name; a crate with vendored C++ needs a C++ compiler in the build image | | CTR-3 step 1. The compiler note is not copied: it is specific to one crate, and the engine image builds |
| Installer: measure and pin the process count; refuse a checksum list that did not load; record installer-owned values; prove the upgrade in the round; wait on readiness | Scenario B upgrades from the last release; `/health/ready` exists, but the manager waits on `/health` | UPG-2 (readiness); UPG-1 (checksums fail closed); FP-4 (the count is measured; a ceiling only if it shows waste); ENV-3 (the record only if a default changed between releases) |
| Check the active account, not any stored one, before a release | | REL-1 step 5 |

**From its port checklist.**

| Step | Have today | Added by, or skipped because |
|---|---|---|
| Measure first | | Done on 2026-12-17 (plan 15); RED-1 measures what needs a run |
| Guards and config in one first step, each proven on a planted violation; hook pins bumped first | 98 hooks; `test_tooling_config_paths.py`; `test_precommit_tool_pin_parity.py`. Six hook pins are behind | XL-B (pins, first and alone), then PY-1a, XL-G, XL-S, XL-N, XL-H, LAY-1, TST-7, MIG-1, then PY-1b, then XL-W |
| Dead code and stale comments | `guard-vulture` and `guard-process-ids`, both empty | BE-7 (the whitelist audit, to a fixed point) |
| Fail-open handlers | `broad_except.txt` holds 2; `audit-error-disclosure` | BE-1 (the audit), BE-7 (a failing test first per site) |
| Layering | `import-linter` (6 contracts), `guard-api-boundary`, `guard-sql-layer` | BE-2; BE-9a to BE-9c; JOB-4. Its layer names are not copied: ours are in the layout standards |
| Duplicates and hygiene | `guard-duplicates`; `guard-raw-env`, empty | BE-7, FE-9, TST-4, CMP-1, CTR-3 |
| Splits: backend, then tooling and shell, then frontend | `guard-file-size` | BE-4, BE-5; SH-2, CLI-1, CTR-4; FE-3 to FE-5 after the UX audit |
| A standards page | | XL-5 |
| Typing strictness, last | `check_untyped_defs`, `warn_return_any` | BE-8a to BE-8d, JOB-5, in phase 3c |

**From the shared standards kit.** The maintainers' shared kit has a drift report. Its 29
findings on this tree, and the decision for each (port the kit's guard, or keep ours and why),
are in [plan 15](15-cleanup-to-zero-and-gates.md#drift-against-the-shared-standards-kit). The
report runs at every phase exit, and what this work teaches goes back to the kit as a rule, a
guard or a skill.

**Not copied, and why.**

| Item | Reason |
|---|---|
| A typed environment module and the ruff `TID251` ban | `guard-raw-env` already holds raw reads at zero |
| mypy as a `language: system` hook | The pinned hook environment with a parity test closes the same risk (plan 15) |
| The coverage floor of 80, the 700-line cap | Ours are stricter or already agreed: 86 enforced; the caps of `guard-file-size` |
| A CI step that requires a changelog entry per change | Each phase is one merge and DOC-1a owns the v0.7.0 section. To be looked at again after the release |
| A merge-when-green helper | Nothing is pushed during this work; phases merge locally |
| A test that docs name only the current release | The upgrade pages name earlier releases by design |
| A phone test tier; inference-server and benchmark-data lessons | No such component here; the benchmark rules belong to the whitepaper work |
