# 11 Containers

- Status: in progress. Phase 1 done: CTR-1 (`inventory/containers.md`), verified by XL-3
- Requirements: R1, R4, R12, R13, R14, R15, R16 ([list](00-requirements.md))
- Depends on: 03, 04
- Work items: CTR-1, CTR-3, CTR-4 (the renames are ROOT-3 in plan 04)

Tracked in this file only. Decisions: [D8, D2](00-structural-decisions.md). Contract:
[C12](README.md#upgrade-and-compatibility). Applies the maintainers' Docker standards.

Sources: the Docker build docs on Dockerfiles, build contexts, multi-stage builds and Bake
(<https://docs.docker.com/build/concepts/dockerfile/>, <https://docs.docker.com/build/concepts/context/>,
<https://docs.docker.com/build/building/multi-stage/>, <https://docs.docker.com/build/bake/>); Docker
build best practices, "Pin base image versions"
(<https://docs.docker.com/build/building/best-practices/#pin-base-image-versions>); `ADD` with a
checksum and with a Git reference (<https://docs.docker.com/reference/dockerfile/#add>); Docker build
checks (<https://docs.docker.com/reference/build-checks/>); OpenSSF Scorecard, Pinned-Dependencies
(<https://github.com/ossf/scorecard/blob/main/docs/checks.md>); hadolint
(<https://github.com/hadolint/hadolint>).

**Paths.** Paths are written as they are at commit 874949b7d. CTR-3 and CTR-4 run in phase 4,
after the phase-2 moves, so they first resolve each path through the move ledger
(`inventory/move-map*.tsv`, `old path` to `new path`). The homes D8 and D4 fix are given in brackets. New unit tests go in
`backend/tests/unit/tooling/` (L4).

## Goal

One rule for where a Dockerfile lives and what it is called, and every image built to the same
standard. Compose file layout is plan 04; this plan owns the Dockerfiles, the build contexts, the
digest pins and the build script.

## Measured

| File | Lines | Stages | `USER` line | External bases pinned by digest |
|---|---|---|---|---|
| `backend/Dockerfile.prod` | 334 | 5 | yes | no |
| `backend/Dockerfile.lite` | 259 | 4 | yes | no |
| `backend/Dockerfile.test` | 174 | 5 | yes | 2 of 3 |
| `frontend/Dockerfile.prod` | 156 | 6 | yes | no |
| `frontend/Dockerfile.dev` | 43 | 1 | no, on purpose: the entry point repairs volume ownership, then drops root | no |
| `frontend/ffmpeg-wasm-build/Dockerfile` | 103 | 5 | no (builder; the last stage exports files) | no |
| `engine/docker/Dockerfile` | 250 | 12 | yes | yes |
| `engine/docker/Dockerfile.kernel-builder` | 103 | 1 | yes | yes |
| `docs-site/Dockerfile` | 119 | 2 | yes | no |
| `docker/keycloak/Dockerfile` | 42 | 2 | no; the upstream base already runs as a non-root user | no |

- 10 Dockerfiles in 6 directories; two naming styles. 5 ignore files; the Keycloak and the
  WebAssembly build contexts have none.
- The backend production and lite files share 89 of about 100 distinct instruction lines. The
  first four stages of `frontend/Dockerfile.prod` repeat `frontend/ffmpeg-wasm-build/Dockerfile`.
- 11 distinct external base images; 5 pinned by digest. The Python base appears 9 times, unpinned.
- Two Dockerfiles fetch source with `ADD <git URL>#<tag>`: a tag, not a commit.
- Binaries copied from another image: `deno` into the backend image; the Docker CLI, its plugins
  and Node into the test image. Downloads in the engine and backend files are checked against a
  recorded sha256.
- **Third-party images in compose files: 23 distinct, 10 pinned by digest, 13 by tag only.** Four
  of the 13 ship to installs: `postgres`, `redis` and the search image in the base file, and
  `nginx` in the proxy overlay. The others: Grafana, the Authentik set (3), step-ca, lldap, the
  two LLM test servers and the Python image of the two mocks.
- **Images that scripts run by name:** `busybox:latest` (the installed manager, `opentr.sh`,
  `scripts/common.sh`) and `alpine:3` (the installed manager), both as root over user data;
  `goodwithtech/dockle:latest` in the scan stage; `hadolint/hadolint:v2.14.0` as the lint hook,
  by tag.
- `hadolint` runs, with 4 rules ignored repo-wide (`DL3008`, `DL3015`, `DL3018`, `DL3059`) and
  one inline ignore. Image scans (Trivy, Grype, Dockle) run in the release scan stage.
- `scripts/docker-build-push.sh` is 1,266 lines and in the file-size baseline. It already sources
  eight libraries from `scripts/lib/`. The platform table is `scripts/lib/component-platforms.sh`:
  10 components (backend, lite, frontend, docs, and six engine images from one Dockerfile);
  `list-platforms` prints it.
- The root `CLAUDE.md` says the docs image is built from a `Dockerfile.prod`; the file is
  `docs-site/Dockerfile` until ROOT-3 renames it.

**Tests that already guard images.** CTR-3 extends these and adds no second check for the same
rule.

| Test (all under `backend/tests/unit/`) | Rule it holds |
|---|---|
| `test_compose_third_party_images_pinned.py` | No floating tag on a third-party compose image; first-party and local images exempt as a class |
| `test_compose_image_pins_watched.py` | The proxy overlay's `nginx` is the same reference as the frontend and docs bases; Dependabot watches compose files |
| `test_object_store_image_pin.py` | The object store is pinned by digest |
| `test_image_hygiene.py`, `test_dockerignore_excludes_dev_venvs.py` | Ignore files keep build-host leftovers out of images |
| `test_image_security_patching.py` | Every production image applies OS security updates, and the build cache cannot freeze that layer |
| `test_frontend_dev_dockerfile_non_root.py` | The dev frontend image drops root through its entry point |
| `test_backend_image_probes_use_no_curl.py` | Health checks use what the image ships |
| `test_docker_build_cache_efficiency.py`, `test_frontend_docker_build_efficiency.py` | Cache mounts and layer order |
| `test_keycloak_image_tag_tracks_dockerfile.py` | The test identity-provider image is rebuilt when its context changes |

## How each standard is checked

| Standard | Check |
|---|---|
| Multi-stage, slim bases | CTR-3's test; review |
| Pinned versions | A digest on every external `FROM`, `COPY --from=<image>` and `RUN --mount=from=<image>` (new test); on every third-party compose image (`test_compose_third_party_images_pinned.py`, tightened); on every image a script or hook runs by name (new test) |
| Fetched source is pinned | `ADD` of a URL carries `--checksum`; `ADD` of a Git URL names a full commit (new test) |
| Non-root user | The last stage of a runtime image sets a non-root `USER` (new test), with a written exemption per file; Dockle in the scan stage |
| No `.env` in images; ignore files | Every build context has an ignore file that excludes `.git`, `.env*` and dependency folders (new test, beside `test_image_hygiene.py`) |
| Lint | `hadolint` hook |
| Scan before publishing | The release scan stage (exists); the gate level is DEP-6 (plan 03) |
| Nothing unused in a Dockerfile | Every named stage is used, every `ARG` is read (new test); `docker build --check` in the image tier |
| What a container runs is in its image | The files a command, entry point or health check runs are copied in (new test) |
| Multi-arch | Each pinned digest is an image index that holds every platform `list-platforms` names for the images built from it. The multi-arch build in the image tier is the proof: a single-platform digest fails it |

## Work items

### CTR-1 Audit (R1)

Phase 1, read-only.

- **Owns:** `docs/design/repo-hardening/inventory/containers.md`.
- **Steps:**
  1. Read the Docker docs on multi-stage builds, build contexts, `ADD` and Bake. Cite the pages.
  2. Backend production against lite, stage by stage: are the 89 shared lines whole stages?
     **Decides D8 item 4:** if at least three whole stages are equal, one Dockerfile with
     `cuda` and `lite` targets; otherwise the two files stay. Do the same for the four
     WebAssembly stages the frontend file repeats: name the one file that keeps them.
  3. For each of the 4 ignored hadolint rules: how many findings it hides (run
     `hadolint --no-fail --config <(printf 'ignored: []\n') <file>` on each file and count by
     rule; hadolint rejects `--config /dev/null` as an empty YAML stream), and the verdict:
     fix and enable, or keep ignored with the reason to write beside it. `DL3008` and `DL3018`
     (pin package versions) conflict with the security-update layer that
     `test_image_security_patching.py` requires; say so if that is the reason.
  4. For each image whose last stage has no `USER` line: runtime image (fix) or builder only
     (exempt), and for the two "on purpose" rows above, the exemption text.
  5. `docker-build-push.sh`: list its concerns with the functions in each, in the order they
     will move. **Decides how it is split, not whether:** the file leaves the file-size baseline
     either way (R15). Adopt Bake only if it removes a table the script keeps by hand and
     `list-platforms` can still be answered from one place; otherwise split into modules.
  6. Every consumer of each Dockerfile path (compose, scripts, CI, docs, tests) for the ledger.
  7. Every binary an image takes from another image or a download: what it is, its version, the
     language it is built in, and whether it is checked (digest or sha256). DEP-6 uses the list
     when a scan finding sits in such a binary.
  8. The pin table CTR-3 applies: every external image reference in a Dockerfile, a compose
     file, a script (`docker run <image>`) and the hook config, with file, the reference today,
     and whether it ships to installs. For `busybox` and `alpine` in the shipped scripts: can
     the command run in an image the install already has? If yes, that is the fix.
  9. From the last scan reports under `security-reports/`: each high and critical finding per
     image, and the Dockerfile change that removes it (base bump, package, rebuilt binary), so
     CTR-3 makes those changes before DEP-6 turns the gate on.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** the D8 rows of the move ledger are complete; steps 2 to 5 each end in one answer;
  the tables of steps 7 to 9 have no empty cell.

### Names and places

The four outliers of D8 move in phase 2 as part of ROOT-3 ([plan 04](04-repo-root-scripts-and-config.md)),
with their ignore files, the `dockerfile:` lines that name them, the hadolint pattern and the
Dependabot `directory:` entries. The engine's build context stays the repo root. Image names and
tags do not change (C12). ROOT-3 creates `test_dockerfile_rules.py` with the path rule only, so
its guard exists in phase 2; CTR-3 adds every other rule to that file.

### CTR-3 One standard for every image (R1, R12, R13)

Phase 4. First in the phase: FP-2, FP-4, K8S-2 and DEP-6 start after it has merged (the golden
compose output, the CLIs, the chart's image references and the scan all follow its pins).

- **Owns:** every Dockerfile and ignore file (content); `.hadolint.yaml`;
  `backend/tests/unit/tooling/test_dockerfile_rules.py` (ROOT-3 made it) and the image tests
  listed above; the `image:` lines of every compose file (nothing else in them); the image names
  in `docker run` lines of `opentranscribe.sh`, `opentr.sh` and `scripts/common.sh`; the bump
  procedure section of `docs-site/docs/developer-guide/releasing.md`; the exemption table of
  `test_install_closure.py` (UPG-1 listed `busybox:latest` and `alpine:3` there; CTR-3 pins
  them and empties it); the shell files an image runs that XL-1 assigned to it (`frontend/` 6,
  `backend/` 2: helper and suppression fixes); `scripts/fix-model-permissions.sh` (its
  `busybox` line); `scripts/uninstall-offline-package.sh` (its hand-typed image list, read
  from the compose files instead); `scripts/lib/prod-images.sh` (the backend targets);
  `frontend/scripts/download-fonts.js` (fonts fetched with no checksum: add one per file);
  `.github/workflows/release-validate.yml` (`postgres:16`, a major behind the stack's 17.12:
  the base's reference) and `backend/tests/unit/test_workflows_pinned.py` (add that file);
  `.dockleignore` (read by nothing: delete it once SH-1 has moved its reasons beside the flags
  in `scripts/lib/scan-dockle.sh`). It hands the coordinator one line for the hook config: the
  hadolint image with its digest.
- **Steps:**
  1. **Tests first.** Add each rule of "How each standard is checked" marked new to
     `test_dockerfile_rules.py`, and tighten `is_pinned` in
     `test_compose_third_party_images_pinned.py` to require a digest. Run them and keep the
     failing output for the commit message: every unpinned reference in CTR-1's table must be
     in it. The test finds a stage by its name, never by its position.
  2. **Pin.** Write every external reference as `image:tag@sha256:...`, so the tag stays
     readable and Dependabot still updates it. Get each digest with
     `docker buildx imagetools inspect <image:tag>`, which reads the registry and builds
     nothing; it must be the digest of the index, not of one platform. Every `FROM` of the same
     image in one file carries the same digest. The proxy overlay's `nginx` and the frontend and
     docs bases change in one commit: a test requires them equal.
  3. **Fetched source.** Each `ADD` of a Git URL names the full commit of today's tag, with the
     tag in a comment. Each `ADD` of a URL gains `--checksum`.
  4. **Users.** Give a runtime image without one a non-root `USER` in its last stage (the
     Keycloak test image: the upstream uid, stated explicitly). Write the exemption reason, as
     a comment the test reads, in the dev frontend file and the WebAssembly builder.
  5. **Scripts and the hook.** `busybox` and `alpine` in shipped and dev scripts run in the
     stack's Redis image, which every install already has: define `OT_HELPER_IMAGE` once in
     `scripts/common.sh`, run each call as `docker run --rm --entrypoint sh --user 0:0 ...
     "$OT_HELPER_IMAGE" -c '...'`, and add a test that keeps the constant equal to the base
     file's `redis` line (as the nginx rule of `test_compose_image_pins_watched.py` does). This
     empties `IMAGE_EXEMPTIONS` in `test_install_closure.py`.
  6. Apply CTR-1's answers: the backend `cuda` and `lite` targets in one Dockerfile (D8 item
     4), the WebAssembly stages in `frontend/Dockerfile.prod` with its LGPL check and the
     `ffmpeg-wasm-export` target (D8 item 2), the scan-finding rows. hadolint: `DL3008` and
     `DL3018` stay ignored, each with its reason on the same line of `.hadolint.yaml` (a
     version pin conflicts with the security-update layer `test_image_security_patching.py`
     requires; the base is pinned by digest); `DL3015` and `DL3059` are fixed (two findings
     each) and enabled at `warning` in `override` (at `info` they would not gate). The two
     Dockerfiles that use `# syntax=docker/dockerfile-upstream:master-labs` (an unreleased
     frontend) take a released `docker/dockerfile:1.<n>@sha256:...` that supports
     `ADD --checksum` for Git.
  7. Add the two missing ignore files.
  8. Write the bump procedure: who bumps (Dependabot's docker and docker-compose entries), how
     to bump by hand, and the inspect command that proves a digest is an index.
- **Checks:** `scripts/safe-precommit.sh run --files <touched>` (runs `hadolint`); the image
  tests; `scripts/docker-build-push.sh list-platforms` output equal before and after;
  `scripts/validate-deployments.sh --json`; the golden compose test changes only by the
  digests. Builds, the multi-arch proof, scans and image sizes are pending the full test run.
- **Guard:** the tests of step 1, each seen failing first. Plants for the review: a `FROM`
  with no digest; a `COPY --from=<image>` with a tag only; an unused stage; a health check that
  runs a file the image does not copy.
- **Done:** every test passes with no exemption that lacks a reason; each of the 4 repo-wide
  hadolint ignores is removed or carries its reason; the Dockerfile part of the duplicates
  baseline is empty; image names and tags are unchanged (C12); sizes recorded before and after.
- **Stop and report if:** a pinned digest is not an index for an image built for two platforms;
  or a change is needed in a compose line other than `image:`.

### CTR-4 Split the build script (R2, R15)

Phase 4, in two sessions: the split beside CTR-3 (it owns no file CTR-3 owns), then the Bake
step after CTR-3 has merged.

- **Owns:** `scripts/docker-build-push.sh` [`scripts/build/docker-build-push.sh`], the libraries
  it sources (`builder-select.sh`, `build-identity.sh`, `component-platforms.sh`,
  `component-builds.sh`, `docker-build-push-usage.sh`), new modules beside them, the unit tests
  that read the script's text; in the second session also the new Bake file and
  `scripts/lib/prod-images.sh`.
- **Steps:**
  1. Capture, before any edit: `--help`, `list-platforms`, and the `DRY_RUN=true` output for
     each component in push mode and in local mode. `DRY_RUN` prints the build commands and
     builds nothing.
  2. Move the functions to modules by the concerns CTR-1 listed, one concern per commit, code
     moved verbatim. Point the tests that read the script's text at the module that now holds
     it, in the same commit.
  3. **Bake (CTR-1 chose it), second session, after CTR-3 has merged** (the backend targets
     exist then). A Bake file, `scripts/build/docker-bake.hcl`, replaces the three tables of
     `scripts/lib/component-platforms.sh` (`COMPONENT_PLATFORMS`, `ENGINE_FEATURES_FOR`,
     `ENGINE_TARGET_FOR`) and the per-component wiring of `component-builds.sh`; the six engine
     legs become one Bake `matrix`. `list-platforms` reads `docker buildx bake --print`, which
     needs no daemon, so the component table keeps one home. `scripts/lib/prod-images.sh`
     becomes `docker buildx bake --load <targets>` from the same file. Leg tags, index
     assembly, signing and scans stay in shell. If a job that calls `list-platforms` has no
     buildx plugin, the shell table stays the only home and Bake reads it.
- **Checks:** the captures of step 1 are byte-equal after every commit; `shellcheck`; `shfmt`;
  the build-script unit tests (`test_docker_build_push_help_needs_no_docker.py` and its
  siblings).
- **Guard:** `guard-file-size`: the entry leaves `file_size.txt`, which is then empty and joins
  the `ZERO` list.
- **Done:** no file of the build script is over the cap; the captures are equal; the component
  table still has one home.

## Depends on

Plan 04 (ROOT-2 creates `deploy/compose/dev/`; ROOT-3 renames the outliers). DEP-2 of plan 03
changes only install lines and runs before CTR-3. DEP-6 follows CTR-3.
