# 11 Containers

- Status: planned
- Requirements: R1, R4, R12, R13, R14, R15, R16 ([list](00-requirements.md))
- Depends on: 03, 04
- Work items: CTR-1, CTR-3 (the renames are ROOT-3 in plan 04)

Tracked in this file only. Decisions: [D8, D2](00-structural-decisions.md). Contract:
[C12](README.md#upgrade-and-compatibility). Applies the maintainers' Docker standards.

Sources: the Docker build docs on Dockerfiles, build contexts, multi-stage builds and Bake
(<https://docs.docker.com/build/concepts/dockerfile/>, <https://docs.docker.com/build/concepts/context/>,
<https://docs.docker.com/build/building/multi-stage/>, <https://docs.docker.com/build/bake/>); OpenSSF
Scorecard, Pinned-Dependencies (<https://github.com/ossf/scorecard/blob/main/docs/checks.md>); Docker,
"Pin base image versions" (<https://docs.docker.com/build/building/best-practices/#pin-base-image-versions>);
Docker build checks (<https://docs.docker.com/reference/build-checks/>).

## Goal

One rule for where a Dockerfile lives and what it is called, and every image built to the same
standard. Compose file layout is plan 04; this plan owns the Dockerfiles and build contexts.

## Measured

| File | Lines | Stages | Sets `USER` | External bases pinned by digest |
|---|---|---|---|---|
| `backend/Dockerfile.prod` | 334 | 5 | yes | no |
| `backend/Dockerfile.lite` | 259 | 4 | yes | no |
| `backend/Dockerfile.test` | 174 | 5 | yes | some |
| `frontend/Dockerfile.prod` | 156 | 6 | yes | no |
| `frontend/Dockerfile.dev` | 43 | 1 | no | no |
| `frontend/ffmpeg-wasm-build/Dockerfile` | 103 | 5 | no (builder) | no |
| `engine/docker/Dockerfile` | 250 | 12 | yes | yes |
| `engine/docker/Dockerfile.kernel-builder` | 103 | 1 | yes | yes |
| `docs-site/Dockerfile` | 119 | 2 | yes | no |
| `docker/keycloak/Dockerfile` | 42 | 2 | no | no |

- 10 Dockerfiles in 6 directories; two naming styles.
- The backend production and lite files share 89 of about 100 distinct instruction lines.
- 11 distinct external base images; 5 pinned by digest. The Python base appears 9 times, unpinned.
- `hadolint` runs, with 4 rules ignored repo-wide. Image scans (Trivy, Grype, Dockle) run in the
  release scan stage.
- `scripts/docker-build-push.sh` is 1,266 lines and in the file-size baseline.
- The root `CLAUDE.md` says the docs image is built from a `Dockerfile.prod`; the file is
  `docs-site/Dockerfile`.

## How each standard is checked

| Standard | Check |
|---|---|
| Multi-stage, slim bases | CTR-3's test; review |
| Pinned base versions | CTR-3's test (digest on every external `FROM`) |
| Non-root user | CTR-3's test; Dockle in the scan stage |
| No `.env` in images; ignore files | CTR-3's test: every build context has an ignore file that excludes `.git`, `.env*`, dependency folders |
| Lint | `hadolint` hook |
| Scan before publishing | The release scan stage (exists); the gate level is DEP-6 (plan 03) |
| Nothing unused in a Dockerfile | CTR-3's test (every named stage is used, every `ARG` is read); `docker build --check` in the image tier |
| What a container runs is in its image | CTR-3's test: the files a command, entry point or health check runs are copied in |

## Work items

### CTR-1 Audit (R1)

- **Owns:** `inventory/containers.md`.
- **Steps:**
  1. Read the Docker docs on multi-stage builds, build contexts and Bake. Cite the pages.
  2. Backend production against lite, stage by stage: are the 89 shared lines whole stages?
     **Decides D8 item 4:** if at least three whole stages are equal, one Dockerfile with
     `cuda` and `lite` targets; otherwise the two files stay.
  3. For each of the 4 ignored hadolint rules: how many findings it hides, and whether fixing
     them is practical.
  4. For each image with no `USER`: runtime image (must be fixed) or builder only (exempt).
  5. `docker-build-push.sh`: its concerns, and whether a Bake file would replace its target and
     platform tables. **Decides how it is split, not whether:** the file leaves the file-size
     baseline either way (R15). Adopt Bake only if it removes a table the script keeps by
     hand and `list-platforms` can still be answered from one place; otherwise split into
     modules.
  6. Every consumer of each Dockerfile path (compose, scripts, CI, docs, tests) for the ledger.
  7. Every prebuilt binary an image copies in from another image or a download: what it is,
     its version, the language it is built in. DEP-6 uses the list when a scan finding sits in
     such a binary.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** the D8 rows of the move ledger are complete; each open choice is answered.

### Names and places

The four outliers of D8 move in phase 2 as part of ROOT-3 ([plan 04](04-repo-root-scripts-and-config.md)),
with their ignore files, the `dockerfile:` lines that name them, the hadolint pattern and the
Dependabot `directory:` entries. The engine's build context stays the repo root. Image names and
tags do not change (C12).

### CTR-3 One standard for every image (R1, R12)

- **Owns:** every Dockerfile and ignore file (content); `.hadolint.yaml`; new
  `backend/tests/unit/test_dockerfile_rules.py`.
- **Steps:**
  1. Pin every external base by digest in the form `image:tag@sha256:...`, so the tag stays
     readable and Dependabot still updates it. Each digest is that of the multi-arch index
     where the image is built for more than one platform. Write the bump procedure into the
     release guide.
  2. Give runtime images without one a non-root `USER`; write the exemption reason in builder-only
     files.
  3. Apply CTR-1's answer for the backend targets and for each ignored hadolint rule.
  4. Split `docker-build-push.sh` by concern into `scripts/build/` modules, the way CTR-1
     decided.
  5. The test finds a stage by its name, never by its position, so a new stage does not shift
     every check.
- **Checks:** `hadolint`; the new test; `scripts/docker-build-push.sh list-platforms` output
  equal before and after. Builds, scans and image sizes are pending the full test run.
- **Guard:** `test_dockerfile_rules.py`: path rule, digest on every external `FROM` and every
  external compose image, `USER` in runtime images, an ignore file per context, no unused stage
  or `ARG`, the copy closure of what each container runs; `guard-file-size`.
- **Done:** the test passes with no exemption that lacks a reason; each of the 4 repo-wide
  hadolint ignores is removed or carries its reason; `file_size.txt` is empty; image names and
  tags are unchanged; sizes recorded before and after.

## Depends on

Plan 04 (ROOT-2 creates `deploy/compose/dev/`). DEP-2 of plan 03 changes only install lines and
runs before CTR-3.
