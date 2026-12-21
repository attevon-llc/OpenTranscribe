# 00 Structural decisions

The cross-cutting choices, made once. Topic plans cite them as D1-D10. Each gives the decision, the
measured reason, and the official page it rests on. "Read" means read for this plan on
2026-12-13; work items re-read the page for the pinned version of the tool before they act.

User-facing contracts (C1-C19) are in the [README](README.md#upgrade-and-compatibility). Where a
decision meets a contract, the contract wins. The layout inside `backend/`, `frontend/`,
`scripts/` and the test tree is in the [layout standards](00-layout-standards.md) (L1-L6).

## D1 Repo root: an allowlist

**Decision.** The root holds only what a tool or a user contract needs there.

| Kind | Entries allowed at the root |
|---|---|
| Directories | `.claude/`, `.github/`, `backend/`, `frontend/`, `engine/`, `docs/`, `docs-site/`, `scripts/`, `deploy/`, `nginx/` (C10), `security/` |
| Project files | `README.md`, `LICENSE`, `NOTICE`, `SECURITY.md`, `CHANGELOG.md`, `CLAUDE.md`, `VERSION` |
| User contract (C1, C4) | `docker-compose.yml`, `opentranscribe.sh`, `setup-opentranscribe.sh`, `release-manifest.txt`, `.env.example` |
| Developer entry | `opentr.sh`, `pyproject.toml` |
| Tool configuration found by path | `.gitignore`, `.gitattributes` (LF shell scripts for Windows clones run from WSL), `.gitleaks.toml`, `.hadolint.yaml`, `.markdownlint-cli2.jsonc`, `.pre-commit-config.yaml`, `.shellcheckrc`, `.dockleignore`, `.git-blame-ignore-revs` (new, FE-2: the hosting site reads it at the root) |

That is 33 entries, down from 82.

**Where the rest goes.**

| Today | Target | Note |
|---|---|---|
| 23 dev, test and bench overlays, and `docker-compose.override.yml` | `deploy/compose/` (D2) | Phase 2 |
| 12 shipped overlays | `deploy/compose/` (D2) | Phase 2, with the manager's layout migration (UPG-2) |
| (new) Helm chart | `deploy/helm/opentranscribe/` (D10) | Plan 14 |
| `monitoring/` | `deploy/monitoring/` | Bind paths in the monitoring overlay move in the same commit |
| `demo/` | `deploy/demo/` | |
| `docker/keycloak/` | `deploy/compose/dev/keycloak/` | Test image next to its overlay (D8) |
| `windows-installer/` | `deploy/windows-installer/` | File names stay (C16) |
| `security-reports/`, `.zap/` | `security/reports/`, `security/zap/` | `security/keys` and `security/vex` stay |
| `assets/` (one image) | `.github/assets/` | |
| `benchmark/` (6 files) | `backend/tests/eval/` next to its consumer | ROOT-1 confirms the consumer |
| `database/README.md` | Merged into the developer guide, then deleted | No file references it |
| `README-OFFLINE.md`, `TELEMETRY.md` | Docs-site pages (D6) | The offline package builder renders its copy from the page |
| `.env.test.example` | `backend/tests/.env.test.example` | One reference |
| Root `package.json`, `package-lock.json` | Deleted, or moved to the one consumer | One dependency; ROOT-1 finds the consumer |
| `tools/engine-spikes/` | Deleted once the paper benchmark has run (decided). Until then `tools/` stays, as one entry of the root baseline with that reason | See D7; RS-2 is held |
| `.claude/v0.5.0-release-plan.md` | Deleted | Shipped long ago |

**Guard.** `guard-root-entries`: every tracked root entry is one of the 33 above, or is in the
guard's baseline (`layout_root.txt`, the 50 other entries of today), which only shrinks, in the
same commit as each move ([L6](00-layout-standards.md#l6-the-layout-guard)).

## D2 Compose files

**Docs read.**

- Merge: "all paths must be defined relative to the base file", the first `-f`
  (<https://docs.docker.com/compose/how-tos/multiple-compose-files/merge/>).
- Include: an included file "loads as an individual Compose application model, with its own
  project directory"; "Compose reports an error if any resource from `include` conflicts"
  (<https://docs.docker.com/compose/how-tos/multiple-compose-files/include/>). The long syntax
  takes `path`, `project_directory` and `env_file`
  (<https://docs.docker.com/reference/compose-file/include/>).
- Profiles: "Services without a `profiles` attribute are always enabled"; core services should
  not have one (<https://docs.docker.com/compose/how-tos/profiles/>).
- Project directory: with `-f`, it is the directory of the first file
  (<https://docs.docker.com/compose/how-tos/environment-variables/envvars/>).

**Measured.** 37 files, 4,734 lines. 10 overlays only add services; 26 change services of the
base file. References to compose file names: about 1,960 lines in 455 files.

**Decision.**

1. **The base file stays at the root, with its name** (C4). It is always the first `-f`, so every
   relative path in every overlay keeps resolving from the repo root, and the project name and
   volume names do not change. No rename to `compose.yaml`: Compose still reads the old name and a
   rename would touch every reference for no gain.
2. **The root holds one compose file, in v0.7.0.** Everything else is under `deploy/compose/`.
   The install layout mirrors the repo, because a manifest path is both the download path and
   the install path.
3. **Three kinds of file, one rule each.**

   | Kind | Where | How it is selected |
   |---|---|---|
   | **Mode overlay**: changes base services (prod, gpu, gpu-scale, engine-gpu, engine-scale, lite, nginx, pki, offline, db-roles, backup, scratch-tmpfs, demo, local, nas, watch, home) | `deploy/compose/docker-compose.<name>.yml` | `-f`, chosen by the CLI from one table |
   | **Optional service set**: only adds services (monitoring, embeddings) | `deploy/compose/services/docker-compose.<name>.yml`, each service with a profile | `-f` plus `--profile`, chosen by the CLI |
   | **Dev and test set** (the dev file, keycloak, authentik, ldap-test, smb-test, mocks, bench) | `deploy/compose/dev/` | The dev file with `-f`. Additive sets: `include:` from the dev file, with a profile. Sets that change a service: `-f` |

4. **`include:` is used only from the dev file, never from the base file.** Compose has no
   optional include: a missing included file fails every command. The base file is shipped to
   installs, so anything it included would become a file every install must have. An included
   file sets `project_directory`, so its relative paths resolve from the repo root, and uses no
   include-level `env_file`.
   Note 2026-12-19: not done, by decision: Compose `include:` does not fit optional overlays that override services of the base file (it does not merge a resource of the same name, documents no conditional inclusion, and resolves paths from the included file; docs.docker.com/compose/how-tos/multiple-compose-files/include/, read 2026-12-19); the `-f` chains built from `overlays.tsv` stay.
5. **Files keep their base names** when they move (`docker-compose.pki.yml` becomes
   `deploy/compose/docker-compose.pki.yml`). Every doc and test that names a file stays readable,
   and the reference rewrite is a prefix change.
6. **`docker-compose.override.yml` becomes `deploy/compose/dev/docker-compose.dev.yml`**, passed
   by `opentr.sh`. Compose auto-loads an override file, which is how a bare `docker compose` in a
   checkout could attach to a differently configured stack. Moving it removes that trap.
7. **Fewer files.** The three `embeddings-gpu-{a,b,c}` files (35 lines each, one profiled service
   each) merge into the embeddings set. `engine-sweep` and `engine-fast-diarization` (18 and 15
   lines, one environment change each) become a variable that selects an engine operator file,
   if ROOT-1 confirms nothing else differs.
   Note 2026-12-19: not done, by decision: Compose `include:` does not fit optional overlays that override services of the base file (it does not merge a resource of the same name, documents no conditional inclusion, and resolves paths from the included file; docs.docker.com/compose/how-tos/multiple-compose-files/include/, read 2026-12-19); the `-f` chains built from `overlays.tsv` stay.
8. **One overlay table**: `deploy/compose/overlays.tsv` (`flag`, `file`, `kind`, `modes`,
   `shipped`). It ships. Both `opentr.sh` and the installed `opentranscribe.sh` build their
   chains from it, and its shipped rows are the compose rows of `release-manifest.txt`. A test
   fails when a compose file is not in the table or a row names a missing file.

**Order.** Phase 2 moves all 36 files in one work item (ROOT-2): 37 compose files at the root
become 1. Existing installs are moved by the 0.7.0 manager (UPG-2, contract C5).

**Proof for every compose change.** The resolved configuration is equal before and after:
`docker compose <chain> config` for each chain in a fixed matrix (dev, prod, lite, offline,
nginx, pki, gpu-scale, each test overlay), normalised and compared. ROOT-2 adds this as
`backend/tests/unit/test_compose_config_golden.py`. It needs Docker but no running stack.

**Compose version.** `include:` arrived in Compose 2.20.0
(<https://github.com/docker/compose/releases/tag/v2.20.0>). It sets no new floor for installs:
the shipped base file already uses `env_file` entries with `required: false`, which need 2.24.0
(<https://docs.docker.com/compose/how-tos/environment-variables/set-environment-variables/>).
The 0.7.0 manager checks for 2.24.0 before it changes anything (C17).

## D3 Management CLI: keep bash

**Measured.** `opentr.sh` 3,770 lines, `opentranscribe.sh` 2,342, `setup-opentranscribe.sh`
2,723, plus 12.7K lines in `scripts/lib/`. 231 backend test files reference the CLIs. The install
was broken for 22 days earlier this year.

| Option | Cost | Gain |
|---|---|---|
| Keep bash, restructure | Split `opentr.sh` into a dispatcher and command modules; one overlay table | No new runtime; the single-file installer stays; tests keep working |
| Python (Typer) | Rewrite 8.8K lines and re-point about 230 tests; a Python runtime and packages on every user's host, which today needs only Docker | Typed arguments, generated help, completion |
| Rust (clap) | Same rewrite; a signed binary per OS and architecture; a bash bootstrap to fetch it anyway | The same, with no host runtime |

**Decision.** Keep bash for both CLIs (decided).

- `setup-opentranscribe.sh` stays one self-contained file: it runs before anything is downloaded.
- `opentranscribe.sh` keeps its name, path, subcommands and flags (C1, C2).
- `opentr.sh` becomes a dispatcher of at most 300 lines. Each command group lives in
  `scripts/cli/<group>.sh`. Shared helpers stay in `scripts/lib/`.
- New commands: `doctor` and `footprint` (plans 04 and 05), in both CLIs.
- Engine developer tasks that need only cargo go to `cargo xtask`, which exists and is typed.

## D4 `scripts/` layout

**Measured.** 178 loose files and 37 directories at the top level (179 on 2026-12-17: one audit
script was added). 43 of 169 loose scripts are not named in `scripts/README.md` or
`scripts/CLAUDE.md`. 22 of the directories are benchmark, oracle
or parity tooling.

**Decision.** The top level of `scripts/` holds directories, `README.md` and `CLAUDE.md` only.

| Directory | Holds | Loose files today (by name prefix) |
|---|---|---|
| `scripts/cli/` | Command modules of the two CLIs (D3) | new |
| `scripts/lib/` | Shared sourced libraries (exists) | |
| `scripts/dev/` | Day-to-day developer tools | `lane-check`, `safe-precommit*`, `fix-*`, `frontend-check`, `orphan-*`, `seed-*`, `reset-*` |
| `scripts/test/` | Test runners and the test matrix; `e2e/` moves under it | `run-*`, `test-*`, `mutation-*`, `rerun-*`, `testrun-*` |
| `scripts/build/` | Image builds and generators | `build-*`, `docker-build-push*`, `generate-*`, `gen-*`, `push-*` |
| `scripts/engine/` | Engine helpers that need Docker or the stack | `engine-*`, `kernel-builder.sh` |
| `scripts/ops/` | Scripts shipped to installs: models, certificates, backups; `pki/`, `demo/`, `model_download/` move under it | `download-*`, `fix-model-permissions.sh`, `generate-ssl-cert.sh`, `voiceprint-*`, `install-*`, `uninstall-*` |
| `scripts/security/` | Scans, SBOM, licences | `security-*`, `zap-*`, `check-licenses.py`, `generate-sbom-report.py` |
| `scripts/bench/` | The 22 benchmark, oracle and parity directories, one level down | `benchmark*`, `bench-*`, `score-*`, `compare-*`, `soak-*`, `scale-*` |
| `scripts/guards/` | Ratchets (exists); `audit_tests/` and `session_lifetime_audit/` move under it | `check-*`, `audit-*`, `validate-*`, `verify-*` |
| `scripts/release/`, `scripts/release-tests/` | Unchanged | `release*` |
| `scripts/notes/` | Unchanged | |

- The prefix column is the default rule. ROOT-1 writes the exact row for each file into
  `inventory/move-map.tsv` and settles the files the rule does not place.
- A script with no caller in CI, a hook, another script, a doc or the manifest is deleted, not
  moved. ROOT-1 lists the evidence.
- Paths in `release-manifest.txt` move like any other: a manifest and the scripts it lists are
  always fetched at the same ref. The 0.7.0 manager archives a shipped file the new manifest no
  longer lists (UPG-2), and a script a docs page tells a user to run by path is contract C19.
- A script that finds the repo root or a library from its own location is fixed in the commit
  that moves it ([L3](00-layout-standards.md#l3-scripts) rule 6).
- `backend/scripts/` keeps only what the image runs (entry points, health checks). Its benchmark
  files move to `scripts/bench/` or are deleted, with one exception: the six boundary-benchmark
  files (`benchmark_boundary.py`, `boundary_replay.py`, `der_metric.py`, `make_seam_labels.py`,
  `nlp_to_rttm.py`, `score_earnings21_cpwer.py`) stay in `backend/scripts/`. They import
  `app.*`, run in the backend container (`./backend:/app`), and `backend/tests` imports them as
  `scripts.<name>`; a root `scripts/` path satisfies neither in the container nor in CI. Their
  ledger rows are `keep`.
- `backend/app/scripts/` stays: modules run as `python -m app.scripts.<name>` inside the image.

**Guard.** `guard-scripts-layout`: no loose file at the top of `scripts/` except the two docs. It
starts as a shrinking baseline of today's loose files and ends empty. Naming, the `--help` rule
and "anything an install runs ships" are in [L3](00-layout-standards.md#l3-scripts).

## D5 Settings tiers

**Measured.** `.env.example`: 1,223 lines, 523 names; 4 more names are written by the installer or read by the
manager and are in no file. A name the manager reads, the installer writes, or a shipped compose
file interpolates is never class (b). First-pass class of every name:
[`inventory/env-classification.tsv`](inventory/env-classification.tsv).

| Class | Names | Meaning |
|---|---|---|
| (a) bootstrap | 80, plus 58 to confirm | Secret, port, bind address, data path, image, GPU choice, data-service bootstrap |
| (b) admin UI | 294 | Read only by the backend at run time, plus provider API keys, which the admin UI already configures |
| (d) advanced | 91, plus 3 to confirm | Needed when a container starts: sizing, pools, engine settings |
| test tier | 1 | Read only by bench scripts |
| (c) dead or shadowed | 0 by token match | Every name still appears somewhere. Shadowed names (a database value always wins) need the semantic check in ENV-0 |

**Decision.**

1. **Basic tier: `.env.example` holds at most 30 names in at most 80 lines** (a target the
   owner accepted), down from 523 names in 1,223 lines. It holds only what must exist before the app starts:
   the generated secrets, ports and bind addresses, model and backup paths, GPU choice,
   deployment mode, footprint, image tag. A name leaves the file when the backend does not need
   it at startup: it can be an admin setting, it has a coded default, or nothing reads it.
2. **Advanced tier: one generated reference page.** Every other name a container needs at start
   is documented there with its default. Users add the few they need to the same `.env`. There
   is no second runtime file.
3. **Admin tier: database-backed settings with a coded default**, edited in the admin UI with no
   restart. Anything that can be set in the UI is set in the UI.
4. **Test tier:** names only tests or benches read appear in neither file.
5. **Nothing a user has set is lost (C8).** One resolver for every moved setting, with the
   precedence the auth configuration already uses: **database, then `.env`, then the coded
   default** (`AuthConfigService.get_effective_config` in
   `backend/app/services/auth_config_service.py`; the getter is `get_setting` in
   `backend/app/services/system_settings_service.py`). Seven existing migrations seed setting
   rows, and a seeded default would hide a `.env` value. So: no migration seeds a row for a key
   that has a coded default, and one revision removes a seeded row that still equals its default
   where the environment sets another value (ENV-1). The admin page shows where each value
   comes from, read from the settings object's `model_fields_set`.
6. **One default per name.** The coded default is the source. A compose `${NAME:-default}` either
   equals it or is dropped. Three names have conflicting defaults across compose files today.

7. **One generated reference.** The reference page is generated from the settings classes' JSON
   schema (`model_json_schema`) and the compose files, not from a hand-kept list.

**Guards.** A count ratchet on `.env.example` names. A test that every name interpolated in a
shipped compose file is in the basic file or the reference page (75 are in neither today). A test
that compose defaults equal coded defaults. `guard-raw-env` and
`test_settings_fields_documented.py` already exist.

## D6 Documentation: structure and density

**Docs read.** Diátaxis: tutorials serve learning, how-to guides serve a task, reference gives
facts, explanation gives understanding (<https://diataxis.fr/start-here/>). It is applied in
small steps: "It certainly does not mean that you should create empty structures"
(<https://diataxis.fr/how-to-use-diataxis/>). Docusaurus binds a doc to the sidebar that lists it
(<https://docusaurus.io/docs/sidebar/multiple-sidebars>).

**Measured.** 130 pages, 279K words, median 174 lines, 27 pages over 400 lines. 31 of the 47
pages in UI sections have no image. 35 pages name a removed component. Per page:
[`inventory/docs-pages.tsv`](inventory/docs-pages.tsv).

**Decision.**

1. **Nine sections, derived from the pages that exist**, grouped under four navigation entries.
   Each section is ordered tutorial, how-to, reference, explanation.

   | Navigation | Section | Reader | Pages today | Lines | Over budget |
   |---|---|---|---|---|---|
   | **Use** | Get started | Installs on one machine: install, first transcript, updates, backups, troubleshooting, FAQ | 17 | 6,104 | 11 |
   | | Using the app | Transcribing, live, speakers, search, chat, tags, collections, export | 24 | 4,433 | 9 |
   | **Administer** | Administration | Organisation admins and platform admins: users, organisations, holds, support access | 9 | 1,385 | 3 |
   | | Authentication | LDAP, OIDC, SAML, PKI, proxy, groups, service tokens, password policy | 12 | 2,330 | 4 |
   | | Privacy, legal and compliance | Erasure, audit, FIPS, templates, legal documents, licences | 17 | 1,766 | 1 |
   | **Deploy** | Deploy and operate | Production, offline, scaling, multi-GPU, monitoring, storage, runbooks | 17 | 6,118 | 9 |
   | | Models and integrations | Local models, precision, bring your own model, LLM providers, embeddings, the API | 10 | 2,175 | 5 |
   | | Reference | Settings, CLI commands, ports, footprints | 1 | 1,350 | 1 |
   | **Develop** | Developers | Architecture, contributing, testing, the Rust engine, internals | 23 | 6,544 | 12 |

   Why nine and not the five audiences alone: the inventory holds three clusters that fit none
   of them. Ten pages are about models and model providers. Seventeen are privacy, legal and
   compliance material that an auditor reads, not an operator. Twenty-four are for people who
   only use the app and never install it. "Reference" has one page today because settings, CLI
   and port facts are scattered through how-to pages; pulling them out is how the long pages
   get short.

   **A "Run it for a team" path** serves the small-business reader. It is one landing page in
   Administer that links, in order, to sizing and footprints, single sign-on, backups and
   recovery, retention and legal holds, compliance, and upgrades. The homelab reader's path is
   "Get started". Both are entry pages over the same sections, not copies of them.

   Every current page has its section in the `target_section` column of
   `inventory/docs-pages.tsv`. Pages the structure needs and the site lacks: SCIM, MFA,
   Kubernetes and Helm, footprints, observability, the API, the CLI reference, acknowledgements.
   Each is written by the plan that owns the feature, never as an empty placeholder.
2. **URLs do not change (C14).** Regrouping is done in `sidebars.ts`. A file moves only when the
   triage says it belongs to another audience, and then it gets a redirect.
3. **Density standard, per page.**
   - One task or one topic per page. The title says which.
   - A budget of 200 lines for tutorials, how-to guides and explanations. Generated reference
     pages are exempt.
   - The first screen says what the page is for and what the reader needs.
   - Tables and numbered steps before prose. No history: what changed belongs in the changelog.
   - A page about a screen shows the screen: at least one current screenshot.
4. **README and docs site.** The root README is a landing page of at most 80 lines: one line
   saying what the app is, one neutral screenshot or GIF, three strengths, a quickstart of three
   steps or fewer, and links to the docs-site sections. Everything else lives on the docs site.
   Offline installation lives on `installation/offline-installation`; the root README has one
   line pointing to it.
5. **Every README is short.** There are 52 tracked READMEs. The root is at most 80 lines. A
   directory README says what the directory is and links onward, in at most 60 lines.
   `scripts/README.md` (986 lines) becomes a generated index. The budget guard covers all 52 as a
   shrinking baseline, so the long ones (493, 423, 421, 356, 325 and 298 lines among them) are
   cut or merged into the developer guide over time and none can grow.
6. **`docs/` is the engineering record, not published:** `design/` (live plans), `results/`,
   `research/`, `agent-workflow/`, `whitepaper/`, `upstream-patches/`, `security/`, `releases/`.
   Its 57 loose guides duplicate docs-site pages or are history: each is merged into the site or
   deleted (decided; git history keeps them). The 61 MB of profile data in
   `docs/diarization-vram-profile/` leaves the tree as a release asset, with no history rewrite
   (decided).
7. **Public images are neutral:** demo data only, no real names, people or personal data.
8. **Acknowledgements are generated.** One data file is the source for the in-app About view,
   the docs-site acknowledgements page and the README pointer. A check compares each entry's
   licence with the licence reports, `NOTICE` and `engine/models/manifest.toml` (plan 03, DEP-4).
   Today the About view's credits are links written by hand in `AboutModal.svelte`.

**Guards.** A README line budget. A page-length ratchet for the docs site. The existing
`guard-doc-references` extended to root paths, `deploy/`, compose and Dockerfile names. The docs
build already fails on broken links. A route snapshot keeps C14.

## D7 Rust workspace

**Docs read.** A workspace shares one `Cargo.lock`, one output directory, and the
`[workspace.package]`, `[workspace.dependencies]` and `[workspace.lints]` tables
(<https://doc.rust-lang.org/cargo/reference/workspaces.html>).

**Measured.** One virtual workspace at `engine/`: 33 crates flat under `crates/`, plus `xtask`.
Excluded workspaces: `kernels/` (its own toolchain) and `fuzz/`. A layering test reads
`cargo metadata`. Lints already deny `unwrap`, `expect`, `panic` and bare `allow`. jscpd finds
105 clones (0.64%), 24 of them across crates. There is no `CLAUDE.md` under `engine/`, and the
crate map the workspace manifest refers to is not in the repo. `tools/engine-spikes/` is two more
workspaces (20.8K lines) with 11 pre-commit hooks; its own manifest says it is to be deleted.

**Decision.**

1. **Keep one workspace at `engine/`, crates flat under `engine/crates/`.** No nesting, no second
   product workspace.
2. **No crate renames** (the cost is every `use`, manifest and doc). The three name families are
   documented instead: `ot-engine-*` is the service and its pipeline stages; `ot-<model>` is a
   model or numeric library; `ot-*-ptx-sm*` holds generated kernel artefacts.
3. **The crate map lives in `engine/README.md`**, as a table the layering test checks.
4. **`members` stays an explicit list.** A new crate is added to the map first.
5. **`tools/engine-spikes/` is deleted** once the paper benchmark has run (decided). Any
   harness still used moves into `ot-engine-bench` first. The `tools/` directory then goes.
   RS-2 is held until then: it is skipped in the phase-2 order and runs alone afterwards.
6. **Engine tasks:** cargo-only tasks are `cargo xtask` subcommands; tasks that need Docker or
   the stack are in `scripts/engine/` (D4).
7. **`CLAUDE.md` guides:** one `engine/CLAUDE.md` of at most 200 lines (D9).
8. **Fixtures stay in git** (24 MB of weights, 6 MB of compiled kernels): tests must run from a
   plain clone and offline. A size ratchet stops silent growth.

## D8 Dockerfiles

**Docs read.** The default name is `Dockerfile`; "a common convention is to name these
`<something>.Dockerfile`" (<https://docs.docker.com/build/concepts/dockerfile/>). An ignore file
named after the Dockerfile sits beside it and "takes precedence over the `.dockerignore` file at
the root of the build context" (<https://docs.docker.com/build/concepts/context/>).

**Measured.** 10 Dockerfiles in 6 directories. 7 use `Dockerfile.<variant>`. `Dockerfile.prod` is
referenced in 117 files. The backend production and lite files share 89 of about 100 distinct
lines. 5 of 11 external base images are pinned by digest. 3 files set no `USER`.

**Decision.**

1. **A Dockerfile lives at the top of its component.** The shipped image is `Dockerfile.prod`;
   variants are `Dockerfile.<variant>` (`dev`, `test`, `lite`). The repo keeps its existing
   convention: moving 7 files to the other spelling would touch about 180 files for no gain.
2. **Four outliers change.**

   | Today | Target |
   |---|---|
   | `engine/docker/Dockerfile` (+ ignore file) | `engine/Dockerfile.prod` (+ `engine/Dockerfile.prod.dockerignore`) |
   | `engine/docker/Dockerfile.kernel-builder` (+ ignore file) | `engine/Dockerfile.kernel-builder` (+ ignore file) |
   | `docs-site/Dockerfile` | `docs-site/Dockerfile.prod` |
   | `docker/keycloak/Dockerfile` | `deploy/compose/dev/keycloak/Dockerfile` |

   `frontend/ffmpeg-wasm-build/Dockerfile` is deleted (CTR-3). `frontend/Dockerfile.prod` keeps
   the four WebAssembly stages, gains a `FROM scratch AS ffmpeg-wasm-export` target that
   `frontend/ffmpeg-wasm-build/build.sh` builds with `-o`, and runs the LGPL licence check itself
   (`configure-summary.txt`: no `--enable-gpl`, no `--enable-nonfree`), so the core that ships
   is the one checked. A test image's Dockerfile sits beside its test: `deploy/compose/dev/<name>/` and
   `deploy/helm/tests/<name>/`.
3. **Image names, tags and build contexts do not change (C12).**
4. **One backend Dockerfile with targets** (`cuda`, `lite`). CTR-1 confirmed it: 3 of 4 stages
   are equal once the requirements file is a build `ARG`. Layout: shared `ffmpeg-build`,
   `fonts`, `builder` (`ARG REQUIREMENTS`) and `runtime-base`; then `cuda` (deno, the `video`
   group) and `lite` (`DEPLOYMENT_MODE=lite`).
   `backend/Dockerfile.lite` is deleted when the targets land (CTR-3).
5. **Every external base image is pinned by digest**, written `image:tag@sha256:...` so the tag
   stays readable, and so is every third-party image a compose file names, and every image a
   script or a hook runs by name. Every image that
   runs in a deployment ends as a non-root user. A builder-only image is exempt, with the
   reason in the file.

**Guard.** A test over `git ls-files`: every Dockerfile path matches the rule, every external
`FROM` has a digest, every runtime image sets `USER`. `hadolint` already runs. The existing
image tests are extended, not repeated (plan 11 lists them). ROOT-3 creates the test with the
path rule; CTR-3 adds every other rule and makes every digest pin, in Dockerfiles and compose
files alike.

## D9 `CLAUDE.md` guides

**Docs read.** "target under 200 lines per CLAUDE.md file. Longer files consume more context and
reduce adherence." Files in subdirectories "load on demand", once a file there is read. Path-scoped
rules live in `.claude/rules/` with a `paths` field. Imports do not reduce context cost
(<https://code.claude.com/docs/en/memory>).

**Measured.** 100 files, 13,534 lines. 13 files sit within 12 lines of the 400-line cap: they
were trimmed to fit, not restructured. 24 files are over 200 lines. `engine/` has none. 19 name a
removed component. The root file still presents the old Python engine as the product.

**Decision.**

1. **Root file: at most 200 lines.** It holds what applies everywhere and what must never be
   missed: the stack rule, the no-kill rule, the commit and concurrency rules, the work order,
   and the map of nested files.
2. **Nested file: at most 200 lines, one per directory that has a trap.** A fixed shape: purpose,
   key files, rules, traps, checks to run. Nothing a reader gets from `ls` or a manifest.
3. **One fact in one place.** An incident story becomes one rule line with a link to
   `docs/agent-workflow/`.
4. **Language rules go to `.claude/rules/<language>.md` with `paths`**, not into several nested
   files.
5. **The cap steps down** in the existing `guard-file-size`: 400 to 300 to 200, each step in the
   work item that brings the files under it . A total-lines ratchet starts at 13,534 with a
   target of 9,000.
6. **Order:** this is the last phase (DOC-3), after paths settle. Two things happen earlier: the
   root file's false statements are fixed in phase 0 (DOC-1b), and `engine/CLAUDE.md` is written in
   phase 3.

## D10 Kubernetes: one vendor-neutral Helm chart

**Docs read.** Helm chart best practices: value names in camelCase, flat where possible, every
property in `values.yaml` documented, maps not lists so `--set` works
(<https://helm.sh/docs/chart_best_practices/values>); "A container image should use a fixed tag
or the SHA of the image" and "All PodTemplate sections should specify a selector"
(<https://helm.sh/docs/chart_best_practices/pods>). chart-testing: `ct install` runs
`helm install` and `helm test`, once per `ci/*-values.yaml` file
(<https://github.com/helm/chart-testing>). k3d GPU: a k3s image with the NVIDIA container
toolkit, `--gpus`, the device plugin and `runtimeClassName: nvidia`
(<https://k3d.io/stable/usage/advanced/cuda/>).

**Decision.**

1. **Location:** `deploy/helm/opentranscribe/`. The chart version is `0.x` and the docs call it
   experimental until it has run on a multi-node GPU cluster. Single-node GPU scheduling is
   proven locally (item 6).
2. **Generic Kubernetes only.** No resource of any one cloud provider. Values cover the storage
   class, ingress (class, hosts, TLS), secrets (an existing Secret by name), and GPU through the
   device plugin's resource name in `resources.limits`.
3. **Two vocabularies, each where its guideline puts it.** Chart structure uses camelCase, as the
   Helm guide asks (`ingress.className`, `gpu.resourceName`). Application settings keep their
   D5 names: an `env:` map passes the `UPPER_SNAKE` names unchanged into the ConfigMap, so the
   chart adds no second name for a setting.
4. **Footprints map to values files.** `standard` and `scale` from plan 05 become `values.yaml`
   and `values-scale.yaml`. The home footprints are compose-only. There is no compose `scale`
   chain: `scale` is the chart.
5. **Data services are in-chart StatefulSets with the images compose pins**, each with an
   `enabled` switch and an external-endpoint alternative. No third-party subcharts. The search
   service needs `vm.max_map_count` raised on the node; the chart documents it and offers an
   opt-in init container.
6. **The chart is tested as a real leg, in three steps:**
   - **Static:** `helm lint --strict`; `helm template` into kubeconform; a `values.schema.json`;
     `ct lint`.
   - **CPU install:** a throwaway k3d (or kind) cluster in Docker; install with `--wait`; readiness through
     probes; upload one short file through the API; it completes with segments and speakers;
     search finds it; uninstall cleanly.
   - **GPU install (required):** k3d with the NVIDIA runtime image and the device plugin. The
     GPU is chosen by UUID (`--gpus '"device=<UUID>"'`), never by index or count. Before the
     install the script asserts that the cluster sees exactly one GPU and that it is the
     reserved UUID, and refuses otherwise. Then the same smoke, plus proof that the engine pod
     used that GPU.
7. **Where it runs:** the static step and the CPU install in CI where runners allow; the static
   step as a leg of the release test matrix (`scripts/test-matrix.sh`); the two installs as
   one scenario of the release rehearsal, which the matrix's stage 3 runs. Not in a separate
   harness. Cloud-provider tests are out of scope for this repo.
8. **No drift from compose:** a test compares the chart's workloads, images and tags with the
   `standard` compose chain (the base file plus the production overlay) and `VERSION`.
9. **Migration and bucket set-up are not hooks by default.** A pre-install hook runs before
   the in-chart database exists, and a post-install hook waits on a readiness that needs the
   migration. K8S-1 decides the shape.

## Guidelines followed

R14: each decision follows a published guideline. "Read" means read for this plan; the others
are read and cited by the work item that applies them.

| Guideline | Backs | Departure, and why |
|---|---|---|
| Compose docs: merge, include, profiles, environment (read; links in D2) | D2 | The base file keeps the name `docker-compose.yml`, not `compose.yaml`: Compose reads both, and a rename would touch every reference for no gain |
| Docker build docs: Dockerfile, build context (read; links in D8) | D8 | `Dockerfile.<variant>`, not `<name>.Dockerfile`: the repo's existing convention in 7 of 10 files |
| Cargo reference: workspaces (read; link in D7); Rust API Guidelines, naming (<https://rust-lang.github.io/api-guidelines/>) | D7, plan 10 | None |
| Helm best practices; chart-testing; k3d CUDA guide (read; links in D10) | D10, plan 14 | None after item 3: camelCase for chart structure, D5 names inside `env:` |
| Diátaxis (read; links in D6); Docusaurus sidebars (read) | D6, plan 13 | Sections are grouped by reader first, then ordered by Diátaxis type inside each |
| The Twelve-Factor App, III Config (<https://12factor.net/config>) | D5 | Twelve-Factor keeps config in the environment. Here "config" in that sense, what varies between deploys (credentials, hosts, ports, paths), stays in `.env`. A setting an admin changes while the app runs is application data and lives in the database. The `.env` value is still honoured, so a deploy-time override remains |
| Google Shell Style Guide (<https://google.github.io/styleguide/shellguide.html>) | D3, D4, plan 12 | The guide says a script over about 100 lines should be in a structured language. The CLIs stay bash because the installer must run on a host that has only Docker (D3). The guide's other rules apply: functions, `main`, quoting, `shellcheck`, `shfmt` |
| Semantic Versioning 2.0.0 (<https://semver.org/>) | C8, C18, deprecation windows | SemVer lets a `0.y` release break anything. The plan is stricter: contracts are kept or migrated |
| Keep a Changelog 1.1.0 (<https://keepachangelog.com/>) | The breaking-change text | None |
| OpenSSF Scorecard checks (<https://github.com/ossf/scorecard/blob/main/docs/checks.md>) | Plans 03, 11 (Pinned-Dependencies, Dependency-Update-Tool, Vulnerabilities, Token-Permissions) | None; the score is recorded before and after |
| Google engineering practices, code review (<https://google.github.io/eng-practices/review/>) | The review after each phase: design, functionality, complexity, tests, naming, comments | None |
| PEP 8 through ruff (<https://peps.python.org/pep-0008/>); the Svelte 5 docs; WCAG 2.2 (<https://www.w3.org/TR/WCAG22/>) | Plans 06, 08 | None |
| Celery docs: tasks, routing, workers, optimizing (<https://docs.celeryq.dev/en/stable/>) | Plans 05, 07 | None |
| pytest docs: parametrize, fixtures; pytest-xdist | Plan 02 | None |
| PEP 735 dependency groups; pip hash-checking mode | Plan 03 | None |
| Claude Code memory docs (read; link in D9) | D9 | The cap steps down to 200 lines over time instead of at once |
| FastAPI "Bigger Applications"; PEP 8 names; pytest "Good Integration Practices"; SvelteKit "Project structure"; Celery task names (links in the layout standards) | L1-L6 | Shell file names stay kebab-case, where the Google guide prefers underscores: 218 of 229 names and the user-facing CLIs already use it |
| The official page of each formatter, linter, dead-code and duplication tool, per language (links in plan 15, "Coverage per language") | R16, plan 15 | Dockerfiles have no published formatter; Windows scripts are not linted; bandit's three skipped tests are left to ruff's equal rules. Each is a stated exemption |
| pre-commit: `run --all-files`, stages, hook languages (<https://pre-commit.com/>) | R16, the phase exit gate, XL-W | None |
| Trivy: severity filtering, VEX; Docker: pin base image versions, `ADD --checksum` (links in plan 03) | DEP-6, CTR-3 | None |
| Alembic: naming constraints, `Operations.f`, `alembic check` (links in plan 06) | MIG-1 | No naming convention is adopted, so `op.f()` is not used: adding a convention would rename existing constraints |
