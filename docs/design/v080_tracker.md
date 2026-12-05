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
| 779 unit + e2e survivors | #779 | ✅ merged | Backlog 20 → 6; the e2e tests are pending wave T1 |
| 1232 metrics (D), provider (B), TEI (C), telemetry tidy | #1232 | ✅ merged | `local` removed (D21); `remote` + TEI only; T1 checks TEI health, offline mode and the sm_86 image |
| 1232 versioned indices (A) | #1232 | running | |
| 1076 quality gate (E-S1) | #1076 | ✅ merged | Pins the ACL-filter recall bug |
| 1076 ACL prefilter fix (E-S2) | #1076 | running | |
| 1076 rest + 978 phase 2 (search phase 2) | #1076 #978 | planned | `v080_search_phase2_plan.md`: 14 lanes after A and E-S2; owner Qs answered with the recommended defaults |
| 883 guard / provider / UI | #883 | ✅ merged | T1 regenerates openapi, the types and the provider docs table |
| 1196 text-only label (P1) | #1196 | ✅ merged | Phase 2 (audio and video muting) is in Wave 3 |
| 1393 service tokens API | #1393 | ✅ merged | Migration v473 |
| 1393 service tokens UI | #1393 | running | Clears the API's strict-xfail route-caller tests |
| 1213 chat source deletion API + UI | #1213 | integrating | Merging release in and re-chaining v474 → v473 |
| 468 CLA docs | #468 | done, held | Merge only after the owner publishes the CLA gist and installs cla-assistant.io |
| 1315 offline embedding fix | #1315 | moot | v3 is deleted in v0.8.0 (Wave E) |
| 778 collection speed | #778 | pending | Needs a quiet-host measurement |

## Optimization waves

| Wave | Plan | Status |
|---|---|---|
| W0 baseline, gates, spikes | `v080_opt_wave0_baseline_and_gates_plan.md` | ✅ L0-A, L0-B, L0-C and L0-F merged; L0-D, L0-E and L0-H (native Whisper spike) running; then M0 and L0-G |
| W1 engine foundation and data path | `v080_opt_wave1_plan.md` | plan being written (Fable) |
| W2 batch ASR and full pipeline | `v080_opt_wave2_plan.md` | plan being written (Fable) |
| WN native Rust Whisper | `v080_opt_wn_native_whisper_plan.md` | planned: 16 lanes; GN target 2027-02-12, committed 2027-02-26 |
| WE speaker-embedding cutover | `v080_opt_waveE_plan.md` | planned: 7 lanes |
| W3 post-processing, parity, torch removal, #1196 P2 | `v080_opt_wave3_plan.md` | planned: 16 lanes |
| W4 live transcription and live speaker ID | `v080_opt_wave4_plan.md` | planned: 11 lanes |
| W5 local load and soak (GA gate), W6 AWS | `v080_opt_wave5_wave6_plan.md` | planned |

## Test waves

| Wave | Covers | Result |
|---|---|---|
| T1 | The non-optimization batch (#779, #883, #1196 P1, #1232 A–D, #1076 S1–S2, #1393, #1213, #274) plus the W0 tooling | pending: after #1213 and the #1393 UI merge |

## Owner actions outstanding

- #468: publish the CLA text from counsel as a public gist, replace `CLA_GIST_URL`, and install the cla-assistant.io app.
- Before M4: accept the NVIDIA streaming-model licence on the test host, through the model download / setup flow.
- Before M6 (v0.8.x): request the AWS G and VT vCPU quota.
- Decisions batch, to be presented together: D22–D24 and X-1 (W3), the WE throttle, legal-hold and banner audience, DV-8 and DV-9 (W4), D25–D31 (W5/W6), DN-2 to DN-4 (WN), and D5, D7, D9–D13.
