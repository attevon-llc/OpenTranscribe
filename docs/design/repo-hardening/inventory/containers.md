# Containers: audit for CTR-3 and CTR-4 (CTR-1, R1)

Measured on `317e394d8` (branch `docs/ctr-1-containers`, cut from `hardening/phase-1`), 2026-12-17.
Read-only: no Dockerfile, compose file, script or test changed. Nothing was built, pulled, started
or stopped. The only Docker calls were `docker image inspect` on images already in the local store
and `docker buildx bake --print` on a scratch file with the daemon unreachable. `hadolint` is the
host binary, 2.16.1. The hook pins `hadolint/hadolint:v2.14.0`.

Every problem below names the lane that fixes it. "Pending wave run" means the check needs the
registry, a build or a scan. The exact command is given.

## 1. Docs read

| Page | What it settles here |
|---|---|
| Multi-stage builds, <https://docs.docker.com/build/building/multi-stage/> | "You can specify a target build stage". BuildKit "only builds the stages that the target stage depends on". One file can hold the `cuda` and `lite` targets and a WebAssembly export target, and no target builds the others' stages |
| Build context, <https://docs.docker.com/build/concepts/context/> | A `<Dockerfile>.dockerignore` beside the Dockerfile takes precedence over the context's `.dockerignore` |
| Bake, <https://docs.docker.com/build/bake/> and <https://docs.docker.com/build/bake/contexts/> | "To use a result of one target as a build context of another, specify the target name with `target:` prefix". The same page: "In most cases you should just use a single multi-stage Dockerfile with multiple targets" |
| Compose build spec, <https://docs.docker.com/reference/compose-file/build/> | `additional_contexts` takes a path, a Git URL, `docker-image://` or `service:<name>`. It has no Bake-style `target:` |
| Dockerfile `ADD`, <https://docs.docker.com/reference/dockerfile/#add> | `--checksum` verifies "a remote Git or HTTP resource". For Git, "the checksum is the commit SHA". For HTTP it is `sha256:<hash>`. Example: `ADD --checksum=be1f38e https://github.com/moby/buildkit.git#v0.26.2 /` |
| Best practices, "Pin base image versions", <https://docs.docker.com/build/building/best-practices/#pin-base-image-versions> | `image:tag@sha256:...`. "Dependabot raises pull requests to update your base image tags and digests" |
| Multi-platform, cross-compilation, <https://docs.docker.com/build/building/multi-platform/> | `FROM --platform=$BUILDPLATFORM` runs a build stage natively "to prevent emulation from kicking in" |
| hadolint, <https://github.com/hadolint/hadolint> | Rule severities as printed by the run in list 3. `DL3015` and `DL3059` are `info`, so with `failure-threshold: warning` they would not gate even if they were enabled |

## 2. Backend production against lite, and the WebAssembly stages (decides D8 item 4)

Comments and blank lines stripped, then diffed.

| Stage | `Dockerfile.prod` | `Dockerfile.lite` | Equal? |
|---|---|---|---|
| `deno-bin` | `FROM denoland/deno:bin-2.9.8` | absent | n/a |
| `ffmpeg-build` | 6 instructions | same | **byte-equal** |
| `builder` | `git`, `pkg-config`, `requirements.txt` | neither package, `requirements-lite.txt` | equal except the requirements file name (one `ARG`) and two build-only packages. No requirement uses a Git URL, so `git` is unused in both |
| `fonts` | Noto fonts checked by `third_party/fonts/SHA256SUMS` | same | **byte-equal** |
| runtime | `useradd -G video`, deno copy, `postgresql-client gnupg`, `/app/data` and `/var/log/opentranscribe` reserved | no `video`, no deno, `libpq5`, neither path reserved, `DEPLOYMENT_MODE=lite` | 8 lines differ, 5 of them drift bugs (list 9b) |

**Answer: one backend Dockerfile with `cuda` and `lite` targets.** Today 2 stages are byte-equal.
A third (`builder`) is equal once the requirements file is a build `ARG`. That makes 3 of 4 stages
shared. The runtime stage differs by a label, the `video` group, `DEPLOYMENT_MODE` and the deno
copy. The other differences are bugs that make lite lose features (list 9b). Two files keep
drifting: the duplicates baseline already holds 3 clones in each file
(`scripts/guards/baselines/duplicates.txt` rows 2-3), and CTR-3's Done needs that part empty.
Target layout: shared `ffmpeg-build`, `fonts`, `builder` (`ARG REQUIREMENTS`), `runtime-base`. Then
`cuda` (deno, `video` group) and `lite` (`DEPLOYMENT_MODE=lite`). **Owner: CTR-3.**

**WebAssembly stages.** `emsdk-base` and `ffmpeg-base` are byte-equal in both files.
`ffmpeg-builder` and `ffmpeg-wasm-builder` differ only by the `COPY` path prefix. Only the
standalone file also writes `configure-summary.txt`, the LGPL check (no `--enable-gpl` or
`--enable-nonfree`, 0 encoders, 0 filters). So the core that ships is built without the licence
check. The standalone file runs that check, but its output never ships.

**Answer: `frontend/Dockerfile.prod` keeps the four stages.** It gains the summary step in
`ffmpeg-builder` and a `FROM scratch AS ffmpeg-wasm-export` target.
`frontend/ffmpeg-wasm-build/Dockerfile` is deleted.
`frontend/ffmpeg-wasm-build/build.sh` becomes
`docker buildx build -f ../Dockerfile.prod --target ffmpeg-wasm-export -o dist ..`. The reason:
the frontend image is built by plain `docker build` (`scripts/lib/prod-images.sh`), by
`docker buildx build` (`scripts/lib/component-builds.sh`) and by Compose (`docker-compose.prod.yml`,
`.bench.yml`, `.pki-dev.yml`). Only Bake has `target:` contexts, so keeping a second file would
break two of the three paths. The emsdk and node build stages produce output that does not depend
on the architecture, so they take `FROM --platform=$BUILDPLATFORM`. Then the arm64 leg does not run
emcc under emulation. **Owner: CTR-3.**

