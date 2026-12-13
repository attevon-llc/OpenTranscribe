# 03 Dependencies and supply chain

## Goal
Ship only the packages the app uses, each with a known licence and a pinned, scanned version.

## Evidence
- `backend/requirements.txt` is 285 lines, and there are seven other requirements files: ci, dev, eval,
  eval-judge, lite, test, plus the base file.
- The ML stack moved to the Rust engine. Python packages pulled in for the old pipeline may remain.
  `requirements-test.txt` still pins `pyannote-metrics`; it may be legitimate for scoring.
- The frontend has 15 runtime and 33 dev dependencies. The engine has its own Cargo tree.

## Approach
1. Find unused packages:
   - Python: `deptry`, or import tracing over `backend/app`;
   - npm: `knip`, which is already in the repo;
   - Rust: `cargo shear`, which is already in the hooks.
2. Collapse the requirements files to the minimum set. Consider one `pyproject.toml` with dependency groups (PEP 735) and a lock file, per the packaging guide.
3. Licences:
   - one generated report per ecosystem, for example `pip-licenses`, `license-checker` and `cargo-deny`;
   - a deny list in CI;
   - the third-party notice regenerated from it.
4. Supply chain:
   - SBOM per image (Trivy or Syft);
   - Renovate or Dependabot grouping;
   - image signing (there is already a plan: `docs/design/container_image_signing_plan.md`).

## Lanes
- DEP-1: the unused-package report (read-only).
- DEP-2: removal, per ecosystem.
- DEP-3: licence and SBOM gate.

## Done when
- No unused package in any ecosystem.
- The licence gate is in CI.
- SBOMs are attached to release images.
- Image sizes are recorded before and after.
