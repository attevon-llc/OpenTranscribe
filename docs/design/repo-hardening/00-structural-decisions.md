# 00 Structural decisions

The cross-cutting choices, made once. Topic plans cite them as D1-D10. Each gives the decision, the
measured reason, and the official page it rests on. "Read" means read for this plan on
2026-12-13; lanes re-read the page for the pinned version of the tool before they act.

User-facing contracts (C1-C18) are in the [README](README.md#upgrade-and-compatibility). Where a
decision meets a contract, the contract wins.

## D1 Repo root: an allowlist

**Decision.** The root holds only what a tool or a user contract needs there.

| Kind | Entries allowed at the root |
|---|---|
| Directories | `.claude/`, `.github/`, `backend/`, `frontend/`, `engine/`, `docs/`, `docs-site/`, `scripts/`, `deploy/`, `nginx/` (C10), `security/` |
| Project files | `README.md`, `LICENSE`, `NOTICE`, `SECURITY.md`, `CHANGELOG.md`, `CLAUDE.md`, `VERSION` |
| User contract (C1, C4) | `docker-compose.yml`, `opentranscribe.sh`, `setup-opentranscribe.sh`, `release-manifest.txt`, `.env.example` |
| Developer entry | `opentr.sh`, `pyproject.toml` |
| Tool configuration found by path | `.gitignore`, `.gitleaksignore`, `.hadolint.yaml`, `.markdownlint-cli2.jsonc`, `.pre-commit-config.yaml`, `.shellcheckrc`, `.dockleignore` |

That is 32 entries, down from 82. While contract C5 holds the 12 shipped overlays at the root,
the count is 44.

**Where the rest goes.**

| Today | Target | Note |
|---|---|---|
| 23 dev, test and bench overlays, and `docker-compose.override.yml` | `deploy/compose/` (D2) | Phase 2 |
| 12 shipped overlays | `deploy/compose/` (D2) | Only through ROOT-5, after the C5 gate |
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
| `tools/engine-spikes/` | Deleted (owner decision O4) | See D7 |
| `.claude/v0.5.0-release-plan.md` | Deleted | Shipped long ago |

**Guard.** `guard-root-entries`: `git ls-files` root entries must be in an allowlist file. The
allowlist starts as today's 82 and may only shrink, in the same commit as each move.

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
2. **End state: the root holds one compose file.** Everything else is under `deploy/compose/`.
3. **Three kinds of file, one rule each.**

   | Kind | Where | How it is selected |
   |---|---|---|
   | **Mode overlay**: changes base services (prod, gpu, lite, nginx, offline, pki, the dev file and the rest) | `deploy/compose/docker-compose.<name>.yml` | `-f`, chosen by the CLI from one table |
   | **Optional service set**: only adds services (monitoring, embeddings) | `deploy/compose/services/<name>.yml`, each service with a profile | `include:` from the base file, started with `--profile` |
   | **Dev and test set** (keycloak, authentik, ldap-test, smb-test, mocks, bench) | `deploy/compose/dev/` | Additive ones: `include:` from the dev file, with a profile. Ones that change a service: `-f` |

4. **`include:` is used only for additive sets.** It cannot change a base service (conflicts are
   errors), which is exactly the line between the kinds above. An included file sets
   `project_directory` so its relative paths still resolve from the repo root.
5. **Files keep their base names** when they move (`docker-compose.pki.yml` stays
   `deploy/compose/docker-compose.pki.yml`). Every doc and test that names a file stays readable,
   and the reference rewrite is a prefix change.
6. **`docker-compose.override.yml` becomes `deploy/compose/docker-compose.dev.yml`**, passed by
   `opentr.sh`. It is not shipped to installs, so it is not a user contract.
7. **Fewer files.** The three `embeddings-gpu-{a,b,c}` files (35 lines each, one profiled service
   each) merge into the embeddings set. `engine-sweep` and `engine-fast-diarization` (18 and 15
   lines, one environment change each) become a variable that selects an engine operator file,
   if ROOT-2 confirms nothing else differs.
8. **One overlay table**: `deploy/compose/overlays.tsv` (`flag`, `file`, `kind`, `modes`,
   `contract`). `opentr.sh` builds its chain from it. A test fails when a compose file is not in
   the table or a row names a missing file.

**Order.** Phase 2 moves the 23 non-contract overlays and the dev file: the root drops from 37
compose files to 13. ROOT-5 moves the 12 shipped overlays later, after the C5 gate: 13 to 1.

**Proof for every compose change.** The resolved configuration is equal before and after:
`docker compose <chain> config` for each chain in a fixed matrix (dev, prod, lite, offline,
nginx, pki, gpu-scale, each test overlay), normalised and compared. ROOT-2 adds this as
`backend/tests/unit/test_compose_config_golden.py`. It needs Docker but no running stack.

**Bounded check before ROOT-2 uses `include:`.** Find the minimum Compose version that supports
`include:` with `project_directory` (the reference page). The installer today checks only that
`docker compose` exists. Add a version preflight to the installer and to `update-full` that stops
before anything changes. If the minimum is newer than what the oldest supported platform ships,
the optional service sets stay `-f` overlays and `include:` is not used.

## D3 Management CLI: keep bash

**Measured.** `opentr.sh` 3,770 lines, `opentranscribe.sh` 2,342, `setup-opentranscribe.sh`
2,723, plus 12.7K lines in `scripts/lib/`. 231 backend test files reference the CLIs. The install
was broken for 22 days earlier this year.

| Option | Cost | Gain |
|---|---|---|
| Keep bash, restructure | Split `opentr.sh` into a dispatcher and command modules; one overlay table | No new runtime; the single-file installer stays; tests keep working |
| Python (Typer) | Rewrite 8.8K lines and re-point about 230 tests; a Python runtime and packages on every user's host, which today needs only Docker | Typed arguments, generated help, completion |
| Rust (clap) | Same rewrite; a signed binary per OS and architecture; a bash bootstrap to fetch it anyway | The same, with no host runtime |

**Decision.** Keep bash for both CLIs (owner decision O3).

- `setup-opentranscribe.sh` stays one self-contained file: it runs before anything is downloaded.
- `opentranscribe.sh` keeps its name, path, subcommands and flags (C1, C2).
- `opentr.sh` becomes a dispatcher of at most 300 lines. Each command group lives in
  `scripts/cli/<group>.sh`. Shared helpers stay in `scripts/lib/`.
- New commands: `doctor` and `footprint` (plans 04 and 05), in both CLIs.
- Engine developer tasks that need only cargo go to `cargo xtask`, which exists and is typed.

## D4 `scripts/` layout

**Measured.** 178 loose files and 37 directories at the top level. 43 of 169 loose scripts are not
named in `scripts/README.md` or `scripts/CLAUDE.md`. 22 of the directories are benchmark, oracle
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
  always fetched at the same ref.
- `backend/scripts/` keeps only what the image runs (entry points, health checks, bucket and index
  creation). Its benchmark files move to `scripts/bench/` or are deleted.
- `backend/app/scripts/` stays: modules run as `python -m app.scripts.<name>` inside the image.

**Guard.** `guard-scripts-layout`: no loose file at the top of `scripts/` except the two docs. It
starts as a shrinking baseline of the 178.

## D5 Settings tiers

**Measured.** `.env.example`: 1,223 lines, 523 names. First-pass class of every name:
[`inventory/env-classification.tsv`](inventory/env-classification.tsv).

| Class | Names | Meaning |
|---|---|---|
| (a) bootstrap | 89, plus 41 to confirm | Secret, port, bind address, data path, image, GPU choice, data-service bootstrap |
| (b) admin UI | 293 | Read only by the backend at run time |
| (d) advanced | 100 | Needed when a container starts: sizing, pools, engine settings |
| (c) dead or shadowed | 0 by token match | Every name still appears somewhere. Shadowed names (a database value always wins) need the semantic check in ENV-0 |

**Decision.**

1. **Basic tier: `.env.example` holds at most 30 names in at most 80 lines** (owner decision
   O8), down from 523 names in 1,223 lines. It holds only what must exist before the app starts:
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
   `backend/app/services/system_settings_service.py`). An existing `.env` value keeps working
   with no migration. The admin page shows where the value comes from; saving there stores a
   database value, which then wins. `update-full` reports which `.env` lines are now editable in
   the UI.
