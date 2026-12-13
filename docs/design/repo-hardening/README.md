# Repo hardening: plans index

These are short plans for the cleanup that follows the December release. The backend and frontend
were made modular, the media pipeline was rewritten in Rust, and the database queries were
redone. These plans cover the areas around that work which have not yet had the same pass.

Each plan is a starting point for one or more agents, not a finished design. The first step
of every plan is a short deep-dive that turns it into a full plan file next to it (`NN-topic-detail.md`).
That deep-dive reads the official docs for each tool involved and measures before changing anything.

## Order

The order matters. Earlier phases make later ones cheaper and safer.

| Phase | Plan | Why here |
|---|---|---|
| A (this release) | [01 Documentation truth](01-documentation-truth.md) #1397, the user-facing part | Shipped docs must describe the shipped app |
| B (foundation) | [02 Test suite and harness](02-test-suite-and-harness.md) #1398 | Every later refactor leans on fast, trusted tests |
| B | [03 Dependencies and supply chain](03-dependencies-and-supply-chain.md) #1399 | Small; removes dead weight before code moves |
| C (layout) | [04 Repo root, scripts and configuration](04-repo-root-scripts-and-config.md) #1400 | The thing users see first; later plans build on its layout |
| D (code) | [06 Backend code structure](06-backend-code-structure.md) #1401 and [07 Background jobs](07-background-jobs.md) #1402, in parallel | Mostly separate directories |
| E (deploy) | [05 Deployment footprints](05-deployment-footprints.md) #1403 | Merges workers, so it needs 07's clean queue map and 04's compose layout |
| F (UI) | [08 Frontend structure and accessibility](08-frontend-structure-and-accessibility.md) #1404 | Runs with the owner's UX review; may start beside C-E |
| G | [09 Observability](09-observability.md) #1405 | Instruments the jobs and engine after 07 settles; needed before the cloud work |
| last | [01 Documentation truth](01-documentation-truth.md) #1397, the agent-docs part | Paths settle only after 04, 06 and 07 |

## Rules every plan inherits

- The owner's code standards apply, as do the root `CLAUDE.md` and the nested `CLAUDE.md` files.
  - SQL lives only in the repository layer.
  - Handlers are thin.
  - Long work goes to the job queue.
  - Hooks are never skipped and findings are never silenced.
- Use the documented pattern or a maintained library before custom code. Cite the docs page read in each detail plan.
- Work in lanes: one worktree per lane, light checks in the lane, one test wave on the merged tree.
- A move or rename deletes the old path in the same change: no shims, no two ways of doing one job.
- Each plan ends with a guard (a hook or test) so the cleanup stays clean. The model is the ratchets the DB work added.

## Measured starting point (2026-12-13, `integration/dec-next2`)

Line counts are raw counts of every tracked file in the directory, including fixtures and generated files.

| What | Count |
|---|---|
| Tracked entries at the repo root | 82 (62 files, 37 of them `docker-compose*.yml`) |
| `scripts/` top-level entries | 215 |
| `.env.example` settings | 294 |
| Backend app / tests | 1,742 files, 372K lines / 3,576 files, 892K lines |
| Frontend `src/` | 2,097 files, 452K lines |
| Celery task modules / task definitions | 88 / about 151 |
| `CLAUDE.md` files | 100 files, 13.5K lines |
| Full test wave | about 2-3 h wall (backend 65 min, e2e 26 min, plus engine and pre-commit tiers) |
