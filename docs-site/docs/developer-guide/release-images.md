---
title: Release images and CI
description: Pinned image bumps, published tags and platforms, the remote ARM64 builder, building by hand, checking the live docs site and what CI validates.
---

Companion to [Releasing](./releasing.md).

## Bumping a pinned image

Every image the build or the stack pulls is written `image:tag@sha256:<digest>`: the tag for
the reader and for Dependabot, the digest for what actually runs. That covers each external
`FROM`, `COPY --from=<image>` and `# syntax=` line of every Dockerfile, every third-party
`image:` line of the compose files, the CI Postgres services, and `OT_HELPER_IMAGE` (the base
file's Redis image, which the managers' ownership repairs run in). The tests that hold it:
`test_dockerfile_rules.py`, `test_compose_third_party_images_pinned.py`,
`test_compose_image_pins_watched.py` (proxy nginx equals the frontend and docs bases),
`test_helper_image_pin.py` and `test_workflows_pinned.py`.

**Who bumps.** Dependabot. Its `docker` entries (`/backend`, `/frontend`, `/docs-site`,
`/engine`, `/deploy/compose/dev/keycloak`, `/deploy/helm/tests/k3s-gpu`) rewrite `FROM`
lines; its `docker-compose` entry rewrites the compose files. For a reference written as
`tag@digest` it updates both together.

