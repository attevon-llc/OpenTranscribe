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

1. Install cosign. Use the release we sign with (the version is pinned in
   `scripts/lib/cosign.pin`); the installer verifies the download against that pin:

   ```bash
   git clone https://github.com/attevon-llc/OpenTranscribe.git && cd OpenTranscribe
   scripts/install-cosign.sh --dest ~/.local/bin
   ```

   Or install it your usual way from the
   [cosign installation page](https://docs.sigstore.dev/cosign/system_config/installation/).

2. Get the public key from the repository **at the release tag you are installing**, not from a
   mirror:

   ```bash
   curl -fsSL -o cosign.pub \
     https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/vX.Y.Z/security/keys/cosign.pub
   ```

3. Verify the image tag you intend to run:

   ```bash
   cosign verify --key cosign.pub --insecure-ignore-tlog=true \
     davidamacey/opentranscribe-backend-lite:vX.Y.Z
   ```

   Success prints the signed claims as JSON, including
   `"docker-manifest-digest":"sha256:..."`; that is the digest the signature covers. A non-zero
   exit means the image is unsigned, altered, or signed by a different key. Do not run it.

   cosign resolves the tag to its digest and checks the signature against that digest, so there is
   no race between the check and the pull. To be strict, verify and then pull **by that digest**:

   ```bash
   docker pull davidamacey/opentranscribe-backend-lite@sha256:<digest from the output>
   ```

## Verify the SBOM attestation

Each platform image carries its SBOM. Pass the per-platform tag (`-cpu-amd64`, `-cpu-arm64`,
`-cuda-amd64`, `-multiarch-amd64`, `-multiarch-arm64`):

```bash
cosign verify-attestation --key cosign.pub --insecure-ignore-tlog=true --type cyclonedx \
  davidamacey/opentranscribe-backend-lite:vX.Y.Z-cpu-amd64
```

The same SBOMs are attached, with checksums, to each
[GitHub release](https://github.com/attevon-llc/OpenTranscribe/releases).

## Why `--insecure-ignore-tlog`

We sign with a key we hold and do not write the signatures to Sigstore's public transparency log.
cosign therefore finds no log entry to check and refuses unless you say so. The flag does **not**
skip the signature check: the signature is still verified against the public key you fetched.
What you give up is the public log as a second witness, so the trust anchor is the key in the
repository at the release tag. Signing from a CI workflow identity, which does use the public log,
is a planned later step; this page will then show both ways.

## If verification fails

- `no matching signatures` or `MANIFEST_UNKNOWN`: the tag is unsigned or does not exist. Releases
  before the one that introduced signing are unsigned.
- `accepted signatures do not match threshold`: signed by a different key than `cosign.pub`.
  Re-fetch the key from the tag's repository path; if it still fails, stop and report it at
  <https://github.com/attevon-llc/OpenTranscribe/security/advisories/new>.
- Operators: how a release is signed and how the key is handled is in
  [Releasing](../developer-guide/releasing.md#signing-the-published-images).