6. **One default per name.** The coded default is the source. A compose `${NAME:-default}` either
   equals it or is dropped. Three names have conflicting defaults across compose files today.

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
5. **Directory READMEs** (`backend/`, `frontend/`, `engine/`, `scripts/`, `docs-site/`, `deploy/`)
   say what the directory is and link onward, in at most 60 lines. `scripts/README.md` (986
   lines) becomes a generated index.
6. **`docs/` is the engineering record, not published:** `design/` (live plans), `results/`,
   `research/`, `agent-workflow/`, `whitepaper/`, `upstream-patches/`, `security/`, `releases/`.
   Its 57 loose guides duplicate docs-site pages or are history: each is merged into the site or
   deleted (owner decision O5).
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
5. **`tools/engine-spikes/` is deleted** once the paper benchmark data is captured (O4). Any
   harness still used moves into `ot-engine-bench` first. The `tools/` directory then goes.
6. **Engine tasks:** cargo-only tasks are `cargo xtask` subcommands; tasks that need Docker or
   the stack are in `scripts/engine/` (D4).
7. **Agent docs:** one `engine/CLAUDE.md` of at most 200 lines (D9).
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
2. **Three outliers change.**

   | Today | Target |
   |---|---|
   | `engine/docker/Dockerfile` (+ ignore file) | `engine/Dockerfile.prod` (+ `engine/Dockerfile.prod.dockerignore`) |
   | `engine/docker/Dockerfile.kernel-builder` (+ ignore file) | `engine/Dockerfile.kernel-builder` (+ ignore file) |
   | `docs-site/Dockerfile` | `docs-site/Dockerfile.prod` |
   | `docker/keycloak/Dockerfile` | `deploy/compose/dev/keycloak/Dockerfile` |

   `frontend/ffmpeg-wasm-build/Dockerfile` stays: it is the only file of a self-contained build.
