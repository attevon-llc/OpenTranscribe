# scripts/release — the staged release orchestrator

Entry point: `scripts/release/release.sh`. Operator guide: `docs-site/docs/developer-guide/releasing.md`; agent interface `.claude/skills/release/SKILL.md`; gate definitions `scripts/release/release-criteria.yaml`. Every trap below is explained, with its incident, in `scripts/notes/release-pipeline-detail.md`.

- **Cutting a release** — `release.sh` is the ONLY entry point; never hand-run
  `git tag` / `docker push` / `gh release`. 12 stages in `scripts/release/NN-<stage>.sh`,
  each independently runnable (`--skip`, `--only`, `--from`, `--dry-run`), with a
  ledger in `.release/<version>/steps/` (git-ignored). `tag`/`publish`/`promote`/`finish` reach
  outside the repo and need `--yes` plus their `ask` rule. Exit codes: 0 pass,
  1 gate, 2 misuse, 3 precondition, 4 abort. `--force-<stage> "reason"` overrides
  a gate with a MANDATORY reason, recorded as `overridden` (not a pass).
  `reset <version>` clears rehearsal history (`--only <stages>`: those rows) — do it before a real run, or the
  status table reports stale state as current; a round clears `rehearse` and records `rehearse <v> --verdict-only`.
  Full guide: `docs-site/docs/developer-guide/releasing.md`. All stages up to `tag` as one DAG: `scripts/pipeline/ot-pipeline round <version> --expect-head <sha>` (`developer-guide/test-pipeline.md`).

## Rules a change must keep

- **Gates are DECLARED in `release-criteria.yaml` and RECORDED by the stage script, both ways.** `scripts/release/criteria-lib.sh` exits 2 (misuse, never a gate failure) when an id is recorded but undeclared or declared but never checked. Severity is the file's decision; `record` takes only `pass|fail|not-measured`. `backend/tests/unit/tooling/test_release_criteria_wiring.py` checks the wiring statically and matches a literal `record <id>`.
- **`not-measured` is neither pass nor failure.** Against a blocking criterion it stops the stage; only an explicit operator opt-out (`NO_COMMIT=true`, `SKIP_CI_CHECK=true`) may waive it, never a check that merely could not run.
- **Adding a criterion never changes a stage's exit code.** Keep the early `exit N` where it was.
- **Exit 1 is "checked and wrong", exit 3 is "could not check".** The same split holds in `scripts/lib/manifest_platform_check.py` and `scripts/security/security-scan.sh`; do not collapse them.
- **`80-publish.sh` pushes the BUILT legs and never builds.** Every leg of `list-platforms` must match the image id in `.release/<v>/legs.tsv` before any push; it never pushes `:latest` (`promote` copies by digest). The manifest gate reads the index for platforms and the per-platform manifest for sizes; `85-smoke.sh` must capture the `docker run` status.
- **Signing.** Update downloads are signed in `95-finish.sh` and verified fail-closed by `scripts/lib/release-verify.sh`; edit the library, then run `scripts/release/signing-keys.sh sync`. Images are signed by digest, never tag, through `scripts/lib/image-signing.sh`; never re-tag or rebuild after `publish` has signed.
- **Install-path gate (issue #683).** `scripts/guards/verify-install-paths.sh` is the only check that compares the tip's installer against the PUBLISHED releases. Never lower `MIN_SUPPORTED_RELEASE` to silence a red run.
- **`rehearse` and `smoke` need the live stack stopped** (exit 3 otherwise; `--yes` or `RELEASE_AUTO_STOP_STACK=true` stops and restarts it). `70-tag.sh` refuses unless `test`, `build`, `scan`, `rehearse` are done with a sha that resolves to HEAD.
- **Version facts are DERIVED, never recorded.** The Alembic head comes from the `down_revision` graph (`scripts/release-tests/lib/alembic-head.py`), FROM/TO from `VERSION` plus Docker Hub; never add a checked-in version table.
- **Scenario A runs once per footprint** (`standard`, `tiny`, `small`), each its own criterion `footprint-<name>`; a missing record in `.release/<version>/footprints.tsv` fails, it is never a pass.
- **Scenario H waits for no other scenario** (the serial path starts it in the background beside them; in a round only its whole-card grant holds it): the Helm chart, `deploy/helm/tests/install-cpu.sh` then `install-gpu.sh`, on throwaway labelled k3d clusters with this release's host legs; criteria `helm-cpu-install` and `helm-gpu-install`, both blocking. The GPU is the one UUID in `OT_HELM_GPU_UUID`, reserved first; unset is not-measured.
- **Direct `scripts/release-tests/test-upgrade.sh` or `scripts/release-tests/test-fresh-install.sh` runs** in a non-interactive shell need `--yes` (the confirmation prompt has no tty).
