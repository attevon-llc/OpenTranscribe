# scripts: gates, build tooling and operations

Scripts are grouped by job under `scripts/<group>/`: `build`, `dev`, `test`, `ops`, `security`, `guards`, `bench`,
`release`, `release-tests`, `engine`, `pipeline`, `lib`, `cli`. `scripts/README.md` is the generated index of every script, taken from
its header. The per-script catalogue, scale testing and the full destructive-operation text moved to
`scripts/notes/scripts-reference.md`; read its "DESTRUCTIVE" section before running a cleanup or teardown script.

## Entry points

- Whole-tree fast checks: `scripts/dev/lane-check.sh` (run before reporting a lane); commit gate `scripts/dev/safe-precommit.sh`; frontend `scripts/dev/frontend-check.sh`.
- Backend tests: `scripts/test/run-integration-tests.sh` (the pre-merge gate), `scripts/test/run-dev-tests.sh` (branch check), `scripts/test/run-backend-tests.sh --throwaway-db` (no stack), `scripts/test/e2e/run-e2e.sh`, `scripts/test/test-matrix.sh` (deployment-mode rehearsal); merged-tree test and release round: `scripts/pipeline/ot-pipeline check|prep|round` (`docs-site/docs/developer-guide/test-pipeline.md`). Flags: `scripts/notes/dev-test-gate.md`.
- Mock servers: `scripts/test/mock-llm-server.py`, `scripts/test/mock-asr-server.py`; start them only through `./opentr.sh start dev --with-mock-llm` or `--with-mock-asr`. Overlays: `scripts/notes/test-overlays.md`.
- Build and docs generators: `scripts/build/` (`docker-build-push.sh`, `generate-openapi.py`, `generate-roadmap.py`, `generate-queue-map.py`). Tag grammar and platforms: `scripts/notes/docker-build-push.md`.
- Release: `scripts/release/release.sh` (never by hand), contract in `scripts/release/CLAUDE.md`; rehearsal harness `scripts/release-tests/CLAUDE.md`; PKI `scripts/ops/pki/CLAUDE.md`.
- Guards (`scripts/guards/`): baselines only shrink, allowlists carry a reason; see `scripts/notes/ratchet-guards.md`. Test-suite quality tools: `scripts/guards/audit_tests/CLAUDE.md`.
- Fresh stacks (`opentr.sh --fresh`, state in `.fresh/`): `scripts/notes/fresh-deployments.md`. Shared shell helpers: `scripts/lib/common.sh` (`scripts/notes/common-sh.md`) and the logging and exit helpers in `scripts/lib/log.sh`.
- Benchmarks: `scripts/bench/`; `scripts/bench/run_benchmark.py` (via `./opentr.sh bench`) is the maintained orchestrator, the other `benchmark_*` files are one-off experiments.
- Engine: `scripts/engine/` (`engine-smoke.sh`, `engine-image-build.sh`, `kernel-builder.sh`).

## DESTRUCTIVE: never run casually

Dry-run first, read the `Target:` line, and prefer `--fresh` stacks. The detail of each is in `scripts/notes/scripts-reference.md`.

- `scripts/dev/cleanup-test-users.py` runs `DELETE FROM "user"` and is dry-run unless `--execute` (`--execute-unambiguous` deletes only the unambiguous test-account tier). It targets `POSTGRES_HOST`/`POSTGRES_PORT`; its first output line names the target, so check it before trusting `--execute`. `run-integration-tests.sh --cleanup` only reports.
- `scripts/dev/cleanup-test-data.py` sweeps test media, collections, tags, watch sources, speaker profiles and chats; `scripts/dev/cleanup-test-leftovers.sh` (`./opentr.sh test-cleanup`) is the unattended sweep. Both are project-scoped; never widen them to a name prefix.
- `scripts/release/release-tidy.sh` is dry-run by default and `--yes` acts; every deletion is delegated, and it refuses while a rehearsal runs. Run it at every wave end.
- `scripts/ops/uninstall-offline-package.sh` runs `docker compose down -v`, `docker rmi` and `rm -rf /opt/opentranscribe`.
- `scripts/release-tests/*` run `docker volume rm` on `opentranscribe_*` and `rm -rf $TEST_ROOT`; `rehearse` needs the live stack stopped.
- `scripts/bench/run_benchmark.py` runs `docker compose down -v` on `-p otbench` only.
- `scripts/dev/frontend-check.sh` on failure calls the `claude` CLI and then `git add`s every modified file; use `--check-only` when others are writing.

## Gotchas

- The stack must be up (`./opentr.sh start dev`) for `run-integration-tests.sh` (Postgres on 5176), `scripts/test/e2e/run-e2e.sh` (5173 and 5174) and the speaker-profile backup scripts. The benchmarks have no precondition check and fail with cryptic docker errors.
- `__pycache__/`, the git-ignored `test-certs/` folder beside the PKI scripts (private keys) and `scripts/release-tests/.env.test-secrets` are git-ignored but present on disk; never read or paste them.
- A new script gets a header with a one-line purpose (the index is generated from it), `--help`, and a test if it gates anything. Shared helpers live in `scripts/lib/`; do not copy logging or exit helpers into a script (`guard-shell-helpers`).
- Never hand-run `npx prettier` or `npx stylelint`: the hooks pin their own versions.