**By hand** (a security fix before Dependabot's run, or a reference Dependabot does not read):

1. Read the digest of the image index from the registry. This reads metadata and builds
   nothing:

   ```bash
   docker buildx imagetools inspect nginx:1.31.10-alpine3.24 --format '{{json .Manifest}}'
   ```

   The `mediaType` must be an image index (`application/vnd.oci.image.index.v1+json` or
   `application/vnd.docker.distribution.manifest.list.v2+json`) and `manifests` must list
   every platform `./scripts/build/docker-build-push.sh list-platforms` names for the images
   built from it. Take the top-level `digest`, never one platform's: a single-platform digest
   breaks the multi-arch build.
2. Replace the reference everywhere it appears (`rg -n '<image>:'`): every `FROM` of one image
   in one file carries the same digest; the proxy overlay's nginx and the frontend and docs
   bases change in one commit; a new Redis reference in `docker-compose.yml` means the same
   new value for `OT_HELPER_IMAGE` in `scripts/lib/common.sh` and `opentranscribe.sh`; a new
   Postgres reference means the same value in the CI workflows.
3. Rewrite the golden compose output and check the diff holds only the image values:
   `backend/venv/bin/python backend/tests/unit/tooling/test_compose_config_golden.py --write`.
4. Bumping the Keycloak base changes the build context, so its compose tag changes too:
   `test_keycloak_image_tag_tracks_dockerfile.py` prints the new suffix.

A Git source fetched with `ADD` names its full commit in `--checksum`
(`frontend/Dockerfile.prod`); move it together with `FFMPEG_VERSION`, reading the commit with
`git ls-remote <repo> 'refs/tags/<tag>^{}'`.

## Checking the live docs site

The docs site is deployed by `.github/workflows/deploy-docs.yml` only on a push to master that touches
`docs-site/**` or `VERSION` (plus a daily schedule), so a deploy queued behind a GitHub Actions incident leaves
the site on the previous release with no failing check. As the last step of closing a release, run
`python3 scripts/guards/check-docs-live.py --wait-seconds 600 --use-gh`. It derives its expectations from the
checkout (the `VERSION` file, the newest blog post, the newest `upgrading-to-X-Y-Z` page, the key pages in
`sidebars.ts`) and checks the live version badge, those pages, the sitemap and the deploy's freshness. Exit
codes: 0 ok, 1 a check failed, 3 the site was unreachable. A deploy still inside the grace window
(`--grace-minutes`, default 90) is reported as `PENDING`, not as a failure. The `Docs Live Check` workflow
(`docs-live-check.yml`) runs the same script after every `Deploy Documentation` run and every 6 hours, and
opens or updates one issue titled "alert(docs): live docs site is stale or broken", closing it when a later
run passes.

## What CI does

`.github/workflows/release-validate.yml` runs on tag pushes, on PRs touching
release-relevant paths, on a schedule, and on manual dispatch. It validates **metadata**, not images: version agreement,
the Alembic chain, the deployment matrix, that every `release-manifest.txt` path
is fetchable at the tag, shellcheck, an empty-database migration, and the docs
build.

It deliberately **does not create the GitHub release**. Images are pushed from a
workstation after the tag, and the installer resolves "latest" from the GitHub
Release — publishing it in CI would point new users at a version whose images do
not exist yet. `finish` owns that, and refuses until this workflow is green.

**`release/**` gets the same coverage as `master`.** A hotfix PR merges onto
`release/<major>.<minor>`, not `master`, and that branch produces the next tag
— it must not be able to land machine-unreviewed code. `pre-commit.yml` and
`release-validate.yml` trigger on pull requests into `release/**`; `seam-guard.yml`
triggers on both pull requests into it and pushes to it, matching how it already
covers `master`. A GitHub ruleset on `release/*` additionally blocks force-push,
branch deletion, and direct pushes without a PR.

:::note[Why publishing is local]
The backend production image is ~13.8 GB. GitHub's free runners cannot build it.
`.github/workflows/docker-publish.yml` is now **retired** entirely (issue #680): it
was a second publisher using the old `:latest-amd64` / `:latest-arm64` grammar, and
its final step assembled `:latest` by hand — which would overwrite the index
`promote` had copied by digest, silently breaking the ":latest and :vX.Y.Z are the
same bytes" guarantee. Publishing happens only through `./scripts/release/release.sh`.
ARM64 legs use a remote builder over SSH (`scripts/build/setup-remote-builder.sh`), which
turns 2-3 hours of QEMU emulation into roughly 20 minutes of native build.
:::

### What gets published, and under what tags

Capability lives in the **repository** and is restated in the **tag**. Do not copy this
table into another file — `./scripts/build/docker-build-push.sh list-platforms` prints it, and
`80-publish.sh` derives its checks from that command rather than from any hardcoded
architecture list:

| Repository | Capability | Legs published | Index | `:latest` |
|---|---|---|---|---|
| `opentranscribe-backend` | `cuda` | `vX.Y.Z-cuda-amd64` | `vX.Y.Z` | digest-copy of index |
| `opentranscribe-backend-lite` | `cpu` | `vX.Y.Z-cpu-amd64`, `vX.Y.Z-cpu-arm64` | `vX.Y.Z` | digest-copy |
| `opentranscribe-engine` | `cuda` | `vX.Y.Z-cuda-amd64` | `vX.Y.Z` | digest-copy |
| `opentranscribe-frontend` | — | (no capability legs) | `vX.Y.Z` | digest-copy |
| `opentranscribe-docs` | — | (no capability legs) | `vX.Y.Z` | digest-copy |

`vX.Y.Z-cuda-arm64` is **reserved in the grammar but not built**: there is no aarch64 CUDA
torch wheel at the pinned version, `onnxruntime-gpu` publishes no aarch64 wheels at all, and
the engine ships no CUDA arm64 build. So the full image is **amd64-only**, and
`opentranscribe.sh` defaults an arm64 host to the lite image with an explanation.

`publish` first proves it is pushing the validated bytes: every declared leg must match `legs.tsv`
(`built-legs-match-ledger`, checked before any push), each pushed leg is read back from the registry
(`registry-digest-matches-pushed`), and its config digest must equal the built image ID
(`registry-leg-matches-built-image`; the image config is the identity that survives a classic-store push).
Then it checks structure: each leg tag declares exactly one platform; each index declares exactly the
declared set (an extra platform fails too); and legs of the same capability agree on layer count and size
(ratio 1.25, or 2.00 for the full image), never across capabilities.

Signing the published images, Release signing key: see [Signing images and the release key](./release-signing.md).

## Remote ARM64 builder

arm64 legs build natively on an ARM64 machine on the LAN (a Mac Studio here) instead of under QEMU,
which turns hours into minutes. The orchestrator builds the amd64 legs locally, buildx sends the arm64
legs over SSH, and both land in one multi-arch index. Only `lite`, `frontend` and `docs` still build arm64.

```bash
./scripts/build/setup-remote-builder.sh setup     # one-time; --host <user>@<ip>, --name <builder>
./scripts/build/setup-remote-builder.sh test      # connectivity and build check
./scripts/build/setup-remote-builder.sh remove    # drop the builder and the `remote-arm64` context
USE_REMOTE_BUILDER=true ./scripts/build/docker-build-push.sh lite
```

`setup-remote-builder.sh --help` lists every command and option. Needs Docker running on the remote,
key-based SSH from this host, and `uname -m` printing `arm64` there. "Failed to ping builder" usually
means the remote is asleep: `docker buildx inspect opentranscribe-multiarch --bootstrap`. Unset
`USE_REMOTE_BUILDER` to fall back to QEMU.

## Building and pushing images by hand

**For a release use `./scripts/release/release.sh`**; it drives `scripts/build/docker-build-push.sh`
through its `build` and `publish` stages. `.github/workflows/docker-publish.yml` is retired, so GitHub
Actions does not publish images. Every path except `BUILD_MODE=local` ends in `buildx --push`:
`:vX.Y.Z` (and `:latest`, unless `PUSH_LATEST=false`) reach Docker Hub when the build finishes.

```bash
./scripts/build/docker-build-push.sh [backend|lite|frontend|docs|engine|all|auto|scan|cleanup|list-platforms]
PLATFORMS=linux/amd64 ./scripts/build/docker-build-push.sh backend   # explicit override
BUILD_MODE=local ./scripts/build/docker-build-push.sh backend        # host arch, --load, pushes nothing
DRY_RUN=true ./scripts/build/docker-build-push.sh all                # print the buildx calls
SKIP_SECURITY_SCAN=true ./scripts/build/docker-build-push.sh backend # while iterating
```

`./scripts/build/docker-build-push.sh help` is the authoritative list of variables (`VERSION`,
`DOCKERHUB_USERNAME`, `PLATFORMS`, `USE_REMOTE_BUILDER`, `PUSH_LATEST`, `BUILD_CACHE_REGISTRY`,
`FAIL_ON_SECURITY_ISSUES`, `FAIL_ON_FIXABLE_HIGH`, `PUSH_SECURITY_REPORTS`). Run `docker login` first.
A `dev-<git-sha>` `VERSION` builds a throwaway tag and never moves `latest`. Every built leg is scanned
(Hadolint, Dockle, Trivy, Grype, Syft) into `./security/reports/`. Tags and platforms are the table in
"What gets published, and under what tags" above.

### Related files

- `scripts/build/docker-build-push.sh`, `scripts/build/setup-remote-builder.sh`, `scripts/security/security-scan.sh` (`list-components` / `list-repos`)
- `backend/Dockerfile.prod` (CUDA and lite are two targets), `frontend/Dockerfile.prod`
- `scripts/release/release.sh`, the pipeline that normally drives them

---
