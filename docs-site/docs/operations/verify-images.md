---
title: Verify our container images
description: Check the cosign signature and SBOM attestation of the published OpenTranscribe images before you run them
---

Every container image we publish on Docker Hub (`opentranscribe-backend`,
`opentranscribe-backend-lite`, `opentranscribe-engine`, `opentranscribe-frontend`, `opentranscribe-docs`) is signed with
[Sigstore cosign](https://docs.sigstore.dev/cosign/signing/signing_with_containers/) using a
project-held key. Each leg's CycloneDX SBOM is attached to its image as a signed attestation. You
can check both before you pull and run anything.

A signature answers one question: **was this exact image published by the holder of the project's
signing key?** It does not say the image is free of vulnerabilities; the
[security reports](https://github.com/attevon-llc/OpenTranscribe/tree/master/security/reports) and
the SBOM cover that.

## What is signed

- The multi-architecture **index** behind each `vX.Y.Z` tag, and every platform image inside it.
- `:latest` points at the same index as the newest `vX.Y.Z`, so it carries the same signature. A
  signature belongs to an image **digest**, not to a tag.
- One CycloneDX SBOM per platform image, attached as an attestation to that image's digest.

Throwaway development tags (`dev-<commit>`) are not signed. Mutable tags such as `:latest` move
with each push, so verify them and pull by the digest you verified, as below.

## Verify an image

1. Install **cosign v3.x or later**. Images are signed as Sigstore bundles stored as OCI referrers;
   cosign v2 releases from some distribution packages look for the older `.sig` tags and report
   "no signatures". We sign with the version pinned in `scripts/lib/cosign.pin`, and the installer
   verifies its download against that pin:

   ```bash
   git clone https://github.com/attevon-llc/OpenTranscribe.git && cd OpenTranscribe
   scripts/ops/install-cosign.sh --dest ~/.local/bin
   ```

   Or install a v3 release from the
   [cosign installation page](https://docs.sigstore.dev/cosign/system_config/installation/).

2. Get the public key from the repository **at the release tag you are installing**, not from a
   mirror:

   ```bash
   curl -fsSL -o cosign.pub \
     https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/vX.Y.Z/security/keys/cosign.pub
   ```

3. Verify the image **and take its digest**:

   ```bash
   cosign verify --key cosign.pub davidamacey/opentranscribe-backend-lite:vX.Y.Z
   ```

   For the default GPU image use `davidamacey/opentranscribe-backend:vX.Y.Z` in the same command.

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
e-mail address or login of a person, because we sign with a key, not with an identity. The log also lets anyone watch for a signature made with our key that we did not make: search
Rekor for the public key (`rekor-cli search --pki-format x509 --public-key cosign.pub`).
Verification needs network access to fetch Sigstore's trusted root (cosign does this itself).

## If verification fails

- `no signatures found` or `MANIFEST_UNKNOWN`: the tag is unsigned or does not exist. Releases
  before the one that introduced signing are unsigned. Check `cosign version` first: it must be v3.x.
- A message that no signature matches the key: signed by a different key than the one you passed.
  Re-fetch the key from the tag's repository path; if it still fails, stop and report it at
  [the project's security advisories page](https://github.com/attevon-llc/OpenTranscribe/security/advisories/new).
- Operators: how a release is signed and how the key is handled is in
  [Releasing](../developer-guide/release-signing.md#signing-the-published-images).

## Published scan reports and how they are made

Each release's scan results are published in `security/reports/` so you can judge the security
posture before deploying. The scanners write them (`scripts/security/security-scan.sh`) and the
release pipeline's `scan` stage gates on the result. Every report is named
`<component>-<arch>-<tool>.<ext>`; the two architecture legs of one release can carry different
findings because they ship different base-image packages.

### Security scanning tools

#### Trivy
- **Purpose**: Comprehensive vulnerability scanner
- **Scope**: OS packages, application dependencies, container configurations
- **Database**: Multiple vulnerability databases (NVD, vendor advisories, etc.)

#### Grype
- **Purpose**: Vulnerability scanner with EPSS risk scoring
- **Scope**: OS packages, language-specific packages
- **Database**: Anchore vulnerability database
- **Unique Feature**: EPSS (Exploit Prediction Scoring System) scores

#### Hadolint
- **Purpose**: Dockerfile linter (v2.17.0, pinned once for the commit hook and the scan)
- **Scope**: The component's Dockerfile (`backend/Dockerfile.prod`, which builds both the CUDA image and the lite image as `--target lite`, `frontend/Dockerfile.prod` and `docs-site/Dockerfile.prod`)

#### Dockle
- **Purpose**: Docker best practices and security linter
- **Scope**: Dockerfile and container image configuration
- **Standards**: CIS Docker Benchmark compliance

#### Syft
- **Purpose**: Software Bill of Materials (SBOM) generation
- **Scope**: Complete inventory of all packages and dependencies
- **Format**: CycloneDX JSON (gitignored) plus a human-readable table (`*-sbom.txt`)

## Reading the scan reports

### Severity levels

- **CRITICAL**: Requires immediate attention for direct dependencies
- **HIGH**: Should be addressed in near-term updates. The release scan fails on any HIGH or CRITICAL finding that has a published fix (`FAIL_ON_FIXABLE_HIGH`); unfixable ones are reported, not blocking
- **MEDIUM**: Monitored and addressed in regular updates
- **LOW**: Informational, addressed when convenient

### Risk assessment

Not all reported vulnerabilities pose actual risk to OpenTranscribe. We assess:

1. **Is it a direct dependency?** - If not, limited control until base image updates
2. **Does the app use the vulnerable code?** - Many vulnerabilities are in unused library functions
3. **Is there an attack vector?** - Can an attacker actually trigger the vulnerability?
4. **What's the EPSS score?** - Exploit Prediction Scoring System probability

See `security/reports/SECURITY-ADVISORY.md` for detailed risk assessments of current vulnerabilities.

### Findings recorded as fixed or not affected (VEX)

FFmpeg is built from the upstream release (`backend/docker/ffmpeg.sh`). A fix can be backported to the branch we build while the NVD range names only the later major, or a CVE can sit in a component our minimal build does not compile; a scanner matching by version still reports it. `security/vex/ffmpeg.openvex.json` is an [OpenVEX](https://github.com/openvex/spec) document recording each such CVE as `fixed` or `not_affected` for exactly the FFmpeg version we ship (`pkg:generic/ffmpeg@<version>`). Today it records CVE-2026-135736 (vf_deband) and CVE-2026-135743 (af_dynaudnorm) as `not_affected` in FFmpeg 9.1: neither filter is compiled in. `scripts/security/security-scan.sh` passes every `security/vex/*.openvex.json` to grype with `--vex` (the finding stays under `ignoredMatches` in the JSON report); apply it to your own scan with `grype --vex security/vex/ffmpeg.openvex.json davidamacey/opentranscribe-backend:latest`. A statement covers one FFmpeg version only: `backend/tests/unit/tooling/test_grype_vex.py` fails when the pin changes, so each is reviewed before a new FFmpeg ships.
