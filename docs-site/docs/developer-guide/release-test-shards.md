---
title: Release test on several stacks
description: How OT_TEST_SHARDS runs the release test stage on two or four fresh stacks at once, with every test still run exactly once.
---

Companion to [Release run details](./release-run-details.md#running-the-test-stage).

`OT_TEST_SHARDS=4` (or `2`) runs the stage's work on that many isolated stacks at once
(`scripts/release/test-shards.sh`); `1`, the default, is the single stack above and runs exactly the
same commands it always did. Each shard `rel-<version>-s<i>` takes the port block `test-<i>`
(`scripts/lib/port-blocks.sh`) and one GPU slot: the booked cards in `OT_GPU_BOOKED`, each repeated by
its slot count (`scripts/lib/gpu-slots.sh`), or an explicit `OT_TEST_SHARD_CARDS="1 2 2 2"` (with
`OT_TEST_SHARD_KINDS`, below). Too few slots is exit 3.

A slot is what one engine needs on that card's class (header of `scripts/lib/gpu_slots.py`). An
`own` slot runs the engine profile the card picks: 16384 MiB on a card of 20 GiB or more (its
profile commits 6976 MB at start, 15966 MB with Whisper, Parakeet v3 and the streaming model loaded), 12720 MiB on a smaller
one. A 48 GB card also has a `lazy` slot in what its own slots leave: 49140 - 1024 reserved - 2 x
16384 = 15348 MiB holds one 12720 MiB stack. So the A6000 holds two own stacks and a lazy third, the 12 GB card one, and one card of
each gives four slots: `OT_TEST_SHARDS=4` runs, and the pipeline's sharded leg runs 4 shards (2 when
only three slots are free of foreign use; the 2-shard plan still runs every test).

An own slot's stack gets no engine VRAM budget from its caller. Each engine takes the budget of its
card's profile, and its governor takes off what the other stacks on that card hold. The lazy slot's
stack runs the shipped `rtx3080ti-12g` profile (nothing pinned, kernel tier sm86 like the A6000),
and `gpu_slots.py slot-env` gives it two overrides, so its governor does not count its two own
neighbours against its 12 GB budget:

| Variable | A6000 value | Why |
|---|---|---|
| `OT_ENGINE_GPU_PROFILE` | `rtx3080ti-12g` | the lazy profile |
| `ENGINE_RESERVED_EXTERNAL_MB` | 32768 | the card's two own slots (plus any foreign use) |
| `OT_ENGINE__GPU__VRAM_BUDGET_MB` | 44676 | the profile's 11908 plus the reservation |

Its leases then stay what they are on the 12 GB card: 44676 - 928 headroom - 32768 - 512 arena =
10468 MiB. A neighbour that grows past its slot shrinks the lazy budget by the excess; every lease is
also checked against the device's free memory, so no engine over-commits the card. When the slot
cannot be read the lazy shard does not start (exit 3), and once up the GPU check refuses a stack
started for a lazy slot whose engine did not get the lazy profile.

The pipeline grants own slots first, so k=4 on this host is GPU 2 own, GPU 2 own, GPU 1 own, GPU 2
lazy (`OT_TEST_SHARD_CARDS="2 2 1 2"`, `OT_TEST_SHARD_KINDS="own own own lazy"`): shards 1 and 2 run
the A6000's pinned profile, shard 3 the 3080 Ti's, and shard 4 the lazy one. Run by hand,
`OT_TEST_SHARD_KINDS` may be left out: a card's n-th shard takes its n-th slot, own slots first. The
pinned profile is also covered by leg 2c and rehearsal A-std (row `engine-profile-pinned` of
`scripts/guards/tiers.toml`).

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
against its slots, a stack whose engine runs the lazy profile as lazy, so the 12 GB card still takes
one stack and the A6000 two pinned and one lazy, never three pinned. The browser
runners' host-churn check passes when the udev rule that keeps IPv6 off new host veths is active (the
cause of `net::ERR_NETWORK_CHANGED`); without it they refuse on churn as before
(`OT_HOST_CHURN_CAUSE_CHECK=0` restores the symptom-only check).
