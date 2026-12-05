# v0.8.0 tracker: lanes, merges, test waves, measurements

The single live status board for the v0.8.0 milestone. The coordinator updates it on every lane
start, merge and test wave. Plans live beside it in `docs/design/v080_*.md`. GitHub issues get a comment
when their lane merges and when a wave verifies it.

## How work runs

- **Lanes.** One lane is one worktree at `.claude/worktrees/<lane>` on its own branch, cut from `release/v0.8.0`.
  - A lane writes code and runs light checks only: targeted unit tests, red then green, and hooks on touched files.
  - It never pushes or merges.
- **Merging.** The coordinator reviews each lane's diff and merges it `--no-ff` into `release/v0.8.0`.
  - The worktree and branch are removed only after `git merge-base --is-ancestor` confirms the branch is contained.
- **Test waves.** One test wave runs per batch of merged lanes, on a `--fresh` stack on GPU 1. GPU 0 is never used.
  - A wave covers the full backend suite, the integration and e2e tests the lanes listed as pending, `audit-tests`, and `safe-precommit --all-files` at both stages.
  - It also covers the frontend check, contract and type regeneration, and a browser check in light and dark mode.
  - A red goes back to ONE lane as code work.
- **Measurement.** Every optimization wave is measured with the Wave 0 tooling against the v0.7.0 baseline: WER, word timing, DER/JER, RTF and throughput vs concurrency, VRAM/RAM, H2D bytes, and cold start.
  - Summaries go in `docs/benchmark-results/v080/`.
- **Master.** `master` changes only via a PR from `release/v0.8.0` once it is green end to end.

### Model and effort policy

| Work | Model / effort |
|---|---|
| Planning, architecture, engine scheduler, CUDA kernels, hard debugging | opus / high |
| Security-sensitive or schema code: auth, migrations, erasure | opus / medium |
| Independent phase-exit review | fable / high (clean-room) or opus / high |
| Standard implementation, tests, frontend, i18n | sonnet / medium; high for scorers and parity |
| Mechanical edits: config, docs tables | haiku / low |

## Non-optimization lanes

| Lane | Issue | Status | Notes |
|---|---|---|---|
| 779 unit survivors | #779 | ✅ merged | Backlog 20 → 10 |
| 779 e2e survivors | #779 | ✅ merged | Backlog → 6; the e2e tests are pending a wave |
| 1232 metrics (D) | #1232 | ✅ merged | Remove the vulture whitelist entries when B merges |
| 1232 provider (B) | #1232 | running | |
| 1232 TEI container (C) | #1232 | ✅ merged | `--with-embeddings`; verify TEI health, non-root, offline, sm_86 GPU image in the wave |
| 1076 quality gate (E-S1) | #1076 | ✅ merged | The ACL-filter recall bug is pinned (strict xfail); the fix is E-S2 |
| 1232 versioned indices (A), E-S2 | #1232 / #1076 | waiting on B | |
| 883 guard / provider / UI | #883 | ✅ merged | Regenerate openapi, types and the provider docs table in the wave |
| 1196 text-only label (P1) | #1196 | ✅ merged | Phase 2 copy becomes conditional (see the optimization plan §7) |
| 1393 service tokens API | #1393 | running | Holds migration v473 |
| 1393 service tokens UI | #1393 | after API | |
| 1213 chat source deletion API | #1213 | done, held | Re-chain v474 → v473 after #1393 merges |
| 1213 chat source deletion UI | #1213 | running | |
| 468 CLA docs | #468 | done, held | Merge only after the owner publishes the CLA gist and installs cla-assistant.io |
| 1315 offline embedding fix | #1315 | moot | v3 is deleted in v0.8.0 (embedding cutover) |
| 778 collection speed | #778 | pending | Needs a quiet-host measurement |

## Optimization waves

| Wave | Status | Lanes |
|---|---|---|
| W0 baseline, gates, spikes | in progress | L0-A, L0-B and L0-C running; L0-F ✅ merged; L0-D and L0-E wait for the plan revision; M0 is the coordinator's measurement session; L0-G write-up |
| W1 engine foundation and diarization | planned | Lane briefs to be written per wave |
| W2 batch ASR (Parakeet and Whisper bridge), native Whisper track | planned | |
| WE speaker-embedding cutover | planned | |
| W3 post-processing, parity, Python deletion | planned | |
| W4 live transcription and live speaker ID | planned | |
| W5 local load and soak (3080 Ti), the GA gate | planned | |
| W6 AWS (v0.8.x) | planned | |

## Test waves

| Wave | Covers | Result |
|---|---|---|
| T1 | First non-optimization batch, plus L0-A/B/C | pending |

## Owner actions outstanding

- #468: publish the CLA text from counsel as a public gist, replace `CLA_GIST_URL`, and install the cla-assistant.io app.
- Open decisions D16 and D18, and anything the plan pass adds. See `v080_optimization_plan.md` §11.