⚠️ This overrides D8 item 2 ("`frontend/ffmpeg-wasm-build/Dockerfile` stays"). The D8 row becomes
`DELETE` (list 6). The coordinator amends `00-structural-decisions.md` D8 item 2.

## 3. The four ignored hadolint rules

The card's command `hadolint --no-fail --config /dev/null <file>` does not work. hadolint rejects an
empty YAML stream ("Error parsing your config file ... empty YAML stream"), and its error text
names `DL3000` and `SC1099`, so a rule count over that output is wrong. Run instead:
`hadolint --no-fail --config <(printf 'ignored: []\n') <file>`. The coordinator fixes the CTR-1
card in `11-containers.md` step 3.

| Rule | Hidden findings | Where | Verdict |
|---|---|---|---|
| `DL3008` pin apt versions | 14 | `backend/Dockerfile.prod` 47, 92, 182; `.lite` 36, 68, 142; `.test` 62, 121; `engine/docker/Dockerfile` 71, 110, 194; `Dockerfile.kernel-builder` 47; `frontend/Dockerfile.prod` 19; `ffmpeg-wasm-build/Dockerfile` 24 | **Keep ignored.** Reason for `.hadolint.yaml`, on the same line: "conflicts with the security-update layer (`apt-get upgrade` keyed by `APT_SECURITY_REFRESH`, held by `test_image_security_patching.py`); Debian drops superseded versions from the security archive, so a pin breaks the build; the base is pinned by digest." The kernel builder already pins LLVM, where the version matters |
| `DL3018` pin apk versions | 1 | `frontend/Dockerfile.dev` 10 (`su-exec`) | **Keep ignored.** Reason: "Alpine keeps one version per package per branch, so a pin breaks the build when the branch moves; the base is pinned by digest and the release images run `apk upgrade`." |
| `DL3015` `--no-install-recommends` | 2 | `frontend/Dockerfile.prod` 19 and the WASM copy 24 (the `emsdk-base` apt line) | **Fix and enable.** Add the flag. If the image-tier build then lacks a tool, name that package explicitly (for example `libtool-bin`). Set the rule to `warning` in `override`, because at `info` it does not gate. After the WASM merge only the one line remains |
| `DL3059` consecutive `RUN` | 2 | `engine/docker/Dockerfile` 217/219 (two `install -d`); `frontend/Dockerfile.dev` 10/16 (`apk add`, `chown`) | **Fix and enable.** Neither pair is split for caching. Merge each pair and set the rule to `warning` |

Other findings that the committed config lets through, all owned by CTR-3:

| Rule | Count | Where | Fix |
|---|---|---|---|
| `DL3013` (overridden to `info`) | 2 | `backend/Dockerfile.prod` 60, `.lite` 47: `pip install --upgrade pip` with no version | Pin pip's version, or drop the upgrade (the 3.13 base ships a current pip). The builder is not reproducible today |
| `DL3066` (new in 2.16) | 5 | `USER appuser` / `USER nginx`: backend prod 302, lite 228, test 150, docs 109, frontend prod 146 | Numeric `USER 1000:999` (backend, the same ids as the engine and `CONTAINER_UID_GID`) and `USER 101:101` (nginx). Kubernetes `runAsNonRoot` cannot verify a user name (plan 14) |
| `DL3025` (warning in 2.16) | 2 | `HEALTHCHECK ... CMD wget ... \|\| exit 1`: docs 118, frontend prod 152 | Exec form `CMD ["wget","--quiet","--tries=1","--spider","http://127.0.0.1:8080/"]`. Without it, bumping the hook from 2.14.0 fails the gate |
| inline `# hadolint ignore=DL3006` | 1 | `backend/Dockerfile.test` 67 (`FROM ${BASE_IMAGE}`) | Keep. Its reason sits 10 lines above, past another stage. Move the reason onto the ignore line |

Pending wave run: recount under the hook's own 2.14.0 with
`scripts/safe-precommit.sh run hadolint --all-files`.

Duplicate check: `.github/workflows/security-scan.yml` job `dockerfile-lint` runs
`hadolint-action` v3.5.0, which bundles its own hadolint, on 2 of 10 Dockerfiles. The pre-commit
hook already lints all 10 in CI. **Delete the job (owner: DEP-6, which owns the scan workflow).**

## 4. Images whose last stage sets no `USER`

| File | Last stage | Kind | Answer |
|---|---|---|---|
| `frontend/Dockerfile.dev` | the only stage | runtime, dev stack only | **Exempt.** Text for the test to read: "Starts as root only so docker-entrypoint.dev.sh can repair the ownership of reused node_modules and .svelte-kit volumes, then su-exec drops to the bind-mount owner; proven by test_frontend_dev_dockerfile_non_root.py and scripts/test-frontend-dev-nonroot.sh." |
| `frontend/ffmpeg-wasm-build/Dockerfile` | `exportor`, `FROM scratch` | builder only, export with `-o` | **Exempt** while the file exists: "Export-only stage FROM scratch: two files, no executable, never run as a container." After list 2 the file is gone, and the new `ffmpeg-wasm-export` target in `frontend/Dockerfile.prod` carries the same text |
| `docker/keycloak/Dockerfile` | unnamed, `FROM quay.io/keycloak/keycloak:26.7.3` | runtime (test IdP container) | **Fix:** state the upstream user explicitly, `USER 1000`. Pending wave run: confirm `Config.User` with `docker buildx imagetools inspect quay.io/keycloak/keycloak:26.7.3 --format '{{json .Image}}'` |

