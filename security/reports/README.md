# Security reports

Automated scan reports for OpenTranscribe container images, published for transparency so users
can judge the security posture before deploying. How to read them, and what each scanner covers:
[Verify images](../../docs-site/docs/operations/verify-images.md#published-scan-reports-and-how-they-are-made).
Known vulnerabilities and their risk assessments: [SECURITY-ADVISORY.md](./SECURITY-ADVISORY.md).
Third-party licence compliance is a separate concern, tracked in
[`license-compliance/`](./license-compliance/README.md).

## File names

Every report is named `<component>-<arch>-<tool>.<ext>`. Each image is built and scanned as a
separate per-architecture leg (issue #667), and the two legs of one release can carry different
findings, so a report without an arch segment cannot say which binary it describes.

| Component | Image | Architectures scanned |
|---|---|---|
| `backend` | CUDA backend | `amd64` only (`cuda-arm64` is reserved but not built) |
| `lite` | CPU-only backend | `amd64`, `arm64` |
| `frontend` | SPA | `amd64`, `arm64` |
| `docs` | documentation site | `amd64`, `arm64` |

| Published | Tool |
|---|---|
| `*-trivy.txt` | Trivy vulnerability scan |
| `*-grype.txt` | Grype vulnerability scan with EPSS risk scoring |
| `*-sbom.txt` | Software Bill of Materials |
| `*-hadolint.txt` | Dockerfile lint |
| `*-dockle.json` | Dockle best-practices audit |
| `*-scan-verdict.json` | the scan's exit code and the policy it ran under |

`*-trivy.json`, `*-grype.json` and `*-sbom.json` are gitignored: they are large and regenerate in
minutes from a published tag. Do not commit a report under a name no scanner writes;
`backend/tests/unit/tooling/test_security_reports_are_regenerable.py` fails on one.

## Generating and publishing

```bash
./scripts/security/security-scan.sh all                     # every component, every architecture leg
./scripts/security/security-scan.sh list-components        # valid component names
IMAGE_TAG=<tag> ./scripts/security/security-scan.sh lite   # one component at a given tag
SCAN_PLATFORM=linux/arm64 ./scripts/security/security-scan.sh frontend
```

Exit codes: `0` clean, `1` scanned and found something, `2` could not scan (never a pass). Publish
with `scripts/security/push-security-reports.sh`. The release pipeline's `scan` stage
(`scripts/release/50-scan.sh`) gates a release on the result; see
[Releasing](../../docs-site/docs/developer-guide/releasing.md).

## Reporting a vulnerability

Do not open a public issue. Use GitHub's private vulnerability reporting, as described in
[SECURITY.md](../../SECURITY.md).
