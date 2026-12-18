---
title: "Signing images and the release key"
description: "Signing images and the release key"
---

Part of [Releasing](./releasing.md).

## Signing the published images

Published images are signed with [cosign](https://docs.sigstore.dev/cosign/signing/signing_with_containers/)
using a key held by the release operator (keyed signing; signing from a CI workflow identity is a later
step). Design, the measured behaviour of the pinned cosign and every flag's source:
`docs/design/container_image_signing_plan.md`. What users do with the result:
[Verify our container images](../operations/verify-images.md). The key itself, and the one
rotation procedure, are in [Release signing key](#release-signing-key) below.

How it fits the stages:

- **Signing is by digest, and the digest is the one that was checked.** `publish` reads each
  `vX.Y.Z` index digest once, right after `imagetools create`, runs its structure checks against
  `repo@sha256:...`, and signs that same digest with `cosign sign --recursive` (so every platform
  image in the index is signed too). The helper (`scripts/lib/image-signing.sh`) refuses a tag
  reference.
- **`:latest` is never re-signed.** `promote` resolves `:vX.Y.Z` once, verifies `repo@digest`,
  copies that digest to `:latest`, then asserts `:latest` resolves to it and verifies `:latest`
  (`latest-signature-verifies`). A signature belongs to the digest, so the copy keeps it. Never
  re-tag, re-assemble or rebuild an index after it is signed.
- **Fail closed.** `publish` checks signing readiness before it pushes anything
  (`image-signing-ready`, exit 3): the pinned cosign, `COSIGN_KEY` (mode 0600, outside the
  checkout), `COSIGN_PASSWORD` (always required, nothing prompts), a public key committed in
  `security/keys/`, and the private key must derive one of the committed public keys. No key,
  nothing is published. `preflight` runs the same check as an early warning.
- **`smoke` verifies** every published index with `cosign verify --key <each key of security/keys>`
  (`published-signatures-verify`, blocking) before it runs any image, plus each leg's SBOM
  attestation (`sbom-attestations-verify`, warn).
- **SBOM attestation** (`sbom-attested`, warn): each leg's CycloneDX SBOM from the scan stage is
  attached to the leg digest with `cosign attest --type cyclonedx`. It is warn-level until one real
  release has shown how Docker Hub and Rekor handle the size; if Rekor rejects an envelope, attest
  SBOMs with a signing config that has no Rekor and keep the image signatures as they are.
- **Public transparency log.** Nothing overrides cosign's default (public-good) signing config:
  `cosign sign --key` uploads the signature to Rekor and users verify with plain
  `cosign verify --key`. The entry holds the digest, the signature, the public key and the time; a key
  carries no identity and there is no OIDC step, so nothing about a person is uploaded. Entries are
  permanent. Sources: the cosign 3 [signing](https://docs.sigstore.dev/cosign/signing/signing_with_containers/)
  and [verifying](https://docs.sigstore.dev/cosign/verifying/verify/) pages, `cosign sign --help`
  for v3.1.6 ("sign a container image and upload to the transparency log: cosign sign --key
  cosign.key IMAGE-DIGEST"), and the Rekor `hashedrekord` entry type
  ([types](https://github.com/sigstore/rekor/blob/main/types.md): hash, signature, public key).
  `publish` therefore needs network access to rekor.sigstore.dev; signing is its last step and is
  safe to re-run if the log is unreachable.
- `scripts/build/docker-build-push.sh` in push mode (not the release flow) signs the digest of what it
  pushed and refuses to start without a key; `DRY_RUN=true`, `BUILD_MODE=local` and `dev-<sha>` tags
  need none.

### Updating the pinned cosign

1. Read the new release's `cosign_checksums.txt` from the
   [cosign releases](https://github.com/sigstore/cosign/releases).
2. With the currently pinned cosign, verify the new binary as the
   [installation page](https://docs.sigstore.dev/cosign/system_config/installation/) shows:
   `cosign verify-blob cosign-linux-amd64 --bundle cosign-linux-amd64.sigstore.json
   --certificate-identity keyless@projectsigstore.iam.gserviceaccount.com
   --certificate-oidc-issuer https://accounts.google.com` must print `Verified OK`.
3. Update the version and four SHA-256 values in `scripts/lib/cosign.pin`, re-run
   `scripts/ops/install-cosign.sh`, and run a signing rehearsal against a scratch registry before the
   next release. Flags changed between cosign majors (v3 made a signing config the default), so a
   bump is a reviewed change; the flag list in `backend/tests/unit/tooling/_cosign_v3_1_6_flags.json` is
   regenerated from `cosign <command> --help` of the new version.

## Release signing key

**One cosign key pair signs everything.** Every release signs the container images (and their SBOM
attestations) and the update file list with the same key, through the same pinned cosign
(`scripts/lib/cosign.pin`, installed by `scripts/ops/install-cosign.sh`) and the same default signing
config, so both signatures are also recorded in the public Rekor log. The private key is held by the
release operator, never stored in the repository, and supplied as **one variable pair**:

```bash
export COSIGN_KEY=~/secure-dir/cosign.key     # path, mode 0600, outside every checkout
read -rs COSIGN_PASSWORD && export COSIGN_PASSWORD
```

`security/keys/*.pub` is the keyring for both: the images are verified against every key in it
(`scripts/lib/image-signing.sh`), and the keyring embedded in `scripts/lib/release-verify.sh` and in
`setup-opentranscribe.sh` is generated from it. `scripts/release/signing-keys.sh` is the one tool that
edits it (`add-public`, `remove`, `list`, `sync`, `check`).

Every release publishes `release-artifacts.sums` (SHA-256 of each file in `release-manifest.txt`, taken from
git at the tag) and its signature as assets of the GitHub Release. The installer and `update-full` verify
them with the public key embedded in the scripts and refuse to install otherwise (fail closed). The
updater verifies the detached ECDSA P-256 signature locally with OpenSSL (`openssl dgst -sha256 -verify`,
FIPS-approved, no download of a verifier); the same signature is also in Rekor, which `cosign sign-blob`
uploads it to, so it is publicly auditable but the updater does not depend on the log. Design and tool
choice: `docs/design/update_signing_plan.md`.

**One-time setup (release operator):**

```bash
scripts/ops/install-cosign.sh                       # the pinned cosign (checksum-verified)
cd ~/secure-dir && cosign generate-key-pair     # writes cosign.key (encrypted) and cosign.pub
cd <checkout> && ./scripts/release/signing-keys.sh add-public ~/secure-dir/cosign.pub   # security/keys/cosign.pub + sync
./scripts/release/signing-keys.sh check
```

Commit `security/keys`, `scripts/lib/release-verify.sh`, `setup-opentranscribe.sh` and `opentranscribe.sh`
together. Keep
`cosign.key` and its password in **different** places in the password manager (a key stored with its
password protects nothing), and make an offline backup of both. Losing the key means every later release
is signed by a new key and users must be told; leaking it means a revocation notice and a new key.
`*.key` is git-ignored; never commit it. The `verify` stage fails (`signing-keyring-ready`) while the
keyring is empty or differs from `security/keys`, and `test_release_signing_verify.py` fails on the same
drift.

**Each release:**

```bash
./scripts/release/release.sh publish vX.Y.Z --yes     # signs the images after the indexes are assembled
./scripts/release/release.sh finish X.Y.Z --yes       # signs release-artifacts.sums with the same key
unset COSIGN_PASSWORD
```

`release.sh run` passes the environment through. If `publish` fails after the push with
`images-signed` failed, the images are on Docker Hub **unsigned**: fix the key and re-run `publish`
(pushing the same legs again is idempotent), and do not `promote`. Without a usable key (unset,
group/world-readable, inside the checkout, not in `security/keys`) `finish` fails before
`gh release create` with `release-signing-key-configured`. `sign-artifacts.sh <version> --dry-run`
checks the keyring and builds the hashes without a key.

**Rotating the key (one procedure for images and updates).** Publish always signs with the one key in
`COSIGN_KEY`; verification accepts every key in `security/keys/*.pub`, so a rotation is a window in which
both keys are trusted.

1. Generate the new pair and add it: `signing-keys.sh add-public <new.pub>` (it becomes
   a `release-<id>.pub` file in `security/keys/` next to `cosign.pub`), commit the three generated files.
2. Release N ships the keyring with **both** keys and is still signed with the **old** key, so installs
   that hold only the old key accept it, and from then on trust both.
3. Release N+1 and later are signed with the new key (`COSIGN_KEY` points at the new file). Images of
   release N keep verifying through the old key while it stays in the keyring.
4. After users have updated through release N, close the window: `signing-keys.sh remove <old
   fingerprint>` (`list` prints fingerprints). The surviving key is renamed `cosign.pub`.
5. If the key is compromised, ship the next release signed by the surviving or a fresh key with the bad
   key removed. Installs that never update keep trusting the old keyring: an inherent limit of embedded
   keys. The Rekor entries show when each signature was made, so signatures dated before the
   compromise stay distinguishable.

**The override.** Releases older than v0.7.0, and branches, publish no signed metadata; installing them needs
the per-run flag `--allow-unsigned` (installer and `update-full`). It only covers a ref with no signed
metadata at all, never an invalid signature or a hash mismatch, and is not read from the environment.
`rehearse` exports a variable naming exactly its own branch for the scenarios it runs (they install an
unreleased branch); that is for the release harness only and is not an end-user setting.

**Merge order is enforced.** The installer is served from the default branch and installs the newest
published release. After `finish` creates the GitHub Release, it runs `verify-install-paths.sh --ref <tag>`
against the real assets (criterion `signed-install-verified`, blocking). Merge the release branch to the
default branch only after that passes: the PR's `install-paths` check runs the real one-liner with no
override and stays red while `latest` has no signature. See `docs/design/v070_release_runbook.md`.