Every other image ends non-root: backend prod, lite and test (`appuser`), docs and frontend prod
(`nginx`), engine `runtime`/`runtime-cpu` (`1000:999`), kernel builder (`1000:1000`). The engine's
`runtime-base`, `ffmpeg-test` and `ffmpeg-test-export` are intermediate or export stages, so
CTR-3's test finds runtime stages by target name, not as "the last stage".

## 5. `scripts/docker-build-push.sh` (1,266 lines): concerns and the order they move

**Decision: adopt Bake for the build definitions, then split the rest into modules.** A
`docker-bake.hcl` replaces three tables kept by hand in `scripts/lib/component-platforms.sh`
(`COMPONENT_PLATFORMS`, `ENGINE_FEATURES_FOR`, `ENGINE_TARGET_FOR`). It also replaces the
per-component Dockerfile, context and build-arg wiring in `scripts/lib/component-builds.sh`
(`build_backend`, `build_backend_lite`, `build_frontend`, `build_docs`, `build_engine`). The six engine
legs become one Bake `matrix`. Capability goes on each target as a label.
`list-platforms` reads `docker buildx bake --print`, so the component table keeps one home.
Measured here: `bake --print` printed the targets, contexts and platforms of a probe file with
`DOCKER_HOST` pointing at a missing socket. It needs no daemon and builds nothing (buildx v0.39.1).
The leg tags, index assembly, signing and scans stay in shell, because Bake does not model them.
CTR-4 checks that every job calling `list-platforms` has the buildx plugin
(`test_build_bare_tag_host_arch.py` uses fake producers). If one does not, `list-platforms` keeps a
shell table as its only home and Bake reads that table, not the other way round.

| Order | Concern | Functions | Lines | New home (CTR-4) |
|---|---|---|---|---|
| 1 | Registry tag cleanup | `cleanup_old_tags` (with nested `delete_tag`) | 77 | `registry-cleanup.sh` |
| 2 | Scanning | `update_security_tools`, `assert_components_scannable`, `assert_platform_table_matches_scan_components`, `run_security_scan`, `evaluate_scan_statuses`, `run_parallel_scans` (158, nested `return_early_if_missing`), `scan_only` | 370 | `build-scan.sh` |
| 3 | Index and signing | `assemble_capability_index`, `sign_pushed_images` | 45 | `assemble_capability_index` → `build-index.sh`; `sign_pushed_images` → existing `image-signing.sh` |
| 4 | Build flags and naming | `build_cache_args`, `build_output_flag`, `build_tag_args`, `build_leg_tag`, `build_backend_identity_args`, `build_frontend_identity_args`, `build_announce`, `component_repo` | 77 | `build-flags.sh` (identity args next to `build-identity.sh`) |
| 5 | Platform resolution | `list_platforms`, `effective_platforms_for_target`, `build_platforms`, `assert_local_mode_is_single_platform`, `build_platform_list` | 52 | `component-platforms.sh`, beside its table |
| 6 | Preconditions | `check_docker`, `check_docker_login`, `detect_changes` | 32 | `build-preflight.sh` |
| 7 | Entry | `main` (299, subcommand dispatch) and the globals block | ~330 | Stays in the entry file. `main` becomes one function per subcommand |
| 8 | Bake | the three tables and the per-component wiring | n/a | Bake file, in its own commit after the split (CTR-4 step 3); location per ROOT-3's layout |

Stale text CTR-4 fixes while moving: `component-platforms.sh` says "v0.5.0 ships exactly THREE
artifacts" and points at "backend/Dockerfile.prod's diar-native-bin-arm64 stage", which no
longer exists. `component-builds.sh` `build_backend` repeats the v0.5.0 note.
Outside CTR-4's Owns line (the coordinator decides): `scripts/lib/prod-images.sh` repeats the
Dockerfile, context and arguments of backend, frontend and docs for `start prod --build`. With
Bake it becomes `docker buildx bake --load <targets>` from the same file.

## 6. Consumers of each Dockerfile path (D8 rows for ROOT-1's ledger)

Columns are those of `inventory/move-map.tsv`. Consumers come from `rg -l` over tracked files.
The two repo-hardening plan pages are left out of every row.

