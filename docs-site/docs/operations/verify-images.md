---
sidebar_position: 8
title: Verify our container images
description: Check the cosign signature and SBOM attestation of the published OpenTranscribe images before you run them
---

# Verify our container images

Every container image we publish on Docker Hub (`opentranscribe-backend`,
`opentranscribe-backend-lite`, `opentranscribe-frontend`, `opentranscribe-docs`) is signed with
[Sigstore cosign](https://docs.sigstore.dev/cosign/signing/signing_with_containers/) using a
project-held key. Each leg's CycloneDX SBOM is attached to its image as a signed attestation. You
can check both before you pull and run anything.

A signature answers one question: **was this exact image published by the holder of the project's
signing key?** It does not say the image is free of vulnerabilities; the
[security reports](https://github.com/attevon-llc/OpenTranscribe/tree/master/security-reports) and
the SBOM cover that.

## What is signed

- The multi-architecture **index** behind each `vX.Y.Z` tag, and every platform image inside it.
- `:latest` points at the same index as the newest `vX.Y.Z`, so it carries the same signature. A
  signature belongs to an image **digest**, not to a tag.
- One CycloneDX SBOM per platform image, attached as an attestation to that image's digest.

Throwaway development tags (`dev-<commit>`) and the mutable `:blackwell` tag are not covered by
the release signature guarantee.

## Verify an image

1. Install **cosign v3.x or later**. Images are signed as Sigstore bundles stored as OCI referrers;
   cosign v2 releases from some distribution packages look for the older `.sig` tags and report
   "no signatures". We sign with the version pinned in `scripts/lib/cosign.pin`, and the installer
   verifies its download against that pin:

   ```bash
   git clone https://github.com/attevon-llc/OpenTranscribe.git && cd OpenTranscribe
   scripts/install-cosign.sh --dest ~/.local/bin
   ```

   Or install a v3 release from the
   [cosign installation page](https://docs.sigstore.dev/cosign/system_config/installation/).

2. Get the public key from the repository **at the release tag you are installing**, not from a
   mirror:

   ```bash
   curl -fsSL -o cosign.pub \
     https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/vX.Y.Z/security/keys/cosign.pub
   ```

   While the project rotates its key, a release may be signed by a second key committed next to it
   in `security/keys/`; if `cosign.pub` does not verify, try the other `*.pub` files of that
   directory.

3. Verify the image **and take its digest**:

   ```bash
   cosign verify --key cosign.pub davidamacey/opentranscribe-backend-lite:vX.Y.Z
   ```

   Success prints the signed claims as JSON, including
   `"docker-manifest-digest":"sha256:..."`; that is the digest the signature covers. A non-zero
   exit means the image is unsigned, altered, or signed by a different key. Do not run it.

4. Pull **by that digest**:

   ```bash
   docker pull davidamacey/opentranscribe-backend-lite@sha256:<digest from the output>
   ```

   Verifying a tag and then pulling the same tag is not safe on its own: cosign resolves the tag
   when it verifies, and `docker pull <tag>` resolves it again later, so a tag that moved in between
   would hand you an image nobody verified. Pulling the digest you just verified closes that gap.

## Verify the SBOM attestation

Each platform image carries its SBOM. Pass the per-platform tag (`-cpu-amd64`, `-cpu-arm64`,
`-cuda-amd64`, `-multiarch-amd64`, `-multiarch-arm64`):

```bash
cosign verify-attestation --key cosign.pub --type cyclonedx \
  davidamacey/opentranscribe-backend-lite:vX.Y.Z-cpu-amd64
```

The same SBOMs are attached, with checksums, to each
[GitHub release](https://github.com/attevon-llc/OpenTranscribe/releases).

## The public transparency log

Signatures are also recorded in Sigstore's public transparency log, Rekor. A key-based entry
holds the image digest, the signature, our **public** key and the time; there is no certificate,
e-mail address or login of a person, because we sign with a key, not with an identity. Plain
`cosign verify --key` checks that entry as well as the signature, which is why no "insecure" flag is
needed. The log also lets anyone watch for a signature made with our key that we did not make: search
Rekor for the public key (`rekor-cli search --pki-format x509 --public-key cosign.pub`).
Verification needs network access to fetch Sigstore's trusted root (cosign does this itself).

## If verification fails

- `no signatures found` or `MANIFEST_UNKNOWN`: the tag is unsigned or does not exist. Releases
  before the one that introduced signing are unsigned. Check `cosign version` first: it must be v3.x.
- A message that no signature matches the key: signed by a different key than the one you passed.
  Re-fetch the key from the tag's repository path (and try the other `*.pub` files there during a
  rotation); if it still fails, stop and report it at
  [the project's security advisories page](https://github.com/attevon-llc/OpenTranscribe/security/advisories/new).
- Operators: how a release is signed and how the key is handled is in
  [Releasing](../developer-guide/releasing.md#signing-the-published-images).
