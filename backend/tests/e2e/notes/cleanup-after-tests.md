# Cleaning up after tests (issue #1195, full text)

**A test leaves nothing behind — not on success, not on failure, not when its worker is
killed.** That covers everything OUTSIDE the `db_session` savepoint: OpenSearch indexes,
pipelines and documents, MinIO buckets and objects, Postgres databases and live-committed
rows, docker containers/networks/volumes, Redis keys and `/tmp` trees. Audit and per-file
status: `docs/design/v060_test_hygiene_audit.md`.

Three layers, each needed:

1. **Teardown on every failure path** — enforced by `unit/tooling/test_test_artifact_teardown_discipline.py`
   (AST). A creation (`indices.create`, `put_pipeline`, `make_bucket`, `CREATE DATABASE`,
   `docker run -d` / `network create`, `mkdtemp`/`mkstemp`/`NamedTemporaryFile(delete=False)`)
   must sit inside a `try` whose `finally` removes it, or be the statement IMMEDIATELY before
   that `try`. "Create, seed, then try" is the defect it exists for: eight index fixtures
   bulk-seeded between the create and the `try`, so a failed seed leaked the index. A helper
   that creates and returns hands the obligation to its caller. Its `_ALLOWED` dict needs a
   reason per entry and is empty.
2. **A registered shape for everything a killed run can leave** — enforced by
   `unit/tooling/test_test_artifact_sweep.py` (every index/pipeline/bucket/tmp-prefix name a test mints
   must match a shape in `scripts/lib/test_artifact_sweep.py`) and
   `unit/tooling/test_cleanup_test_data_safety.py` (every uniquified name an e2e test mints — f-strings
   included, not just `_PREFIX` constants — must start with a registered prefix; the leaked
   profile `E2E Propagated <hex8>` was an inline f-string no constant scan could see). Use a
   lowercase registered prefix plus `uuid4().hex[:N]`, never a title-case literal.
   Docker resources a test starts carry `--label ot-test-artifact=1` (`tests/fixtures/docker_ops.py`
   `TEST_ARTIFACT_LABEL`).
3. **Liveness**: every pytest controller registers a flock marker in the main checkout's
   `.testruns/` (`tests/fixtures/testrun_marker.py`, via `conftest.py`), so a concurrent sweep never
   removes a store a running test is using, even a bare `pytest` run from another worktree.

Four more rules from issue #1222:

- **Corpus-injected files tear down through `purge_injected`**, not raw ORM deletes (those
  orphan the OpenSearch chunks and speaker embeddings). Mint the seed as `pytest-<hex>`,
  `pytest-synth-<hex10>`, `pytest-searchqual-<hex10>` or `e2e-owned-<hex10>`:
  `INJECTED_TEST_SEED_SHAPE` in `cleanup-test-data.py` is how a killed run's files are found, and
  `unit/tooling/test_cleanup_test_data_injected_and_bench.py` fails on an unregistered `seed = f"..."`.
- **An IdP overlay is started by the stack, never by a test** (`e2e/idp_overlay.py`): a fixture
  that needs LLDAP/Keycloak calls `require_overlay`, which fails with the exact
  `./opentr.sh start dev [--fresh NAME] --with-<flag>` line when nothing listens. A bare
  `docker compose` in a test exits 1 on a `--fresh` stack and skips the other overlays
  (`unit/tooling/test_idp_overlay_required.py`).
- **A docker build in a test labels its image** (`ot-test-artifact=1` plus a per-test
  `ot-test-build=<hex>`) and removes images by that label in a `finally`: never by bare name,
  never a prune.
- **Test a bash cleanup trap by running the real script in a throwaway layout** with stub
  `docker`/`opentr.sh` on PATH (`unit/tooling/test_pki_leg_teardown.py`); a trap you only read is not a
  trap you have seen fire.

**The sweep** — `scripts/dev/cleanup-test-data.py` (dry run by default; `--execute-unambiguous`
Tier A; `--execute` adds Tier B; `--planes` selects; `--min-age-minutes N`). Rows go through the
app's own DELETE endpoints; store planes re-check each name at the point of deletion and refuse
production names, unregistered names, anything younger than the liveness cutoff, and a run whose
exported `*_PORT`s point at different stacks. Unattended: `./opentr.sh test-cleanup --fresh
<name> [--background]` (scripts/CLAUDE.md). Against an isolated stack always export every port:

```bash
POSTGRES_PORT=5376 OPENSEARCH_PORT=5380 MINIO_PORT=5378 E2E_BACKEND_URL=http://localhost:5374 \
  backend/venv/bin/python scripts/dev/cleanup-test-data.py            # read the dry run first
./opentr.sh test-cleanup --fresh v060 --dry-run                     # same, ports resolved for you
```
