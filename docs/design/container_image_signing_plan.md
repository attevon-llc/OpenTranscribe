# Container image signing (cosign, keyed) - plan

Status: plan for lane `image-signing` (v0.7.0). Owner decision: sign the published images
(`davidamacey/opentranscribe-*` on Docker Hub) with Sigstore cosign using a KEYED signature.
The owner holds an encrypted cosign private key and its password; the public key is committed.
Keyless (CI workflow identity) is a later step, not this one.

## Documented pattern and what was measured

Cosign is the documented tool; nothing is hand-rolled. Pages read (cosign v3.1.6, released
2026-11-25, the current stable release):

- Signing containers: <https://docs.sigstore.dev/cosign/signing/signing_with_containers/>
  and `cosign sign --help` (v3.1.6): "sign the image by its digest (@sha256:...) rather than by
  tag", `--recursive` ("if a multi-arch image is specified, additionally sign each discrete
  image"), `--key`, `--yes`.
- Self-managed keys: <https://docs.sigstore.dev/cosign/key_management/signing_with_self-managed_keys/>
  (`cosign generate-key-pair`, `COSIGN_PASSWORD`, `cosign.key` / `cosign.pub`).
- Verify: <https://docs.sigstore.dev/cosign/verifying/verify/> and
  <https://github.com/sigstore/cosign/blob/main/doc/cosign_verify.md>
  (`cosign verify --key cosign.pub <image>`).
- Attestations: <https://docs.sigstore.dev/cosign/verifying/attestation/> and
  <https://github.com/sigstore/cosign/blob/main/doc/cosign_attest.md>
  (`cosign attest --predicate <file> --type cyclonedx --key ...`, `cosign verify-attestation`).
- Install and binary provenance: <https://docs.sigstore.dev/cosign/system_config/installation/>
  (release binary, `cosign verify-blob` against the release bundle with the documented identity).
- Release listing / checksums: <https://github.com/sigstore/cosign/releases> (`cosign_checksums.txt`).

Measured with the real v3.1.6 binary against a local in-memory OCI registry (scratch, deleted):

1. Signatures are stored in the registry as OCI referrer artifacts keyed by the signed DIGEST.
   On a registry without the Referrers API they sit under the tag `sha256-<hex>` in the same
   repository (`cosign tree` shows them). They do not belong to any tag.
2. `cosign sign --recursive` on a 2-platform index signed the index and both leg manifests.
3. Verifying `repo:vX.Y.Z` (a tag) resolves the tag to a digest and checks the signature
   payload against it. A second tag (`:latest`) pointing at the SAME index bytes verifies with no
   new signature. A signature made with another key is refused; an unsigned tag is refused.
