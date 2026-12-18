# SBOM and commercial licence review

A per-package licence inventory for the backend (Python), the frontend (npm) and the OS packages in
the production images, classified against a permissive-only commercial policy. Start with
`SBOM-SUMMARY.md`, which lists the flagged items first. The CSV and Markdown files here are
generated; do not edit them by hand.

How to regenerate them, why image scans are the source of truth, and the known gaps are in
[Third-party licenses](../../../docs-site/docs/legal/third-party-licenses.md#regenerating-the-licence-reports).
The generator is `scripts/security/generate-sbom-report.py`; the offline inventory check is
`scripts/security/check-licenses.py`.
