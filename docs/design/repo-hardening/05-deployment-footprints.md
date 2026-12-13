# 05 Deployment footprints

## Goal
A homelab user picks a size that fits the machine they have, from a laptop to a GPU workstation.
They get a small, quiet stack that still uses every CPU core and the GPU. The same code scales out
in containers for larger and cloud deployments.

## Why
- **At home:** one machine, one owner. Scaling containers buys nothing there. What matters is fewer
  containers, less idle memory, simpler logs, and making full use of the CPU and GPU.
- **In the cloud:** isolation and horizontal scaling matter, and live and batch can run as separate,
  separately scaled groups. That deployment lives in the separate cloud repo; this plan keeps the
  core ready for both.

## Prior art
OpenProcessor already does this; read it first.
- `OP_FOOTPRINT=tiny|small|standard|scale` in its `scripts/lib/footprint.sh`.
- `docker-compose.home.yml`: merged `worker` and `worker-fast` containers consume every queue, with
  memory limits and sizing written by the footprint table.
- `docs/design/deployment_profiles_plan.md`.

The docs it cites are Celery workers (`-Q`, `--concurrency`, `--max-tasks-per-child`), Celery prefetch limits,
and Compose profiles, merge (`!override`) and `deploy.resources`.

## Approach
1. **Inventory.** List every service and its memory at idle and under load, every queue, and who consumes it
   (after plan 07's queue map).
2. **Define footprints.**
   - `tiny`: CPU only, about 8 GB RAM.
   - `small`: one consumer GPU.
   - `standard`: today's layout.
   - `scale`: one container per queue, ready for replicas.

   Each footprint sets the worker merge, concurrency, Postgres and OpenSearch memory, and engine VRAM profile.
3. **Merge workers on home footprints.**
   - One or two Celery workers consume every queue (`-Q a,b,c`), with `--prefetch-multiplier=1` for long tasks.
   - Beat stays its own process.
   - Trade-off to record: merged workers share secrets and mounts.
4. **Optional services off by default on small footprints,** each a profile: OpenSearch neural search (or a smaller config), Flower, monitoring and the docs container.
5. **Installer integration.** The installer (plan 04) detects the RAM, cores and GPU and suggests a footprint. `doctor` reports the active one.
6. **Prove each footprint.** The release rehearsal runs one scenario per footprint, plus a measured table (containers, idle memory, x-realtime on the AMI test set).

## Lanes
- FP-1: inventory and measurement (read-only plus one stack per footprint).
- FP-2: footprint table and compose.
- FP-3: worker merge.
- FP-4: installer and doctor hook-up.
- FP-5: rehearsal scenarios.

## Done when
- `tiny` runs end to end on an 8 GB CPU-only machine.
- `small` runs on a 12 GB GPU.
- Each footprint has a measured row in the docs.
- `scale` still passes the full gate.

## Depends on
04 (layout) and 07 (queue map).
