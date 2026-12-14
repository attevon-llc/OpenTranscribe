# Repo hardening program

The backend and frontend were made modular, the media pipeline was rewritten in Rust, and the
database layer was redone. This program gives everything around that work the same pass, so the
repo serves three audiences: people who install and use it, people who deploy it for others, and
people who change it.

**Start with the [requirements](00-requirements.md) (R1-R12).** They are the owner's list. Every
plan and lane names the requirement ids it serves, and the
[traceability table](#traceability) at the end maps each requirement to its lanes and its proof.

This file is the index and the program plan. A lane agent needs four things: the requirements,
this file, the [structural decisions](00-structural-decisions.md), and its own topic plan.

## Plans

| # | Plan | Tracked in | Status | Owns |
|---|---|---|---|---|
| 00 | [Requirements](00-requirements.md) | not tracked | reference | The owner's list, R1-R12. Changes only when the owner changes it |
| 00 | [Structural decisions](00-structural-decisions.md) | not tracked | reference | The cross-cutting choices every plan cites (D1-D10) |
| 01 | [Documentation truth](01-documentation-truth.md) | #1397 | planned | Claims in docs, the `docs/` folder, the `CLAUDE.md` tree |
| 02 | [Test suite and harness](02-test-suite-and-harness.md) | #1398 | planned | Tests, gate scripts, CI pipeline shape |
| 03 | [Dependencies and supply chain](03-dependencies-and-supply-chain.md) | #1399 | planned | Package manifests, licence and SBOM gates |
| 04 | [Repo root, scripts and configuration](04-repo-root-scripts-and-config.md) | #1400 | planned | Root entries, compose paths, the CLIs, `scripts/`, `.env` |
| 05 | [Deployment footprints](05-deployment-footprints.md) | #1403 | planned | Home and scale-out layouts |
| 06 | [Backend code structure](06-backend-code-structure.md) | #1401 | planned | `backend/app` except tasks |
| 07 | [Background jobs](07-background-jobs.md) | #1402 | planned | `backend/app/tasks`, Celery wiring |
| 08 | [Frontend structure and accessibility](08-frontend-structure-and-accessibility.md) | #1404 | planned | `frontend/` |
| 09 | [Observability](09-observability.md) | #1405 | planned | Tracing across API, jobs and engine |
| 10 | [Rust workspace](10-rust-workspace.md) | its plan file | planned | `engine/`, `tools/engine-spikes/` |
| 11 | [Containers](11-containers.md) | its plan file | planned | Dockerfiles, build contexts, image hygiene |
| 12 | [Cross-language drift audit](12-cross-language-drift-audit.md) | its plan file | planned | The audit and the all-language guards |
| 13 | [Audience paths](13-audience-paths.md) | its plan file | planned | READMEs, docs-site structure, density and screenshots |
| 14 | [Kubernetes Helm chart](14-kubernetes-helm-chart.md) | its plan file | planned | `deploy/helm/`, its test leg |

**The plan files are the tracker for this program.** Each plan opens with a status header
(`Status: planned | in progress | in review | done`, requirements, dependencies, lanes). Lanes
and the coordinator update that line and the table above as work moves. Issues #1397-#1405
already exist and are closed when their plan is merged and complete. Plans 10-14 are tracked
here only: nothing new goes on GitHub until the release.

Plans 10-14 are new. The first drafts covered the backend and frontend in depth, but had no plan
for the Rust engine (278K lines, no agent docs), the Dockerfiles (10 files in 6 places), drift
outside the Python backend, the readers of the docs, or Kubernetes.

Measured lists that lanes start from are in [`inventory/`](inventory/): every `.env.example` name
with a first-pass class, and every docs-site page with its size, flags and target section.

## The owner's four priorities

| Priority | Today | Target | Lanes | Guard |
|---|---|---|---|---|
| An inviting root README | 230 lines, 24 headings; a 622-line offline README beside it | At most 80 lines: what it is, one neutral image, three strengths, a quickstart of three steps or fewer, links out. Offline content on the docs site | [13](13-audience-paths.md) AUD-2 | `guard-readme-budget` |
| Few compose files at the root | 37 | 13 after phase 2; 1 after the gated move (C5) | [04](04-repo-root-scripts-and-config.md) ROOT-2, ROOT-5 | `guard-root-entries`, golden config test |
| A small `.env` | 523 names, 1,223 lines | At most 30 names in 80 lines; 293 names become admin settings; 100 go to a reference page | [04](04-repo-root-scripts-and-config.md) ENV-0 to ENV-3 | env-count ratchet, coverage and default tests |
| A lean docs site | 130 pages, 279K words, 55 pages over 200 lines, 31 screen pages with no image | Nine sections from the page inventory; every page at most 200 lines; every screen page shows its screen | [13](13-audience-paths.md) AUD-1, AUD-3 to AUD-9 | `guard-docs-pages` |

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
| `CLAUDE.md` | 100 files, 13,534 lines; 13 files within 12 lines of the 400-line cap; none in `engine/` |
| `docs/` | 566 files, 65 MB (60 MB is one profile-data folder); 57 loose files |
| Docs site | 130 pages, 32K lines |
| Pre-commit hooks | 98 ids; 28 ratchet baselines, 13 of them empty |

## What already guards the repo

Do not add a guard that exists. `scripts/lane-check.sh --list` prints the fast ones.

| Concern | Existing guard |
|---|---|
| Python layering | `import-linter` contracts in `backend/pyproject.toml` (145 recorded edges, 105 marked for removal); `guard-api-boundary`; `guard-sql-layer` |
| Dead code | `guard-vulture` (Python), `guard-knip` plus madge cycles (frontend), `engine-shear` and rustc lints (Rust) |
| Duplicates | `guard-duplicates` (jscpd; Python, TypeScript, Svelte only) |
| Size | `guard-file-size` (1,000 lines; Svelte script 600; `CLAUDE.md` 400) |
| Suppressions | `guard-suppressions`, `guard-hidden-mypy`, Rust `allow_attributes = "deny"` |
| Unused packages | `guard-deptry`, `guard-knip`, `engine-shear` |
| Docs paths | `guard-doc-references` (paths under `backend/`, `frontend/src/`, `scripts/`, `docs/`, `docs-site/`) |
| Settings | `guard-raw-env` (baseline empty), `test_settings_fields_documented.py` |
| Contracts | `openapi-snapshot`, `api-types-current`, `live-types-current`, `engine-proto-drift`, `buf-breaking` |
| Tests | `audit-tests` (21 detectors), frontend `test:audit`, mutation ratchet, coverage floor |
| Shell, Docker, CI | `shellcheck`, `shfmt`, `hadolint`, `actionlint`, `zizmor` |
| Rust | fmt, clippy with `unwrap_used`, `expect_used` and `panic` denied, doc, deny, layering test |

Gaps this program closes are listed in [plan 12](12-cross-language-drift-audit.md).

## Phase order

| Phase | Work | Why here | Hands to the next phase |
|---|---|---|---|
| 0 Safety net | 04 UPG-1, UPG-2, UPG-3; 12 XL-G1..G3; 01 DOC-1, DOC-4; 02 TST-1, TST-2 | No file moves until the upgrade path and the guards can catch a break. False statements in user docs are fixed in place now | Contract snapshots, the updater handover, all-language ratchets, true user docs, a harness that separates product reds from harness reds |
| 1 Inventory (read-only) | 04 ROOT-1, ENV-0; 12 XL-1..XL-3; 06 BE-1; 07 JOB-1; 03 DEP-1; 10 RS-1; 11 CTR-1; 08 FE-1; 13 AUD-1 | One measured list per area, written before anything changes | `move-map.tsv`, deletion lists, findings files under `inventory/` |
| 2 Delete, then move (serial) | 04 ROOT-2..ROOT-4; 11 CTR-2; 01 DOC-2; 10 RS-2 | Deleting first means dead files are never moved; one writer rewrites shared references | The final paths every later lane uses |
| 3 Code structure (parallel) | 06 BE-2..; 07 JOB-2..; 10 RS-3..; 12 SH-1, XL-4; 03 DEP-2; 02 TST-3..5; 04 CLI-1, ENV-1..3; 08 FE-2.. | Lanes own separate directories | Clean modules, the queue map, tiered settings, a modular CLI |
| 4 Deployment | 05 FP-1..; 14 K8S-1..; 11 CTR-3; 03 DEP-3, DEP-4; 09 OBS-1..; 04 CLI-2 | Needs the queue map (07), compose layout and tiers (04) | Footprints, the chart, image rules, tracing |
| 5 Docs last | 13 AUD-2..; 01 DOC-3a..c | Paths and commands are final only now | Audience paths, a smaller `CLAUDE.md` tree |
| 6 Converge | 12 XL-5; then the one release rehearsal | Re-audit until nothing new is found | The standards page with real numbers; a release candidate |
| Later release | 04 ROOT-5 (shipped compose paths) | Only when the C5 gate passes | One compose file at the root |

Everything lands on `release/v0.7.0`. Phases 0 and 1 may overlap: phase 1 is read-only. Work
starts only on the owner's go (S0).

**Rollback.** Before hardening starts, the code is preserved on the local branch
`backup/pre-hardening` (commit b3f5f2d42). Every phase can be reverted on its own: lanes merge
into a phase branch (`hardening/phase-<n>`), and that branch lands on `release/v0.7.0` as **one**
merge commit once its wave is green. `git revert -m 1 <phase merge>` undoes exactly one phase.

## Parallel lanes and file ownership

A lane owns a set of paths. No other lane writes them while it runs.

| Phase | Parallel groups (each line is disjoint from the others) |
|---|---|
| 0 | `scripts/release-tests/**` and `opentranscribe.sh` (UPG) / `scripts/guards/**` and `.pre-commit-config.yaml` (XL-G1, XL-G2, XL-G3, DOC-4: one lane at a time) / `docs-site/docs/**` content (DOC-1) / `backend/tests/**` harness files (TST-2) |
| 1 | All read-only. Each lane writes one file under `docs/design/repo-hardening/inventory/` |
| 2 | **Serial.** One worktree, one lane at a time, in the order ROOT-2, ROOT-3, CTR-2, ROOT-4, DOC-2, RS-2 |
| 3 | `backend/app/**` except tasks (BE) / `backend/app/tasks/**`, `backend/app/core/celery*.py` (JOB) / `engine/**` (RS) / `frontend/**` (FE; ENV-2 adds settings fields before FE-3) / `scripts/**/*.sh` helpers (SH-1) / manifests (DEP-2) / `backend/tests/**` (TST) / `opentr.sh`, `scripts/cli/**` (CLI-1) / settings modules after BE-3 (ENV-1) / `.env.example`, compose defaults (ENV-3) |
| 4 | compose files and `scripts/lib/footprint.sh` (FP) / `deploy/helm/**` (K8S, after FP-2) / Dockerfiles (CTR-3) / instrumentation files named in plan 09 (OBS) / credits data and the About view (DEP-4) |
| 5 | `docs-site/**`, root and directory READMEs (AUD) / `**/CLAUDE.md` (DOC-3), in that order |

Phase 2 is serial on purpose. Every move rewrites references in the same shared files
(`.pre-commit-config.yaml`, `CLAUDE.md` files, tests, the CLIs), so parallel move lanes would only
produce merge conflicts.

## How a file is never moved twice

1. **One ledger.** ROOT-1 writes `inventory/move-map.tsv`: `old path`, `new path` or `DELETE`,
   `owning lane`, `contract row`, `status`. Every plan's moves are rows in it. A path appears once
   as `old`, and no `new` path is another row's `old`. The coordinator checks this at each merge.
2. **Delete before move.** Dead scripts, overlays and docs are deleted first, with evidence.
   Survivors move once.
3. **Move before split.** Phase 3 lanes split or refactor a file only after its move merged.
   A file marked for a split in plan 06, 08 or 10 keeps its path through phase 2.
4. **Moves are pure.** A move commit holds `git mv` and reference updates only. Content changes
   are a different commit, so `git log --follow` works and review is mechanical.
5. **One tool.** ROOT-2 adds `scripts/dev/apply-move-map.py`: it applies rows of the ledger with
   `git mv` and rewrites references tree-wide. No lane hand-edits references.

## Upgrade and compatibility

Installed users run `opentranscribe.sh`, installed by `setup-opentranscribe.sh`, with their own
`.env`. **Compatibility outranks tidiness for every row below.** The repo rule "no
backwards-compatibility shims" is about internal code paths; these rows are a public contract.

Approaches: **(a)** keep stable; **(b)** migrate automatically, once, idempotently, with a backup
first; **(c)** deprecate with a warning and a dated removal; **(d)** breaking change with manual
steps in the release notes.

| # | Contract | Measured | Approach |
|---|---|---|---|
| C1 | Script names and root paths: `opentranscribe.sh`, `setup-opentranscribe.sh`, `release-manifest.txt`, `.env.example` | Fetched by path by every published updater and by the documented install command | (a) Never move or rename |
| C2 | `opentranscribe.sh` subcommands and flags | 18 subcommands, 22 flags | (a) Snapshot test; a removal fails |
| C3 | Installer inputs | 19 flags, 10 `OPENTRANSCRIBE_*` variables | (a) Snapshot test |
| C4 | Base compose file `docker-compose.yml` at the install root | First `-f` of every chain; its directory sets the project name, and so every volume name | (a) Never move. Moving it would start an install on new, empty volumes |
| C5 | Shipped overlays at root paths | 11 in `release-manifest.txt`, plus `docker-compose.offline.yml` in the offline package | (a) now; (b) in a later release, gated (see below) |
| C6 | Overlays a docs page tells users to pass with `-f` | Not measured yet: ROOT-1 lists them | Same as C5 for each hit |
| C7 | Dev, test and bench overlays | 23 files, selected only by `opentr.sh` and test scripts | Not a user contract. Move in phase 2; `opentr.sh` flags stay |
| C8 | `.env` variable names | 523 names | (a) A value a user has set is honoured after upgrade. A setting that moves to the admin UI resolves database, then `.env`, then coded default (D5), so no import is needed; the name then leaves the shipped `.env.example`. A rename is avoided; if forced, (c) with the old name read for two minor releases |
| C9 | The `.env` file itself | User-owned | (a) Never rewritten without a backup and a prompt |
| C10 | Named volumes and bind paths | 13 named volumes; `./models`, `./nginx/ssl`, `./secrets`, `./backups` | (a) `nginx/` stays at the root because it holds user certificates |
| C11 | Service and container names | Used by `logs`, `restart`, dashboards | (a) for existing installs: they stay on the `standard` footprint. Merged workers apply to new installs or by choice |
| C12 | Image names, tags and the override variables | `opentranscribe-{backend,backend-lite,frontend,docs,engine}`, `OT_IMAGE_TAG`, `BACKEND_IMAGE`, `OT_ENGINE_IMAGE` | (a) Dockerfile renames do not change them |
| C13 | Ports and API routes | Port variables in `.env`; routes in the OpenAPI snapshot | (a) |
| C14 | Docs URLs | 130 pages; 10 URLs are printed by scripts or the app | (a) Regroup with sidebars, no file moves. A page that must move gets a redirect (b) through the installed redirects plugin |
| C15 | Backup, restore and rollback | Scenario B phases 06b and 13-17 | (a) |
| C16 | Windows installer file names | 10 files | (a) Names stay; the folder may move with its build script |
| C17 | Minimum Docker Compose version | The installer checks only that Compose exists | (a) unless `include:` needs a newer one; then a preflight stops before anything changes and prints the fix (D2) |
| C18 | Helm chart values | New in this program | Versioned `0.x` and marked experimental; value names may change until `1.0`, each change in the chart's changelog |

### Why shipped overlays cannot move yet (C5)

Read from the last published release (v0.6.1): its `update-full` downloads every path in the new
manifest and then restarts the stack **in the same process**, with its own in-memory list of root
overlay paths. It never runs the script it just downloaded, and its download URL is fixed. If the
shipped overlays moved, that restart would merge the new base file with stale root overlays.

So the move is gated:

1. **UPG-2** adds a handover: after the download, `update-full` re-executes the downloaded script
   for the rest of the update. From then on, the *target* release's code selects overlays and runs
   migrations.
2. **UPG-2** also adds `migrate_install_layout`: idempotent, backs up what it touches to
   `backups/layout-<timestamp>/`, removes stale root overlays by a fixed name list, and updates
   overlay paths named in `.env` only after a prompt (C9).
3. **ROOT-5** moves the shipped overlays only in a release where every upgrade source the
   rehearsal derives (the last two minor series) contains the handover, and UPG-1's old-script
   hop is green for each. Until then they stay at the root (13 compose files instead of 1).

### Where each migration runs

| Migration | Runs in | Backup |
|---|---|---|
| Install layout (C5, C6) | `opentranscribe.sh update-full`, after the handover | `backups/layout-<timestamp>/` |
| Setting moved to the admin UI (C8) | Nowhere: the resolver reads the `.env` value until an admin saves one. `update-full` prints which lines are now editable in the UI | None needed; `.env` is not edited |
| Database schema | The `migrate` one-shot (unchanged) | As today |

### How the rehearsal proves it

Scenario B (`scripts/release-tests/test-upgrade.sh`) already installs each derived source release,
loads data, upgrades, and compares state. This program extends it and adds no second path.

- **UPG-1:** run the *source* release's own `update-full`. Today this is a recorded SKIP, because
  the old script downloads from a fixed URL. A `curl` shim on `PATH` (the harness already uses a
  `docker` shim) serves the tree under test instead. The old-script hop becomes a measured row.
- **UPG-3:** after each upgrade, assert the contract snapshots: C2 and C3 surfaces; C4 and C10
  (project name and volume names equal before and after); C9 (`.env` unchanged, or changed with a
  backup present); C5 (the chain the selector chose, which `cc_assert_chain` already checks).
- v0.6.1 stays a pinned source (`FROM_VERSIONS`) for as long as it is the last published release.
- A phase that touches a contract names its row and reruns Scenario B in that phase's wave.

### Draft "Breaking changes" for the release notes

None. Every row above is (a) or (b). This list gains an entry only if an owner decision below
goes against the recommendation.

## Waves, reviews and stop points

Lanes run light checks only. The coordinator merges finished lanes into the phase branch with
`--no-ff`, runs **one** test wave per batch there, and merges the green phase branch into
`release/v0.7.0` with one `--no-ff` commit. The release pipeline and the full release
rehearsal run **once**, after all hardening and UX changes are in (W6). Before that, a wave runs
a single scenario script only where this table says so.

| Wave | After | Runs |
|---|---|---|
| W0 | Phase 0 | Both pre-commit tiers on all files; `./scripts/run-dev-tests.sh --full`; engine gates; Scenario B alone, once, to measure UPG-1's old-script hop |
| W2 | Phase 2 | Pre-commit tiers; `run-dev-tests.sh --full`; engine gates; every image built once; the golden compose config test |
| W3a, W3b | Phase 3, two batches | Pre-commit tiers; `run-dev-tests.sh --full`; engine gates |
| W4 | Phase 4 | The W2 set; the fresh-install scenario once per footprint; the Helm leg: static, CPU install, GPU install (plan 14) |
| W5 | Phase 5 | Pre-commit tiers; docs build; link and redirect checks |
| W6 | Phase 6 | Each guard against an empty baseline; then the full test matrix and the release rehearsal, once: fresh install, upgrade from v0.6.1 and v0.6.0 with the contract assertions, lite, every footprint, the Helm leg |

A red goes back to one lane as code work. The next wave tests the fix with everything merged
since. A scenario or rehearsal run starts only after the owner says yes, and needs the live
stack stopped. A
GPU run starts only after the coordinator has reserved the GPU through the shared-host protocol.

**Stop and review:**

1. **S0, before phase 0:** the owner reads this program and answers the owner decisions.
2. **S1, after phase 1:** the owner reviews the move map, the deletion lists and the measured
   contract table. Nothing moves before this.
3. **S2, after W2:** the new layout is what a visitor sees. Owner review.
4. **S3:** plan 08 screen-level work waits for the owner's UX audit.
5. **S4, before W4:** the footprint defaults.
6. **S5, before ROOT-5:** the C5 gate result.
7. After every phase, an Opus review of the phase diff and of the test and CI pipeline as a whole.

## Models and effort

| Stage | Model | Effort |
|---|---|---|
| Inventory and audit lanes (phase 1), bounded deep-dives | Opus | high |
| Execution lanes | Sonnet | medium |
| Mechanical moves driven by the ledger | Sonnet | low |
| Phase review, pipeline review, final audit | Opus | high |

89 lanes in all: 17 Opus (inventories, audits, designs, the pipeline review, convergence) and
72 Sonnet, plus 7 Opus phase reviews. Each plan lists its own.

## Rules every lane inherits

- **Worktree:** `git worktree add .claude/worktrees/<lane> -b <type>/<lane>` from
  the current phase branch. Link `backend/venv` and `frontend/node_modules` to the main
  checkout. Never install into a worktree. Rust lanes set their own `CARGO_TARGET_DIR` outside
  the repo and `cargo clean` it when the lane merges.
- **Light checks only:** `scripts/lane-check.sh`; `scripts/safe-precommit.sh run --files <paths>`;
  unit tests for the code touched. No database, stack, e2e or GPU runs in a lane. Tests that need
  them are listed as "pending wave run".
- **Commits:** one concern per commit, conventional message with one scope, hooks on. Never
  `--no-verify`, never push, never merge.
- **Stack:** only through `./opentr.sh`. Never kill a process. Never read `.env`.
- **Findings are fixed, not silenced.** A baseline may only shrink.
- **Replace means delete:** the old internal path goes in the same change. User-facing contracts
  follow the table above instead.
- **Docs first:** read the official docs for the pinned version of each tool touched, and cite
  the pages in the commit body.
- **UI copy** lands in all 12 locales.
- **Every guard is proven:** plant a violation, watch it fail, remove it.
- **Report:** files changed, checks run with results, tests pending the wave, anything left
  behind. Set the plan's `Status` line in the lane's last commit. Then remove the worktree.

## Owner decisions

Each has a recommendation. Lanes that depend on one say so.

| # | Decision | Recommendation |
|---|---|---|
| O1 | Shipped overlays stay at the root until the C5 gate passes | Yes. The root shows 13 compose files instead of 1 until then |
| O2 | R4 asks for at most one compose file at the root; R10 keeps the 12 shipped overlays there for upgrades from v0.6.x | Accept 13 in v0.7.0 and 1 in the first release whose upgrade sources all carry UPG-2's handover. UPG-1's measurement in W0 is the evidence |
| O3 | Management CLI language (D3) | Keep bash, split and table-driven. If a typed CLI is ever wanted, a Rust binary, not Python |
| O4 | `tools/engine-spikes/` (20.8K lines, 11 hooks) | Delete once the paper benchmark data is captured; move any harness still used into `ot-engine-bench` first |
| O5 | Shipped-release plans and superseded guides in `docs/` | Delete; git history keeps them. No `archive/` folder |
| O6 | 60 MB of profile data under `docs/` | Move to a release asset; keep the summary tables in the repo. No history rewrite |
| O7 | Footprint default | `auto` on fresh installs only; existing installs stay `standard` (C11) |
| O8 | `.env.example` size | At most 30 names in 80 lines; admin settings leave it; the rest go to the generated reference page |
| O9 | Docs structure | Nine sections under four navigation entries, derived from the page inventory; URLs unchanged (D6) |
| O10 | `CLAUDE.md` budget | Per-file cap 400 to 300 to 200 in steps; total at most 9,000 lines (D9) |
| O11 | Supported upgrade sources | The last two minor series, as the rehearsal derives. Older installs upgrade in steps |
| O12 | `docs/market-research/` (6 files) in a public repo | Confirm they are meant to be public; otherwise move them out |
| O13 | Helm chart status at first release | Ship as `0.x`, experimental; tested on single-node k3d, CPU and GPU; multi-node GPU scheduling stated as untested |
| O14 | One backend Dockerfile with targets, and Bake for the build script | Only if CTR-1's measurements meet the criteria in plan 11 |

## Traceability

| Requirement | Phases | Lanes | Guard or test that proves it |
|---|---|---|---|
| R1 Whole-repo review and organisation | 1-5 | Every inventory lane (ROOT-1, BE-1, JOB-1, FE-1, RS-1, CTR-1, XL-1, XL-2, DEP-1, AUD-1); ROOT-3, ROOT-4, DOC-2, DOC-3a..c, RS-2, RS-3, RS-5, CTR-2, CTR-3, BE-6, FE-2, FE-7, DEP-2, OBS-1..4, CLI-1, CLI-2 | `guard-root-entries`, `guard-scripts-layout`, the `docs/` layout test, the layering test with the crate map, `test_dockerfile_rules.py`; XL-5's end values for every starting metric |
| R2 Drift fixed in every language | 0, 1, 3, 6 | XL-G1, XL-G3, XL-1..5, SH-1; BE-1..7; JOB-1..4; FE-1, FE-3..6, FE-8; RS-1, RS-4, RS-5; TST-3, TST-4; CLI-1; DEP-2 | `guard-duplicates` over Python, TypeScript, Svelte, Rust and shell; `guard-vulture`, `guard-knip`, `engine-shear`; the shell-helper guard; `import-linter`; every baseline only shrinks; two convergence passes with nothing new |
| R3 Root README | 5 | AUD-2 | `guard-readme-budget` (root at most 80 lines, directory READMEs at most 60); `guard-root-entries` (no offline README at the root) |
| R4 Compose files and root | 0, 1, 2, later | XL-G2, ROOT-1, ROOT-2, ROOT-3, ROOT-4, CTR-2, RS-2, ROOT-5 | `guard-root-entries` (82 to 44, then 32); `test_overlay_table.py`; `test_compose_config_golden.py`. One compose file at the root is reached by ROOT-5 (see O2) |
| R5 A small `.env` | 1, 3 | ENV-0, ENV-1, ENV-2, ENV-3 | Env-count ratchet (30 names, 80 lines); reference-coverage test; default-equality test; resolver precedence tests; form-field test; `i18n-parity`; `guard-raw-env` |
| R6 Docs site | 0, 1, 5 | DOC-1, DOC-4, DOC-2, AUD-1, AUD-3..9; pages from FP-5, OBS-4, K8S-4, DEP-4 | `guard-docs-pages` (routes, 200-line budget, image on screen pages); `guard-doc-references` with commands; the docs build; the unreferenced-image test |
| R7 Acknowledgements | 4, 5 | DEP-3, DEP-4, AUD-2 | Hook `acknowledgements-current`: each entry's licence is checked against the reports, `NOTICE` and the model manifest |
| R8 Kubernetes and Helm | 4, 6 | K8S-1..4 | Hook `helm-static`; the CPU and GPU install scripts as a test-matrix stage and rehearsal scenario; `test_helm_compose_parity.py`; the rehearsal criteria require a green GPU row |
| R9 Deployment footprints | 3, 4, 6 | JOB-4, FP-1..5 | Footprint table parity test; queue-coverage test; the fresh-install scenario per footprint, with a measured row required |
| R10 Existing users keep working | 0, 2, 3, 6, later | UPG-1, UPG-2, UPG-3, ROOT-1, ROOT-2, ENV-1, ENV-3, FP-2, FP-4, JOB-3, AUD-3, ROOT-5 | `test_user_contracts.py` (C2, C3, C4, C10 snapshots); the handover test; Scenario B from v0.6.1 and v0.6.0, including the old release's own `update-full` and the contract assertions; the route snapshot (C14) |
| R11 Execution-ready plans | all | Each lane states owned files, steps, checks, guard and done; bounded deep-dives are the tables in D2 and in plans 05, 09, 11, 14 | Opus phase reviews; XL-3's adversarial pass over every inventory; TST-1, TST-2 and TST-5 keep the tests falsifiable and the harness honest |
| R12 Process and standards | all | The phase order, the move ledger, the serial move phase, one wave per batch; TST-6 and the phase reviews; BE-2, BE-8, CTR-3, FE-3..5 (after the UX audit), DOC-3a..c | The ledger check at each merge; the "How each standard is checked" tables in plans 06, 08, 10, 11; pre-commit at both stages in every wave; stop points S0-S5 |