4. DECISION (owner, 2026-11-27, revising the first draft of this plan): keyed signatures go to the
   PUBLIC Rekor log through cosign v3's default signing config; no `--signing-config` is passed
   and the empty config this plan first measured is gone. `cosign sign --help` (v3.1.6) lists
   "sign a container image and upload to the transparency log: cosign sign --key cosign.key
   <IMAGE DIGEST>" as the plain example. `--tlog-upload=false` is deprecated since cosign 3.0.3 and
   refused beside a signing config, and an empty config forces every user to pass
   `--insecure-ignore-tlog`, loses a trusted signing time and any public detection of a stolen key.
   Privacy: a Rekor `hashedrekord` entry holds the artifact hash, the signature and the PUBLIC key
   (<https://github.com/sigstore/rekor/blob/main/types.md>); with `--key` there is no Fulcio
   certificate and no OIDC identity, so nothing about a person is uploaded. Entries are permanent.
5. Users verify with plain `cosign verify --key cosign.pub <image>`; cosign checks the log entry.
   Cost: `publish` needs rekor.sigstore.dev (signing is its last step and safe to re-run), and one
   unknown to measure on the first real publish is Rekor's size limit for the SBOM attestation
   envelope (`sbom-attested` is warn-level for that reason).
6. `cosign attest --type cyclonedx --predicate sbom.json` on a leg digest, then
   `cosign verify-attestation --type cyclonedx --key cosign.pub`, works with the same key.
7. `cosign public-key --key cosign.key` prints the public key, so the publish stage can prove the
   private key in the owner's hands is the one whose public half is committed.
8. `cosign verify-blob cosign --bundle cosign.sigstore.json --certificate-identity
   keyless@projectsigstore.iam.gserviceaccount.com --certificate-oidc-issuer
   https://accounts.google.com` printed "Verified OK" for the v3.1.6 linux-amd64 binary. The
   binary's SHA-256 matched `cosign_checksums.txt`.

## Where signing happens

Release pipeline (`scripts/release/`):

| Stage | Change |
|---|---|
| `preflight` | new criterion `image-signing-ready` (warn): pinned cosign installed, key present, password available, key matches the committed public key. Early notice, like `remote-builder`. |
| `publish` | After the indexes are assembled and the read-back checks pass: sign each `repo@<index digest of :vX.Y.Z>` with `--recursive` (blocking `images-signed`), attest each leg's SBOM (`sbom-attested`, warn). The stage checks signing readiness BEFORE any push; no key means exit 3 and nothing is pushed. |
| `smoke` | `cosign verify --key security/keys/cosign.pub` of every published `repo:vX.Y.Z` (blocking `published-signatures-verify`) and `verify-attestation` (warn `sbom-attestations-verify`). Uses only the public key; needs no secret. |
| `promote` | `:latest` is already a digest copy (`imagetools create -t repo:latest repo:vX.Y.Z`), so no new signature is made; the stage verifies `repo:latest` with the public key (blocking `latest-signature-verifies`) after the digest comparison. |
| `finish` | unchanged. |

Manual path, `scripts/build/docker-build-push.sh` in push mode (not used by the release flow, which
builds in local mode and publishes through `80-publish.sh`): signs the digest of each pushed
`:vX.Y.Z` (and `:latest` when `PUSH_LATEST=true`, deduplicated by digest) after the build; checks
readiness before building; `dev-<sha>` throwaway tags are not signed; `DRY_RUN=true` and
`BUILD_MODE=local` never need a key.

### How promote keeps signatures valid

A signature belongs to a digest. `90-promote.sh` copies the manifest (`imagetools create`), so
`:latest` and `:vX.Y.Z` are the same digest, and the signature stored for that digest verifies
under either tag (measured, point 3). The copy is not re-signed. Promote's own check
(`latest-digest-matches-version`) already proves the digests are equal; the new
`latest-signature-verifies` criterion proves the signature is reachable from `:latest`.
Rule that follows: never sign by tag, never re-tag with something that changes the manifest
(a rebuild, `--provenance`, a re-assembly with extra annotations) after signing.

## Shared code

`scripts/lib/image-signing.sh` (sourced by `80-publish.sh`, `85-smoke.sh`, `90-promote.sh`,
`10-preflight.sh`, `docker-build-push.sh`): `imgsign_preflight`, `imgsign_sign_ref`,
`imgsign_attest_sbom`, `imgsign_verify_ref`, `imgsign_verify_attestation`, `imgsign_digest_of`.
One implementation of the cosign flags, so the five callers cannot drift. `DRY_RUN=true` prints
the commands and requires nothing.

Fail-closed rules (publish and push mode): cosign missing or not the pinned version; no key at
`$COSIGN_KEY`; key file is not an encrypted cosign key; neither `COSIGN_PASSWORD` set nor an
interactive terminal; public key `security/keys/cosign.pub` missing; the private key's public
half differs from the committed one; any `cosign sign` failure. Each is exit 3 (precondition) in
the stage, before any push where possible.

## Key layout (shared with lane `update-signing`)

- Public keys (committed): `security/keys/*.pub`, the first is `cosign.pub`; every one verifies, so a
  rotation is a window (releasing.md, "Release signing key"). The same keyring and the same
  `COSIGN_KEY` / `COSIGN_PASSWORD` pair also sign the update file list.
- Private key: never in the repo (`*.key` is git-ignored). The owner exports
  `COSIGN_KEY=/path/to/cosign.key` and `COSIGN_PASSWORD` for the publish shell only.
- Pin: `scripts/lib/cosign.pin` (version and SHA-256 per OS/arch).

## Pinned cosign install

`scripts/ops/install-cosign.sh [--dest DIR]` downloads
`github.com/sigstore/cosign/releases/download/<pinned>/cosign-<os>-<arch>`, compares its SHA-256 to
`scripts/lib/cosign.pin`, refuses on mismatch (removing the download) and installs it. The pins are
copied from the release's `cosign_checksums.txt`. Bumping the pin: read the new checksums, run
the `verify-blob` command (point 8) with the previously pinned cosign against the new binary,
update `cosign.pin`, re-run the install.

## SBOM attestation: yes, as a non-blocking step

The docs make it straightforward (`cosign attest --type cyclonedx`, same key, same registry) and
it was measured working. The release already produces one CycloneDX SBOM per leg
(`<component>-<arch>-sbom.json` in the scan directory) and `finish` already attaches it to the
GitHub release with checksums. Attesting each SBOM to its leg digest binds it to the exact image
and makes it verifiable from the registry alone. It is `warn` severity because the signature is
the security guarantee, an SBOM of several MB has never been pushed to Docker Hub by this
project, and a size limit there must not strand a release that is otherwise signed; the first
real publish shows the cost. Promote to blocking once one release has gone through.

## Standards checklist

- Docs before code: every cosign flag above was read from the official page and checked against
  `cosign <cmd> --help` of the pinned binary (point list above).
- No hand-rolled crypto, signing or verification: only cosign.
- Shell standards (`rules/shell.md`): shellcheck and the existing pre-commit hooks on the touched
  scripts; `set -uo pipefail` style as in the neighbouring stage scripts; no `grep -q` after a pipe.
- Secrets: the private key and password are read from the environment only, never logged,
  never written to the ledger, never passed on a command line (`COSIGN_PASSWORD` is exported to
  the cosign child only).
- Tests (`backend/tests/unit/tooling/test_image_signing.py`): drive the real library, install script and
  the real publish/smoke/promote blocks against a fake `cosign` (and the existing fake-docker
  pattern); each refusal shown red against the pre-change tree.
- Criteria wiring: every new id is declared in `release-criteria.yaml` and recorded by its stage
  (`test_release_criteria_wiring.py`).
- Docs: `docs-site/docs/operations/verify-images.md` (+ sidebar), `releasing.md` owner steps,
  `scripts/notes/docker-build-push.md`, `scripts/release/CLAUDE.md`, CHANGELOG.

## Not in scope / pending wave run

- No key is generated and nothing is pushed or contacted on Docker Hub in this lane.
- Pending wave run (needs Docker Hub, a real key, and the remote builder): the first real
  `publish` to see signature and attestation upload against Docker Hub, and `smoke`/`promote`
  verification of the real `:latest`.
- Later step: keyless signing from a CI workflow identity (adds a public-log entry and a
  workflow identity instead of a held key).