| old path | new path | action | work item | consumers |
|---|---|---|---|---|
| `engine/docker/Dockerfile` | `engine/Dockerfile.prod` | move | ROOT-3 | `docker-compose.yml` (`dockerfile:`), `docker-compose.lite.yml`, `.github/dependabot.yml` (`directory: "/engine/docker"`), `scripts/engine-image-build.sh`, `scripts/engine-test-ffmpeg.sh`, `scripts/engine-cargo-hook.sh`, `scripts/security-scan.sh`, `scripts/lib/component-builds.sh`, `scripts/lib/component-platforms.sh`, `scripts/lib/engine-patched-cargo.sh`, `scripts/tests/test-publish-platforms.sh`, `engine/xtask/src/kernels/projects.rs`, `engine/xtask/src/upstream/vendor.rs`, `engine/README.md`, `engine/upstream/UPSTREAM_PRS.md`, `backend/docker/ffmpeg.sh`, `backend/Dockerfile.prod` (comment), `backend/tests/unit/` (`test_backend_named_volume_ownership.py`, `test_build_baked_version_read.py`, `test_engine_image_target_cache.py`, `test_image_security_patching.py`, `test_notice_attribution.py`, `test_opentr_engine_overlay.py`, `test_release_build_efficiency.py`), `docs-site/docs/developer-guide/engine-kernels.md`, `docs/whitepaper/RUNBOOK.md`, `docs/design/v080_followups_plan.md` |
| `engine/docker/Dockerfile.dockerignore` | `engine/Dockerfile.prod.dockerignore` | move | ROOT-3 | found by BuildKit beside the Dockerfile; no text consumer |
| `engine/docker/Dockerfile.kernel-builder` | `engine/Dockerfile.kernel-builder` | move | ROOT-3 | `scripts/kernel-builder.sh`, `scripts/wn_oracle/run-kernel-leg.sh`, `scripts/guards/check_duplicates.py` (`names=`), `engine/kernels/manifest.toml`, `engine/kernels/ot-{engine,nn,whisper}-kernels/Cargo.toml`, `engine/xtask/src/kernels/projects.rs`, `docs-site/docs/developer-guide/engine-kernels.md`, `.github/dependabot.yml` (same `/engine/docker` entry) |
| `engine/docker/Dockerfile.kernel-builder.dockerignore` | `engine/Dockerfile.kernel-builder.dockerignore` | move | ROOT-3 | found beside the Dockerfile |
| `docs-site/Dockerfile` | `docs-site/Dockerfile.prod` | move | ROOT-3 | `docker-compose.prod.yml` 189, `docker-compose.override.yml` 297, `docker-compose.bench.yml` 162 (`dockerfile: Dockerfile` under `context: ./docs-site`), `docker-compose.nginx.yml` (comment), `scripts/lib/component-builds.sh`, `scripts/lib/sbom_license.py`, `scripts/security-scan.sh`, `scripts/notes/docker-build-push.md`, `docs-site/.dockerignore`, `docs-site/docusaurus.config.ts`, `docs-site/README.md`, `frontend/CLAUDE.md`, `frontend/Dockerfile.prod` (comment), `security-reports/README.md`, `.github/dependabot.yml` (`/docs-site`, unchanged), `backend/tests/unit/` (`test_first_party_license_declarations.py`, `test_image_security_patching.py`, `test_node_version_consistency.py`, `test_npm_install_ignores_scripts.py`, `test_prod_images_carry_git_sha.py`, `test_release_docs_site_staging.py`, `test_telemetry_disabled.py`), `backend/.test_durations`; root `CLAUDE.md` already says `Dockerfile.prod` |
| `docker/keycloak/Dockerfile` | `deploy/compose/dev/keycloak/Dockerfile` | move | ROOT-3 | `docker-compose.keycloak.yml` (`build.context`), `.github/dependabot.yml` (`/docker/keycloak`), `.hadolint.yaml` (comment), `backend/tests/unit/test_keycloak_image_tag_tracks_dockerfile.py`, `scripts/notes/test-overlays.md`, `docs/design/repo-hardening/04-repo-root-scripts-and-config.md` |
| `frontend/ffmpeg-wasm-build/Dockerfile` | n/a | **DELETE** (list 2) | CTR-3 | `frontend/Dockerfile.prod` (comment "kept in sync by hand"), `frontend/ffmpeg-wasm-build/build.sh` (context `.`), `frontend/scripts/build-ffmpeg.js`, `frontend/src/ffmpegCore.test.ts` (`DOCKERFILES`), `backend/tests/unit/test_ffmpeg_wasm_emsdk_pin.py`, `docs-site/docs/developer-guide/ffmpeg-wasm-build.md`, `scripts/guards/baselines/duplicates.txt` row 268, `.github/dependabot.yml` (`/frontend/ffmpeg-wasm-build`) |
| `backend/Dockerfile.lite` | n/a | **DELETE** when the targets land (list 2) | CTR-3 | 40 files (`rg -l 'Dockerfile\.lite'`). The C12 contract rows: `scripts/lib/component-builds.sh`, `scripts/lib/prod-images.sh`, `scripts/release/40-build.sh`, `scripts/security-scan.sh`, `scripts/tests/test-publish-platforms.sh`, `scripts/release-tests/test-lite-mode.sh`, 15 tests under `backend/tests/unit/`, `backend/app/core/constants.py` (comment) |

The hadolint hook pattern `files: Dockerfile.*` matches every new name. No change is needed.

## 7. Binaries an image takes from another image or a download

