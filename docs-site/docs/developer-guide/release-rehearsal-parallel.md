---
title: "Parallel rehearsal and local assets"
description: "How the release rehearsal scenarios run beside each other on their own names, ports and GPU slots, and why they install only from this host's images and models"
---

Part of [Release rehearsal scenarios](./release-rehearsals.md).

## The stock chain and the namespaced scenarios

"A stock install on stock ports with stock names" is proven by one **stock chain**: B from the
newest source release (`B-stock`), then A with the standard footprint (`A-std`), both under the
installer's own compose project `opentranscribe`, its `opentranscribe-*` container names and ports
5173-5183. The blocking criterion `stock-install-on-stock-ports` reads what `A-std` published
while it was up (`diagnostics/published.tsv` under its run root) and fails on any other project,
name or host port.

Every other scenario runs in its own **namespace** (`scripts/release-tests/lib/scenario-names.sh`):
`OT_SCENARIO_NS=ot-reltest-<name>` is its compose project and its container-name prefix (the
installed compose files are patched with `cp_apply_name_patch`), every port its compose files
publish moves by its block in `scripts/lib/port_blocks.py`, and its GPU is `TEST_GPU_DEVICE_ID`,
accepted only when `scripts/lib/gpu_slots.py` says the card is booked.

| Id | Scenario | Namespace | Port block |
|---|---|---|---|
| `D` | cold-cache model download | none (no stack) | none |
| `B-stock` | upgrade from the newest source | stock | stock |
| `A-std` | fresh install, standard footprint | stock | stock |
| `A-tiny`, `A-small` | fresh install, other footprints | `ot-reltest-a-tiny`, `ot-reltest-a-small` | `rh-a-tiny`, `rh-a-small` |
| `B-<from>` | upgrade from an older source | `ot-reltest-b-<from>` | `rh-b-1`, `rh-b-2` |
| `C` | lite deployment | `ot-reltest-c` | `rh-c` |
| `H` | Helm chart | its own k3d cluster | none |

A namespaced scenario's guards, cleanup and ownership stamp act on its namespace only: it never
creates, inspects or removes a stock-named resource, and a stock scenario's cleanup never reaches a
namespace (`test_rehearsal_namespace_guards.py`). The live-data marker and protected-path checks
are unchanged and run for every scenario. Scenario code finds containers through compose labels
(`sc_container <service>`); `test_rehearsal_scenario_names.py` fails on a literal stock container
name anywhere else.

One known degradation: v0.6.0 and v0.6.1's own `opentranscribe.sh` checks for a failed phased
restart with `docker inspect opentranscribe-backend`. Under a namespace that finds nothing, so an
older hop that fails to start waits for its timeout instead of failing at once. The verdict is
unchanged, and the stock hop keeps the exact check.

## Running them

`./scripts/release/release.sh rehearse` (or `65-rehearse.sh` alone) runs every scenario in order,
one at a time: D, the stock chain, the namespaced scenarios, with H beside them. A scheduler runs
them as parallel legs instead, then records the verdict once:

```bash
./scripts/release/65-rehearse.sh --scenario B-stock <version>   # one scenario; its rc is recorded
./scripts/release/65-rehearse.sh --scenario A-tiny <version>
./scripts/release/release.sh rehearse <version> --verdict-only  # every criterion, nothing run
```

`--scenario` never stops the live stack: a stock scenario refuses (exit 3) while the stock names or
ports are taken. Each run writes `<id>.rc` (rc and commit) under `OT_REHEARSE_STATE_DIR` (default
`.release/<version>/rehearse/`); `--verdict-only` reads a missing record, or one from another
commit, as not measured. Scenario D's cache is removed by the verdict, after every A copied it.

`ot-pipeline round` runs these as its `rh-<id>` legs with `RELEASE_REHEARSE_SOURCE=local` unless the
operator set the variable: the round rehearses the commit it pinned, and the default `origin` source
refuses (exit 3) whenever origin does not hold that exact commit. Each leg serves HEAD from its own
`.release/<version>/rehearse-src-<leg>/`, so scenarios that start together never share the throwaway
key, certificate or served tree. Its `rehearse-reset` leg clears this version's `rehearse` ledger row
when the round starts (`release.sh reset <version> --only rehearse`), and `rh-verdict` records the
verdict through `release.sh`, which writes that row at HEAD: `tag` then reads this round's verdict
or none, never a row left by an earlier run.

## Local assets only, until the release is published

Every pre-publish rehearsal installs from this host: the images the build stage made (each
scenario checks its image IDs against `legs.tsv`) and the models already here.

- Scenario D runs the shipped downloader from an empty cache, but `models pull` fetches the Hub
  sets from a loopback mirror of this host's verified engine cache
  (`scripts/release-tests/lib/model-mirror.py`, through the `HF_ENDPOINT` the downloader forwards)
  and checks each file against its pinned size and sha256 exactly as against the Hub. The
  URL-sourced sets and the `punkt_tab` data have no mirror setting in the shipped code, so they are
  copied in first and the downloader's own pinned-hash check skips them; `preplaced.tsv` and
  `mirror.log` list both. `OT_COLD_CACHE_SOURCE=internet` downloads everything instead.
- A, B and C seed their caches from D's output or the shared cache.
- B's FROM release images come from this host when it holds them (`pull_policy: missing`, recorded
  in `from-images.txt`); `OT_UPGRADE_FROM_PULL=always` forces the registry pull.

The one real new-user install, images from Docker Hub and models from the internet through the
installed `scripts/ops/download-models.sh`, is the post-publish `smoke` stage (`85-smoke.sh`).
