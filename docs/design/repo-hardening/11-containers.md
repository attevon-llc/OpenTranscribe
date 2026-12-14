# 11 Containers

- Status: planned
- Requirements: R1, R4 ([list](00-requirements.md))
- Depends on: 03, 04
- Lanes: CTR-1, CTR-2, CTR-3

Tracked in this file only. Decisions: [D8, D2](00-structural-decisions.md). Contract:
[C12](README.md#upgrade-and-compatibility). Applies the owner's Docker standards.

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
| Scan before publishing | The release scan stage (exists) |

## Lanes

### CTR-1 Audit (Opus, high, read-only; phase 1; R1)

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
     platform tables. **Decides:** adopt Bake only if it removes a table the script keeps by
     hand and `list-platforms` can still be answered from one place.
  6. Every consumer of each Dockerfile path (compose, scripts, CI, docs, tests) for the ledger.
- **Done:** the D8 rows of the move ledger are complete; each open choice is answered.

### CTR-2 Names and places (Sonnet, low; phase 2, serial; R1, R4)

- **Owns:** the four outliers of D8 and their ignore files; `dockerfile:` lines in compose files
  and build scripts that name them; the hadolint hook's file pattern.
- **Steps:** apply the ledger rows with `apply-move-map.py`; keep the engine's build context at
  the repo root; rename its ignore files with it; fix the root `CLAUDE.md` sentence.
- **Checks:** golden compose config test; `hadolint`; `test_engine_gates_wired.py`. Image builds
  are pending the wave.
- **Guard:** the path rule of CTR-3's test, added here with the naming part only.
- **Done:** `engine/docker/` and the root `docker/` are gone; W2 builds every image. Row C12.

### CTR-3 One standard for every image (Sonnet, medium; phase 4; R1, R12)

- **Owns:** every Dockerfile and ignore file (content); `.hadolint.yaml`; new
  `backend/tests/unit/test_dockerfile_rules.py`.
- **Steps:**
  1. Pin every external base by digest, keeping the tag in a comment. Dependabot already updates
     Docker bases; check its config covers each directory.
  2. Give runtime images without one a non-root `USER`; write the exemption reason in builder-only
     files.
  3. Apply CTR-1's answer for the backend targets and for each ignored hadolint rule.
  4. If CTR-1 chose it, split `docker-build-push.sh` by concern into `scripts/build/` modules.
- **Checks:** `hadolint`; the new test; `scripts/docker-build-push.sh list-platforms` output
  equal before and after. Builds, scans and image sizes are pending the wave.
- **Guard:** `test_dockerfile_rules.py`: path rule, digest on every external `FROM`, `USER` in
  runtime images, an ignore file per context.
- **Done:** the test passes with no exemption that lacks a reason; image names and tags are
  unchanged; sizes recorded before and after.

## Depends on

Plan 04 (ROOT-2 creates `deploy/compose/dev/`). DEP-2 of plan 03 changes only install lines and
runs before CTR-3.
