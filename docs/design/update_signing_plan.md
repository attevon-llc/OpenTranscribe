# Signed update downloads (v0.7.0)

Status: decided 2026-11-27, implemented on `lane/update-signing-1127`.

## Problem

`setup-opentranscribe.sh` (fresh install) and `opentranscribe.sh update-full` download every file in
`release-manifest.txt` from `raw.githubusercontent.com/<org>/<repo>/<tag>/...` over HTTPS and then run
or `source` them (compose files, `opentranscribe.sh` itself, `scripts/*.sh`). Nothing proves the bytes
are the ones the release pipeline produced. TLS only authenticates the host: anyone who can write to
the tag/branch, or to a mirror/CDN in the path, controls code that runs as the operator. The only
checksums today are the `SHA256SUMS` over SBOM assets (`release-assets.sh`), which nothing verifies.

Owner decision: a real signature in v0.7.0, verified fail-closed by the installer and updater, public
key embedded in the scripts, private key held by the owner and supplied to the release pipeline at
publish time (never in the repo; the pipeline fails closed without it).

## Tool choice

Criteria: (1) the verifier must already be on a self-hoster's host (a verifier that has to be
downloaded first is itself a trust-on-first-download problem); (2) key rotation; (3) FIPS.

| Option | Verifier on host? | Rotation | FIPS |
|---|---|---|---|
| minisign (Ed25519, BLAKE2b prehash) | No: not packaged by default; docs point to downloading prebuilt binaries (https://jedisct1.github.io/minisign/) | Re-key; the docs give no rotation guidance | Ed25519 + BLAKE2b are not FIPS-approved primitives |
| Sigstore cosign `sign-blob` / `verify-blob` | No: separate binary; keyless needs Fulcio/Rekor/TUF reachability and an OIDC identity (https://docs.sigstore.dev/cosign/signing/signing_with_blobs/) | Keyless has none to manage; keyed is the same embedded-key problem | Keyless is network-dependent, unusable air-gapped; keyed cosign is a new Go binary, not a validated module |
| OpenSSH `ssh-keygen -Y sign/verify` | Usually, but `-Y` needs OpenSSH 8.1+ (the 8.1 notes introduce "lightweight signature and verification"; https://www.openssh.org/txt/release-8.1); older enterprise hosts (an 8.0-series OpenSSH) lack it. Namespaces, `allowed_signers` with `valid-after/before` are nice (https://man.openbsd.org/ssh-keygen.1) | Good (multiple principals, validity windows, revocation file) | Depends on the distro's OpenSSH FIPS policy; not the host's validated OpenSSL module |
| **OpenSSL `dgst -sha256 -sign/-verify`, ECDSA P-256** | **Yes: the updater already needs `curl`; `openssl` ships on every Linux and macOS (LibreSSL) host and is what the install scripts of this project already rely on for secrets** | Keyring of N public keys, verifier accepts a signature from any (see below) | **ECDSA P-256 with SHA-256 is FIPS 186-4/5 approved and runs in the host's own OpenSSL module** (the FIPS provider's EC key management and ECDSA self-tests, https://docs.openssl.org/3.0/man7/OSSL_PROVIDER-FIPS/). `dgst -sign` does not support Ed25519 at all (https://docs.openssl.org/3.0/man1/openssl-dgst/) |

Choice: OpenSSL ECDSA P-256 / SHA-256, detached signature, public keys embedded in both scripts.
It is the only option whose verifier needs no download, runs in a FIPS-mode host's validated module,
and works on old enterprise distros. What `ssh-keygen -Y` adds (namespace separation) is provided here
by a signed header line that binds the payload to a purpose and a release tag; revocation and validity
windows are provided by the keyring-replacement rotation below. Not hand-rolled crypto: one standard
`openssl dgst` call each side.

## What is signed

`release-artifacts.sums` (a GitHub Release asset, NOT in the git tree, because the key is supplied
after the tag exists and the signature must cover exactly the tagged bytes):

```
# opentranscribe-release-sums v1 <tag>
<sha256-hex>  <manifest path>
...
```

One line per path in the tag's `release-manifest.txt` that exists at the tag, plus
`release-manifest.txt` itself, with hashes taken from `git show <tag>:<path>` (the committed bytes,
independent of the working tree). Signed with each configured key into
`release-artifacts.sums.sig` (key 1) and, during a rotation window, `release-artifacts.sums.sig2`
(key 2). Assets live at
`https://github.com/<org>/<repo>/releases/download/<tag>/<asset>`: a different host and path from
`raw.githubusercontent.com`, so an attacker needs both.

The first line binds the payload to a purpose and a tag: the verifier requires the header to name the
exact ref it is installing, so a valid signature for one release cannot be replayed as another
(rollback to an older signed release).

## Verifier (installer and updater)

New functions, byte-identical in `setup-opentranscribe.sh` and `opentranscribe.sh` (the installer is
a standalone `curl | bash` file, so it cannot source a helper; a unit test fails on divergence):

1. Fetch `release-artifacts.sums` and the `.sig` (and optional `.sig2`) for the ref; any fetch
   failure is "no signature published" (fail closed).
2. Split the embedded keyring into one PEM file per key; success iff at least one signature verifies
   under at least one key (`openssl dgst -sha256 -verify key.pem -signature sig sums` prints
   `Verified OK`; the exit status and the text are both required).
3. Header must equal `# opentranscribe-release-sums v1 <ref>`.
4. `release-manifest.txt` and every artifact are accepted only when their SHA-256 equals the signed
   line. A path with no signed line is refused (required) or skipped (optional): the signed list, not
   the unsigned manifest or the server, decides what exists. The borrowed-manifest path (releases that
   predate the manifest) has no signature by definition and is therefore only reachable with the
   override.

Fail closed, with a distinct message each for: openssl missing, no signature published for the ref,
signature does not verify, hash mismatch. The updater leaves the previous files untouched (existing
`.new` staging).

### Override

Industry practice has one (apt `--allow-unauthenticated`, dnf `--nogpgcheck`), so:
`./opentranscribe.sh update-full --allow-unsigned` and, for the `curl | bash` installer,
`OPENTRANSCRIBE_ALLOW_UNSIGNED=true`. It prints a loud warning, is never persisted, and is the only
way to install a branch (`OPENTRANSCRIBE_BRANCH`) or a release older than v0.7.0 (neither has a
signature). The rehearsal scenarios install from an unreleased branch and set it with a comment.

### What this does and does not protect

Protects against a modified artifact path after the installer/updater is on disk: a rewritten tag or
branch, a compromised mirror/CDN, or a stolen GitHub token that can push but does not hold the signing
key. It does not protect the first fetch of `setup-opentranscribe.sh` itself (an HTTPS fetch from the
default branch: the root of trust for a first install is GitHub's TLS, unavoidable for a one-liner) or
the one-time upgrade of an install whose OLD updater predates verification (v0.7.0 is the first
signed release; an old script cannot verify). Documented in the upgrading page.

## Key rotation (two-key window)

The embedded keyring is a list of public keys. Rotation:

1. Generate the new key. Release N: both public keys in the keyring; sign with BOTH
   (`RELEASE_SIGNING_KEY_FILE` and `RELEASE_SIGNING_KEY_FILE_2`, writing `.sig` and `.sig2`).
   Installs on the old keyring verify `.sig`; installs that updated to N verify either.
2. Release N+1 (after installs have updated through N): keyring holds only the new key, sign with it.
3. Compromise: ship a release signed by the surviving key whose scripts drop the bad key. Installs
   that never update stay on the old keyring: inherent to embedded keys, noted in the docs.

## Release side

- `scripts/release/signing-lib.sh`: derive the sums from `git show`, sign with the configured key(s),
  verify the produced signature round-trip against the keyring embedded in `opentranscribe.sh`, so a
  wrong or unlisted key fails before anything is uploaded.
- `scripts/release/sign-artifacts.sh <version> [--dry-run] [--out DIR]`: the single entry point;
  `--dry-run` builds and prints the sums and checks the keyring but needs no key and signs nothing.
- `95-finish.sh` (the stage that creates the GitHub Release and its assets) calls it before
  `gh release create`; new blocking criteria `release-signing-key-configured` and
  `release-artifacts-signed` in `release-criteria.yaml`. Missing/invalid key file, key not in the
  keyring, unreadable permissions (group/world readable) or a key inside the repo checkout: fail
  (exit 1), never a skip. `release.sh ... --dry-run` already runs no stage.
- The same checks run early, in `verify` (`signing-keyring-ready`, blocking: keyring non-empty, every
  key is P-256, both embedded copies identical), so an unconfigured keyring is caught before the 13.8
  GB build, not at `finish`.
- `scripts/release/signing-keys.sh generate|add-public|check`: the owner's key tooling. `generate`
  writes a passphrase-protected P-256 key under a directory OUTSIDE the repo and prints the public key;
  `add-public` writes it into both embedded keyring blocks; `check` is what `verify` runs.
- Private key and passphrase come only from files named by environment variables
  (`RELEASE_SIGNING_KEY_FILE[_2]`, `RELEASE_SIGNING_PASSPHRASE_FILE[_2]`), never argv.

No real key is generated or committed by this work: the embedded keyring ships EMPTY, so the
`verify` gate (and any install attempt) fails closed until the owner completes the owner step.

## Rollout hazard to schedule

The installer is served from the default branch and installs the latest published release. Until
v0.7.0 is published WITH its signature assets, an installer carrying this change cannot install the
previous (unsigned) latest release without the override. Do not merge this to the default branch
before the v0.7.0 release is created (the release branch carries it until then);
`verify-install-paths.sh` is adapted so published releases older than v0.7.0 are checked with the
override and v0.7.0+ must verify.

## Standards checklist

- Docs/library: `openssl dgst` per the OpenSSL 3.0 manual; no custom crypto, no new dependency.
- Shell: `shellcheck`, `[[ ]]`, quoted vars (pre-commit hooks); unit tests via the repo's
  `_shell_extract.py` pytest wrappers with a throwaway P-256 key generated inside each test.
- Red/green: each behaviour test is run against the pre-change scripts (stash) before the fix.
- Docs: `docs-site/docs/operations/upgrading.md`, `docs-site/docs/developer-guide/releasing.md`,
  `scripts/release/CLAUDE.md`, CHANGELOG.