3. **Image names, tags and build contexts do not change (C12).**
4. **One backend Dockerfile with targets** (`cuda`, `lite`), if CTR-1 confirms the 89 shared
   lines are whole stages. Otherwise the two files stay.
5. **Every external base image is pinned by digest.** Every image that runs in a deployment ends
   as a non-root user. A builder-only image is exempt, with the reason in the file.

**Guard.** A test over `git ls-files`: every Dockerfile path matches the rule, every external
`FROM` has a digest, every runtime image sets `USER`. `hadolint` already runs.

## D9 Agent docs (`CLAUDE.md`)

**Docs read.** "target under 200 lines per CLAUDE.md file. Longer files consume more context and
reduce adherence." Files in subdirectories "load on demand", once a file there is read. Path-scoped
rules live in `.claude/rules/` with a `paths` field. Imports do not reduce context cost
(<https://code.claude.com/docs/en/memory>).

**Measured.** 100 files, 13,534 lines. 13 files sit within 12 lines of the 400-line cap: they
were trimmed to fit, not restructured. 24 files are over 200 lines. `engine/` has none. 19 name a
removed component. The root file tells readers to install a requirements file that does not
exist.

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
   lane that brings the files under it (O10). A total-lines ratchet starts at 13,534 with a
   target of 9,000.
6. **Order:** this is the last phase (DOC-3), after paths settle. Two things happen earlier: the
   root file's false statements are fixed in phase 0 (DOC-1), and `engine/CLAUDE.md` is written in
   phase 3.

## D10 Kubernetes: one vendor-neutral Helm chart

**Docs read.** Helm chart best practices: value names in camelCase, flat where possible, every
property in `values.yaml` documented, maps not lists so `--set` works
(<https://helm.sh/docs/chart_best_practices/values>); "A container image should use a fixed tag
or the SHA of the image" and "All PodTemplate sections should specify a selector"
(<https://helm.sh/docs/chart_best_practices/pods>). chart-testing: `ct install` runs
`helm install` and `helm test`, once per `ci/*-values.yaml` file
(<https://github.com/helm/chart-testing>).

**Decision.**

1. **Location:** `deploy/helm/opentranscribe/`. The chart version is `0.x` and the docs call it
   experimental until it has run on a real multi-node GPU cluster. Single-node GPU scheduling is
   proven locally (item 5).
2. **Generic Kubernetes only.** No resource of any one cloud. Values cover the storage class,
   ingress (class, hosts, TLS), secrets (an existing Secret by name), and GPU through the device
   plugin's resource name in `resources.limits`.
3. **Footprints map to values files.** `standard` and `scale` from plan 05 become
   `values.yaml` and `values-scale.yaml`: one Deployment per worker kind, replicas per kind. The
   home footprints are compose-only.
4. **Data services are in-chart StatefulSets with the same pinned images as compose**, each with
   an `enabled` switch and an "external endpoint" alternative. No third-party subcharts.
5. **The chart is tested as a real leg, in three steps, on this host:**
   - **Static:** `helm lint --strict`; `helm template` into kubeconform; a `values.schema.json`;
     `ct lint`.
   - **CPU install:** a throwaway k3d (or kind) cluster in Docker; install the chart; wait for
     readiness through probes; upload one short file through the API; it completes with segments
     and speakers; search finds it; uninstall cleanly.
   - **GPU install (required, not optional):** k3d with a custom k3s image that carries the
     NVIDIA container toolkit, `k3d cluster create --gpus`, the device plugin, and
     `runtimeClassName: nvidia` on the pod (<https://k3d.io/stable/usage/advanced/cuda/>). The
     same end-to-end smoke, plus proof that the engine pod used the GPU.
6. **Where it runs:** the static step and the CPU install in CI where runners allow; all three in
   a coordinator wave and as a stage of the release test matrix (`scripts/test-matrix.sh`), not
   in a separate harness. The GPU step uses one GPU, reserved by the coordinator through the
   shared-host protocol before it starts. A managed-cloud test is outside this repo.
7. **No drift from compose:** a test compares the chart's workloads, images and tags with the
   compose `scale` layout and `VERSION`.