| Image | Binary | Version | Language | Source | Checked |
|---|---|---|---|---|---|
| backend (cuda) | `deno` | 2.9.8 | Rust (V8: C++) | `COPY --from=denoland/deno:bin-2.9.8` | **No**: tag only (CTR-3 pins by digest) |
| backend, lite, engine | FFmpeg + libav* | 9.1 | C | `ffmpeg.org` release tarball via `backend/docker/ffmpeg.sh` | Yes: sha256 + OpenPGP signature against a pinned key fingerprint |
| backend, lite, engine | nv-codec-headers | 13.0.19.1 | C headers | GitHub release tarball | Yes: sha256, and the tree compared with the tag |
| backend, lite | Noto fonts | Debian `fonts-noto-core`, `fonts-noto-cjk` | data | apt in the `fonts` stage | Yes: `third_party/fonts/SHA256SUMS` |
| backend, lite, test | Python wheels (numpy, grpcio, lxml, cryptography, ...) | `==` pins | C, C++, Rust | PyPI | **Partly**: versions pinned, no `--require-hashes` (DEP-2) |
| backend test | `docker` CLI + `cli-plugins/` (buildx, compose) | 29.9.3 | Go | `COPY --from=docker:29.9.3-cli@sha256:2357...` | Yes: digest |
| backend test | `node`, `npm` | node 26 | C++ / JS | `COPY --from=node:26-trixie-slim@sha256:0266...` | Yes: digest |
| engine (cuda legs) | `libcublas.so.13`, `libcublasLt.so.13` | 13.10.0.20 | closed (CUDA/C) | PyPI wheel `nvidia_cublas` (x86_64 only, used only by the `runtime` target) | Yes: sha256 `CUBLAS_WHEEL_SHA256` |
| engine | `ot-engine` | workspace | Rust | built in `rust:1.97.1-slim-trixie@sha256:8e8c...` | Yes: base by digest, `cargo fetch --locked` (Cargo.lock checksums). Patched crates via bind contexts are compared against the committed lock |
| kernel builder | `rustup-init` | latest | Rust | `curl https://sh.rustup.rs \| sh` | **No** (CTR-3: download a pinned `rustup-init` version and check its sha256) |
| kernel builder | Rust toolchains | 1.97.1, 1.99.1 | Rust | rustup channel | Yes: rustup verifies the channel manifest's hashes |
| kernel builder | `cargo-oxide` | rev `32b93c104dc6e6445a9884f8e16f4862f2da951f` | Rust | `cargo install --git --rev --locked` | Yes: full commit |
| kernel builder | LLVM/clang 21 | `1:21.1.8~++20251221032922+2078da43e25a-1~exp1~20251221153059.70` | C++ | `apt.llvm.org` | **Partly**: exact version, signed repo. The key is fetched over HTTPS with no fingerprint check (CTR-3: check the fingerprint) |
| kernel builder | `ptxas` | 13.0.88 | closed | in the CUDA base | Yes: base by digest, and the version is asserted |
| frontend | `ffmpeg-core.wasm` / `.js` | FFmpeg `n5.1.4` | C to WebAssembly | `ADD https://github.com/FFmpeg/FFmpeg.git#$FFMPEG_VERSION` | **No**: a tag, no `--checksum`. Tag commit `4729204c17f756e186d622060088371d10b34f7e` (annotated tag object `80e7806b...`, from `git ls-remote`) |
| frontend | emcc toolchain | emsdk 6.0.13 | C++ / Python | `FROM emscripten/emsdk:6.0.13` | **No**: tag only |
| frontend | Poppins `.woff2` fonts | `v21` URLs | data | `fonts.gstatic.com`, fetched by `scripts/download-fonts.js` (the npm `prebuild` hook, run by `npm run build` in the image) | **No** sha256 (CTR-3: vendor them with a `SHA256SUMS` like the backend fonts, or check a sha256 per URL; the script is outside CTR-3's Owns, so the coordinator assigns it) |
| frontend, docs | npm packages | `package-lock.json` | JS | npm registry, `npm ci --ignore-scripts` | Yes: lock `integrity` sha512 |
| frontend dev | `su-exec` | Alpine repo | C | `apk add` | Signed repo, version not pinned (list 3, `DL3018`) |
| keycloak test | Keycloak | 26.7.3 | Java | `FROM quay.io/keycloak/keycloak:26.7.3` | **No**: tag only |
| scan stage (host) | `trivy`, `grype`, `syft` | latest | Go | `curl https://raw.githubusercontent.com/<org>/<tool>/main/... \| sh` in `scripts/security-scan.sh` (`install_trivy`, `install_grype`, `install_syft`) | **No**: an installer from a moving branch, no version, no checksum (DEP-6: pin each version and check its sha256 or cosign signature, or run each tool's image by digest) |

## 8. Pin table for CTR-3

"Ships" means it reaches an install: the release manifest, the base or a shipped overlay, or the
offline package. "Local digest" is `RepoDigests` from `docker image inspect` on this host. It is
**not proof of an index**. Pending wave run for every row: `docker buildx imagetools inspect
<ref> --format '{{json .Manifest}}'` must show an image index that lists every platform
`list-platforms` names for the images built from it.

### 8a. Dockerfiles

| File:line | Reference today | Ships | Local digest |
|---|---|---|---|
| `frontend/Dockerfile.prod:1`, `ffmpeg-wasm-build/Dockerfile:1` | `# syntax=docker/dockerfile-upstream:master-labs` | build frontend for a shipped image | not present. **Unreleased master branch of the Dockerfile frontend** (code BuildKit runs). Fix: a released `docker/dockerfile:1.<n>@sha256:...` that supports `ADD --checksum` for Git (the minimum version is in the `ADD` reference) |
| `engine/docker/Dockerfile:1`, `Dockerfile.kernel-builder:1` | `# syntax=docker/dockerfile:1` | build frontend | not present; floating major, pin by digest |
| `backend/Dockerfile.prod:18` | `denoland/deno:bin-2.9.8` | yes (binary) | not present |
| `backend/Dockerfile.prod:27,39,91,110`; `.lite:15,27,67,86`; `.test:61` | `python:3.13-slim-trixie` | yes | `python@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7` |
| `backend/Dockerfile.test:111` | `docker:29.9.3-cli@sha256:2357639a...` | no (test) | pinned |
| `backend/Dockerfile.test:115` | `node:26-trixie-slim@sha256:0266f6c9...` | no (test) | pinned |
| `docs-site/Dockerfile:16`; `frontend/Dockerfile.prod:52`; `frontend/Dockerfile.dev:1` | `node:26-alpine` | build only (prod), dev | not present |
| `docs-site/Dockerfile:58`; `frontend/Dockerfile.prod:89` | `nginx:1.31.10-alpine3.24` | yes | `nginx@sha256:7fc0fb4af7bf006aeb31aea88069976060f8f0a0a86b667126742cc17f4e31ae` (must equal the proxy overlay's, `test_compose_image_pins_watched.py`) |
| `frontend/Dockerfile.prod:9`; `ffmpeg-wasm-build/Dockerfile:13` | `emscripten/emsdk:6.0.13` | build only | not present. Pending wave run: is it an index with arm64? With `--platform=$BUILDPLATFORM` (list 2) only the build host's platform is needed |
| `frontend/Dockerfile.prod:24`; `ffmpeg-wasm-build/Dockerfile:32` | `ADD https://github.com/FFmpeg/FFmpeg.git#$FFMPEG_VERSION` (`n5.1.4`) | build only | `ADD --checksum=4729204c17f756e186d622060088371d10b34f7e ...#n5.1.4` keeps the tag readable |
| `docker/keycloak/Dockerfile:25,37` | `quay.io/keycloak/keycloak:26.7.3` | no (test) | not present |
| `engine/docker/Dockerfile:30,66,172` | `debian:trixie-slim@sha256:8aa5a7bf...` | yes | pinned; pending wave run: index with arm64 (`engine-lite` is amd64+arm64) |
| `engine/docker/Dockerfile:92` | `rust:1.97.1-slim-trixie@sha256:8e8cf8f7...` | build only | pinned; same index check |
| `engine/docker/Dockerfile.kernel-builder:27` | `nvidia/cuda:13.0.1-devel-ubuntu24.04@sha256:7d2f6a8c...` | no (dev tool) | pinned |

### 8b. Compose (`image:` lines; 23 third-party, 10 pinned)

| File:line | Reference today | Ships | Local digest |
|---|---|---|---|
| `docker-compose.yml:12` | `postgres:17.12-alpine` | **yes** | `postgres@sha256:cc4e2396139bef278ab10859a6c70354cdf388d845381a01ca0aadce12f104c0` |
| `docker-compose.yml:230` | `redis:8.2.11-alpine3.22` | **yes** | `redis@sha256:da23c2478319ceb4903857d77a2fd7aa5137d9e9d4c8165dafbacedac6403e95` |
| `docker-compose.yml:262` | `opensearchproject/opensearch:3.10.1` | **yes** | `opensearchproject/opensearch@sha256:02358b2be62b268a404a54581184d027ac0dfa8f875be15fe4c4fa3f8884f464` |
| `docker-compose.nginx.yml:48` | `nginx:1.31.10-alpine3.24` | **yes** | as 8a |
| `docker-compose.authentik.yml:35` | `docker.io/library/postgres:16-alpine` | no | 3 local digests (`0cefaabd...`, `deb28ee4...`, `f4610795...`); a major behind the stack's 17 |
| `docker-compose.authentik.yml:52` | `docker.io/library/redis:8.10.3-alpine` | no | not present; a different Redis line from the stack's 8.2 |
| `docker-compose.authentik.yml:65,106` | `ghcr.io/goauthentik/server:2024.10` | no | not present; two years old (CTR-3 bumps it when pinning; the identity-provider tests are pending wave run) |
| `docker-compose.monitoring.yml:94` | `grafana/grafana:12.4.4` | no | `grafana/grafana@sha256:378f94b054e5384cd74322cbf7542cff6a43e068e4011f81ea5e75323247df02` |
| `docker-compose.ldap-test.yml:33` | `lldap/lldap:v0.6.3` | no | `lldap/lldap@sha256:2a8454b668c1aba7157e832eab0e242e1e7eb5fb7591d7e7774ba05286511ca8` |
| `docker-compose.llm-test.yml:133` | `ollama/ollama:${LLM_TEST_OLLAMA_TAG:-0.40.13}` | no | not present. The digest must go in the default, and an override of the tag drops it. CTR-3's test decides the rule for a variable tag |
| `docker-compose.llm-test.yml:76` | `vllm/vllm-openai:${LLM_TEST_VLLM_TAG:-gemma4-cu130}` | no | `vllm/vllm-openai@sha256:0d152595cd940ea1e0890fa190a37b7a86e3f7f0f5048ac3e2e4c14529fea833`; `gemma4-cu130` is a moving model tag, not a version |
| `docker-compose.keycloak.yml:104` | `smallstep/step-ca:0.30.2` | no | not present |
| `docker-compose.mock-asr.yml:45`, `docker-compose.mock-llm.yml:36` | `python:3.12-slim` | no | `python@sha256:4840d514...`. `scripts/live_goldens/run_diart_container.sh:17` pins the same tag at another digest (`5b5fe805...`) |
| `docker-compose.yml:65,130` | `docker.io/pgsty/silo:RELEASE.2026-10-26T00-00-00Z@sha256:7bb2aff6...` | yes | pinned |
| `docker-compose.embeddings.yml:52`; `embeddings-gpu-{a,b,c}.yml:23` | TEI `cpu-1.10.1@...`, `86-1.10.1@...` | no | pinned |
| `docker-compose.smb-test.yml:18` | `dperson/samba@sha256:66088b78...` | no | pinned (no tag: CTR-3 adds the readable tag) |
| `docker-compose.monitoring.yml:37,56,77,140,153,165` | prometheus, alertmanager, node-exporter, postgres-exporter, redis_exporter, cadvisor (all `@sha256`) | no | pinned |

`docker-compose.offline.yml` names only first-party images. `scripts/build-offline-package.sh`
copies the third-party references from `docker-compose.yml` at package time, so it follows the
base pins. `scripts/uninstall-offline-package.sh:267-270` repeats four references in its prompt
text. CTR-3 derives them from the compose file. That script is outside CTR-3's Owns line, so the
coordinator assigns it.

### 8c. Scripts that run an image by name, and CI

| File:line | Reference today | Ships |
|---|---|---|
| `opentranscribe.sh:316` | `busybox:latest` (chown the model cache) | **yes** |
| `opentranscribe.sh:944` | `alpine:3` (chown `pipeline_scratch`) | **yes** |
| `scripts/common.sh:325,385,391` | `busybox:latest` (model cache; scratch probe and chown) | **yes** |
| `scripts/fix-model-permissions.sh:118` | `busybox:latest` | **yes** (manifest). Outside CTR-3's Owns line: the coordinator adds it |
| `opentr.sh:820,1685` | `busybox:latest` | no (dev) |
| `scripts/lib/fresh-synonyms.sh:72` | `busybox:latest` | no (dev) |
| `scripts/fix-shared-volume-perms.sh:29` | `alpine:3` (with `--platform`) | no |
| `scripts/release-tests/test-upgrade.sh:786` | `busybox:latest` | no |
| `scripts/release-tests/lib/guardrails.sh:753` | `alpine:3.20` (`GR_PROBE_IMAGE`) | no |
| `scripts/test-frontend-dev-nonroot.sh:44` | `alpine:3` | no |
| `scripts/setup-remote-builder.sh:221` | `alpine:latest` | no |
| `scripts/lib/scan-dockle.sh:49` | `goodwithtech/dockle:latest` (local copy built 2025-01-06) | no (release scan) |
| `scripts/zap-baseline.sh:30` | `ghcr.io/zaproxy/zaproxy:stable` (moving) | no |
| `scripts/lib/throwaway-pg.sh:25`, `scripts/release-tests/selftest-rollback-fault-injection.sh:65` | `postgres:17.12-alpine` | no; same reference as the base |
| `scripts/check-prometheus-rules.sh` | reads the pinned prometheus and alertmanager from the monitoring overlay | no; already pinned |
| `scripts/nemo-parity-refs.sh:53`, `scripts/live_goldens/run_diart_container.sh:17` | `ghcr.io/astral-sh/uv:...@sha256`, `python:3.12-slim@sha256` | no; pinned |
| `.pre-commit-config.yaml:283` | `hadolint/hadolint:v2.14.0` (local `@sha256:27086352fd5e1907ea2b934eb1023f217c5ae087992eb59fde121dce9c9ff21e`) | no. CTR-3 hands the coordinator the line with a digest. Bump to the host's 2.16.x only after the `DL3025`/`DL3066` fixes in list 3 |
| `.github/workflows/pre-commit.yml:370,556,687` | `postgres:17.12-alpine` (services) | no; `test_workflows_pinned.py` ties it to the base |
| `.github/workflows/release-validate.yml:195` | `postgres:16` | no. **A major behind the stack's 17.12**: the release validation tests against the wrong server (CTR-3 sets the base's reference and adds the file to `test_workflows_pinned.py`; outside CTR-3's Owns line, so the coordinator assigns it) |

**`busybox` and `alpine` in shipped scripts: yes, the command can run in an image the install
already has.** Every stack pulls the Redis image of `docker-compose.yml`
(`redis:8.2.11-alpine3.22`), and the offline package loads it. It is Alpine with BusyBox
`sh`, `chown`, `chmod`, `stat`, `find` and `mkdir`, which is everything the four call sites run.
Fix: run them as
`docker run --rm --entrypoint sh --user 0:0 -v ...:/x "$OT_HELPER_IMAGE" -c '...'`.
`OT_HELPER_IMAGE` is defined once in `scripts/common.sh` (shipped and sourced by both managers),
and a test keeps it equal to the base's `redis` line, like the nginx rule in
`test_compose_image_pins_watched.py`. This empties `IMAGE_EXEMPTIONS` in
`backend/tests/unit/tooling/test_install_closure.py`. The dev scripts (`opentr.sh`,
`fresh-synonyms.sh`, `test-upgrade.sh`) use the same constant. **Owner: CTR-3.**

## 9. Scan findings CTR-3 removes before DEP-6 turns the gate on

**The newest committed scan is old.** `security-reports/*.txt` (commit `5f5d4f458`, 2026-10-29)
scanned the **v0.6.0** images: backend and lite (Debian 13.7), frontend and docs. No engine image
was ever scanned into the tree. Since then the backend dropped its Python ML stack and Debian's
FFmpeg (v0.8.0). The release scan stage writes to `.release/`, never to `security-reports/`, so
this directory only goes stale. Pending wave run on the merged tree: the scan stage of
`./scripts/release.sh run <candidate>` (`scripts/release/50-scan.sh`, `SCAN_SOURCE=local`). It
covers every component of `list-platforms` (backend, lite, frontend, docs, 6 engine legs).
CTR-3 re-derives this table from that run. The rows below are the v0.6.0 baseline.

### 9a. HIGH and CRITICAL by package (Trivy, v0.6.0)

Totals: backend-amd64 1 CRITICAL / 221 HIGH; lite-amd64 and lite-arm64 1 / 214 each; frontend
and docs 0 / 0. No finding had a Debian fix ("affected", "fix_deferred" or "will_not_fix").

| Packages | CVEs (backend / lite) | Status | Where it came from | Change that removes it |
|---|---|---|---|---|
| `ffmpeg`, `libavcodec61`, `libavdevice61`, `libavfilter10`, `libavformat61`, `libavutil59`, `libpostproc58`, `libswresample5`, `libswscale8` | 16 each, 144 / 144 | fix_deferred | Debian FFmpeg 7.1.5 | **Done in v0.8.0**: FFmpeg 9.1 from source (`ffmpeg.sh`), and `ot-ffmpeg verify` fails on any Debian `libav*`. Confirm 0 on the rescan |
| `libcjson1` | 5 / 5 | affected | Debian FFmpeg's dependency chain | Same change; confirm 0 |
| `libx11-6`, `libx11-data`, `libx11-xcb1`, `libxrender1` | 4 / 4 | affected | Debian FFmpeg (`libavdevice`) chain | Same change; confirm 0 |
| `libtiff6` | 2 / 2 | affected, will_not_fix | Debian FFmpeg chain (the Dockerfile comment names it) | Same change. If it stays, find the dependent package with `apt-cache rdepends --installed libtiff6` in the image |
| `libxml2` | 1 CRITICAL + 7 / same | affected | Debian FFmpeg chain (named in the `ffmpeg-build` comment) | Same change; confirm 0 |
| `libsndfile1` | 1 / 1 | affected | **installed explicitly** in the runtime stage of both files | **Remove it.** No requirement uses it (no `soundfile`). Before deleting, show that no `.so` in the image needs it (`ldd` over `/home/appuser/.local` and `/opt/ffmpeg`). Also check `libgomp1`, which is installed beside it with no consumer found (numpy wheels bundle their own OpenBLAS) |
| `gnupg`, `gpg`, `gpg-agent`, `gpgconf`, `gpgsm`, `dirmngr`, `gnupg-l10n` | 7 / 0 | affected | `gnupg` in backend prod (encrypted backups, issue #604) | Install `gpg gpg-agent` instead of the `gnupg` metapackage. That drops `dirmngr`, `gpgsm` and `gnupg-l10n`. The rest go on DEP-6's allowlist with reason and expiry until Debian ships a fix |
| `perl`, `perl-modules-5.40`, `libperl5.40`, `perl-base` | 4 / 4 | fix_deferred | `postgresql-client` (pg_wrapper is Perl); `perl-base` is Essential | Keep: `pg_dump` is needed. Allowlist with reason (DEP-6) |
| `util-linux`, `bsdutils`, `libblkid1`, `libmount1`, `libsmartcols1`, `libuuid1`, `liblastlog2-2`, `login`, `mount` | 4 each, 36 / 36 | affected | base image (Essential) | No package change. The base digest bump plus `APT_SECURITY_REFRESH` picks up the Debian fix. Allowlist with expiry until then (DEP-6) |
| `libncursesw6`, `libtinfo6`, `ncurses-base`, `libsystemd0`, `libudev1`, `libacl1` | 1 each | affected | base image (bash, apt) | As above |
| `curl`, `libcurl4t64` | 2 / 2 | affected | not installed by our runtime stage in v0.6.0 either (`test_backend_image_probes_use_no_curl.py`) | Find who pulls it on the rescan (`apt-cache rdepends --installed`). If nothing needs it, `apt-get purge` it in the runtime stage |

Dockle (v0.6.0): `DKL-DI-0005` FATAL comes from the Python base's own layer and is ignored in
`scan-dockle.sh`. `CIS-DI-0008` (info) lists setuid and setgid binaries in the runtime image
(`su`, `mount`, `umount`, `passwd`, `chsh`, `chfn`, `gpasswd`, `newgrp`, `expiry`, `chage`,
`unix_chkpwd`). CTR-3 strips them in the runtime stage
(`find / -xdev -perm /6000 -type f -exec chmod a-s {} +`). A non-root container has no use for them.

### 9b. Drift found on the way (bugs; each gets a failing test first)

| # | Finding | Evidence | Fix | Owner |
|---|---|---|---|---|
| 1 | The lite image reserves neither `/app/data` nor `/var/log/opentranscribe`. The base compose mounts `app_data` and `audit_fallback_logs` there (`docker-compose.yml` 435, 440, 746, 747), so on a lite install both volumes are created root-owned. The GDPR erasure journal (#870) and the audit fallback log (#877) then fail with `EACCES` | `test_backend_named_volume_ownership.py` checks only `_PIPELINE_SCRATCH_PREFIXES = ("/scratch/", "/tmp/")`, so it cannot fail on this. With the prefix widened to `/`, `Dockerfile.lite` alone is missing `/app/data` and `/var/log/opentranscribe` | Widen the test to every named volume a backend-image service mounts read-write (red on lite), then reserve the two paths (green). The single-file targets of list 2 remove the class | CTR-3 |
| 2 | Lite has no `gnupg` and no `postgresql-client`, so the scheduled or encrypted backup cannot run `pg_dump` or `gpg` on lite | runtime `apt-get install` lines, list 2 | Shared `runtime-base` (list 2), plus a test that every binary `backup_service` shells out to is installed in each runtime target | CTR-3 |
| 3 | `requirements-lite.txt` lacks `python-json-logger` (imported by `app/core/logging_config.py:112` when `LOG_FORMAT=json`, so lite crashes at start with that setting), `msal` (email watch source), `smbprotocol` and `watchdog` (watch sources), `global-gender-predictor` and `yt-dlp[default]` extras | `rg` of the two files, list 2 | One pin set with a lite extra, or a test that every top-level import of `app/` resolves in each set | DEP-2 |
| 4 | Lite carries no `deno`, which yt-dlp needs for YouTube PO tokens (`app/services/media_download_formats.py`) | list 2 | Decide in the targets of list 2: deno in `runtime-base`, or URL import disabled on lite with a clear error | CTR-3 |
| 5 | The comment heading `Dockerfile.lite` says it "differs from Dockerfile.prod only by deployment mode and the requirements-lite.txt pin set" | items 1 to 4 | Goes away with the single file | CTR-3 |
| 6 | `engine/docker/Dockerfile` (comment above `/var/lib/ot-engine/spool`) names `docker-compose.engine.yml`, which no longer exists. The backend Dockerfiles tell existing installs to run `scripts/fix-shared-volume-perms.sh`, which the release manifest does not ship (the installed manager repairs the volume itself, `opentranscribe.sh` 944) | `git ls-files`, `release-manifest.txt` | Correct both comments | CTR-3 |
| 7 | `.github/workflows/security-scan.yml` builds and scans only backend and frontend (not lite, docs or the 6 engine legs) | the workflow's `file:` lines | Drive it from `list-platforms` | DEP-6 |
| 8 | The WebAssembly and Keycloak build contexts have no ignore file. `frontend/ffmpeg-wasm-build/` holds `dist/` and `test/node_modules/`, which reach the context | `git ls-files` | WASM: the context goes away (list 2). Keycloak: add `.dockerignore`. The engine's allowlist ignore file needs `**/.env*` because `!engine/` re-includes any `.env` under `engine/` | CTR-3 |

## What is pending the wave run

- Every digest in list 8, and the index and platform check, with `docker buildx imagetools inspect`.
- The hadolint recount under the hook's 2.14.0 (list 3).
- The Keycloak base user (list 4).
- The full scan on the merged tree (list 9a), including the 6 engine legs, which have never been scanned into the tree.
