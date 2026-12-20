---
title: Release test on several stacks
description: How OT_TEST_SHARDS runs the release test stage on two or four fresh stacks at once, with every test still run exactly once.
---

Companion to [Release run details](./release-run-details.md#running-the-test-stage).

`OT_TEST_SHARDS=4` (or `2`) runs the stage's work on that many isolated stacks at once
(`scripts/release/test-shards.sh`); `1`, the default, is the single stack above and runs exactly the
same commands it always did. Each shard `rel-<version>-s<i>` takes the port block `test-<i>`
(`scripts/lib/port-blocks.sh`) and one GPU slot: the booked cards in `OT_GPU_BOOKED`, each repeated by
its slot count (`scripts/lib/gpu-slots.sh`), or an explicit `OT_TEST_SHARD_CARDS="1 2 2 2"`. Too few
slots is exit 3.

A slot is what one engine needs on that card's class (header of `scripts/lib/gpu_slots.py`): a
48 GB card holds two stacks and a 12 GB card one. Booking one card of each therefore gives three
slots: `OT_TEST_SHARDS=4` stops at exit 3, and the pipeline's sharded leg runs 2 shards. No stack
gets an engine VRAM budget from its caller. Each engine takes the budget of its card's profile, and
its governor takes off what the other stacks on that card hold.

| Shard (k=4) | Work |
|---|---|
| 1 | first-run wizard e2e, the backend gate (every phase, live integration lane group 1 of 2), the frontend check |
| 2 | live integration lane group 2 of 2, e2e chat |
| 3 | e2e phase 1 group 1 of 2, e2e visual |
| 4 | e2e phase 1 group 2 of 2, auth e2e (LDAP, Keycloak) |

With `OT_TEST_SHARDS=2`, shard 1 takes the work of shards 1 and 3 and shard 2 that of 2 and 4. The
slices reach the runners by environment (`GATE_LIVE_SPLIT`, `GATE_PHASES`, `E2E_SPLIT`, `E2E_PHASES`;
headers of `scripts/lib/gate-shard.sh` and `scripts/test/e2e/run-e2e.sh`). pytest-split cuts the
collection order into contiguous ranges (`duration_based_chunks`), using durations from
`OT_TEST_DURATIONS_DIR` (default `.test-matrix/durations`) or an even split without them.

The verdict is the same five criteria. Every shard records its running images and each must equal
`legs.tsv`. The split phases write node-id manifests, and `scripts/guards/check_shard_coverage.py`
must find each test of the unsplit collection in exactly one shard. E2E phase 1's skip ceiling applies
to its shards' skips together. All shards run to the end and are torn down at exit; logs and artifacts
are under `.release/<version>/shards/s<i>/`.

The preflight still refuses other gate runs and other `otfresh-*` stacks. A process or stack of the
same run is a sibling, not a rival: the process carries the run's `OT_PIPELINE_RUN_ID` in its
environment, and the stack has a claim file with that id. The GPU check counts the stacks on each card
against its slots, so the 12 GB card still takes one stack and a 48 GB card several. The browser
runners' host-churn check passes when the udev rule that keeps IPv6 off new host veths is active (the
cause of `net::ERR_NETWORK_CHANGED`); without it they refuse on churn as before
(`OT_HOST_CHURN_CAUSE_CHECK=0` restores the symptom-only check).
