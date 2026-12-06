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
| 1232 versioned indices (A) | #1232 | ✅ merged | v475, alias swap, rollback, durable run record |
| 1076 quality gate (E-S1) | #1076 | ✅ merged | Pins the ACL-filter recall bug |
| 1076 ACL prefilter fix (E-S2) | #1076 | ✅ merged | |
| 1076 rest + 978 phase 2 (search phase 2) | #1076 #978 | ✅ merged | SM-A..E (v476, v477) and SQ-E, F, H, L, M, P, Q, R, S; wave 3 reds being fixed (below) |
| 883 guard / provider / UI | #883 | ✅ merged | T1 regenerates openapi, the types and the provider docs table |
| 1196 text-only label (P1) | #1196 | ✅ merged | Phase 2 (audio and video muting) is in Wave 3 |
| 1393 service tokens API | #1393 | ✅ merged | Migration v473 |
| 1393 service tokens UI | #1393 | ✅ merged | |
| 1213 chat source deletion API + UI | #1213 | ✅ merged | v474; existence-oracle privacy fix included |
| Gate image environment | — | ✅ merged | The containerised gate runs the full suite; fixed a tokenless model download that sent the stored HF token |
| 468 CLA docs | #468 | done, held | Merge only after the owner publishes the CLA gist and installs cla-assistant.io |
| 1315 offline embedding fix | #1315 | moot | v3 is deleted in v0.8.0 (Wave E) |
| 778 collection speed | #778 | pending | Needs a quiet-host measurement |

## Optimization waves

| Wave | Plan | Status |
|---|---|---|
| W0 baseline, gates, spikes | `v080_opt_wave0_baseline_and_gates_plan.md` | ✅ L0-A..F and L0-H merged. **M0 replaced by baseline-3** (owner, 2026-12-05): three whole files (Karpathy full, AMI ES2004a, AMI IS1009a), `scripts/wn_oracle/run-baseline3.sh`. v0.7.0 turbo beam 5: WER 0.1014 pooled (Karpathy 0.0485), 88x real time on Karpathy. Timing rows on the same files in one ~1 h exclusive window, arranged by relay |
| W1 engine foundation and data path | `v080_opt_wave1_plan.md` | ✅ L1-A, B, C, D (parent side), E, F (+ card identity rules), G, G2a, G3 (mixed-area builds, offline builder), H, I, J, K merged. **L1-D decoder child: DR-4 = design (b), the sandboxed ffmpeg CLI (lane l1d-media, 2026-12-06)**, the engine's only media path (decode, thumbnails, renditions); a child that ignores SIGTERM gets SIGKILL through its pidfd after the grace (owner-approved exception, 2026-12-05). Waiting on G0: L1-G2b DevicePcm |
| W2 batch ASR and full pipeline | `v080_opt_wave2_plan.md` | ✅ L2-0 merged. Coding: L2-C, L2-D, L2-H, L2-F, L2-N. Next: L2-A, L2-B, then L2-K, L2-I, L2-L, L2-E, L2-G |
| WN native Rust Whisper | `v080_opt_wn_native_whisper_plan.md` | ✅ LN-A, B1-B4, C3 merged; all seven kernel areas built; K-1 passes. **Correction (2026-12-05):** LN-C1's encoder CUDA graphs and greedy step graph and LN-C2's CUDA `LaneDevice` never landed (the tracker said merged); lane `v080-ln-cuda` built them: encoder + decoder step on the device, a graph per span, device log-mel (merged a59a352a6). ✅ bench `transcribe`/`kernels` + `run-baseline3.sh` (4a223086a). ✅ LN-C4 word timestamps (96ad8aedf). **Baseline-3 (turbo, beam 5, GPU 1): WER 0.1003 native vs 0.1014 faster-whisper; 99.88% of word starts within 20 ms of faster-whisper; alignment D2H 22-39 MiB/audio h; device log-mel 286x real time on Karpathy vs 79x.** Open: encoder graphs per batch class, determinism across group counts (LN-C5 persisted algorithms), `stages`, LN-C5, LN-D, LN-H, LN-K, LN-E |
| WE speaker-embedding cutover | `v080_opt_waveE_plan.md` | ✅ LE-A (v479, repository, speakers_v5), LE-F merged. Next: LE-B, then C1, C2, D, E. Open: the v5 fingerprint's model revision and sha are unset until the engine model manifest is locked |
| WE (cont.) | `v080_opt_waveE_plan.md` | ✅ LE-B, LE-C1, LE-D, **LE-C2 (1b86fbe1c: admin tab, banner, review queue, needs_sample; old embedding panels deleted)** |
| RF full Rust pipeline | `v080_rust_full_pipeline_plan.md` (owner answers §10.1) | ✅ F0 merged: RF-A parity harness + licence verdicts (0ca598023), RF-K0 nn kernels (32234cee2), RF-E1 encoder core (37f2a6cde), RF-S2 spaCy layers bit-identical on 442k E21 tokens (51ffaca1a), RF-S1 spaCy tokenizer identical on 887k tokens (36817e668). Pending legs: E-1 nn kernels on GPU 1, A-1 full oracles. Next: F1 (RF-E2, E5, K1, S3, T1, G) |
| RC speaker clustering + bank | `v080_rust_clustering_and_pull_in_plan.md` | ✅ RC-0 speaker bank (54f90201d). Pending: BK-1 (needs a v0.7.0 sidecar, before any dev-stack upgrade), BK-2. Next: RC-1 scorer; owner decisions CD-1..CD-8 open |
| W3 post-processing, parity, torch removal, #1196 P2 | `v080_opt_wave3_plan.md` | planned: 16 lanes |
| W4 live transcription and live speaker ID | `v080_opt_wave4_plan.md` | planned: 11 lanes |
| W5 local load and soak (GA gate), W6 AWS | `v080_opt_wave5_wave6_plan.md` | planned |

## Test waves

| Wave | Covers | Result |
|---|---|---|
| T1 | The non-optimization batch (#779, #883, #1196 P1, #1232 A–D, #1076 S1–S2, #1393, #1213, #274) plus the W0 tooling | Run on the host venv; reds fixed by the follow-up lanes |
| T2 (wave 2) | Search phase 2, the first engine lanes; first run of the gate inside the backend image | ~263 errors: fresh-install synonym blocker (fixed), gate image environment (fixed) |
| T3 (wave 3, 2385176a9) | T2 fixes + L1-F, LN-B1/B3/C2, spike guards, search guard fixes; containerised gate on `otfresh-v080w2` (GPU 1) | Unit/API 30 failed / 33,987 passed; integration 11 failed / 515 passed; FIPS, parity, GPU, diar-native CUDA, schema drift all green. Reds sent to two fix lanes (search; engine overlay and shell) |

## Owner actions outstanding

- #468: publish the CLA text from counsel as a public gist, replace `CLA_GIST_URL`, and install the cla-assistant.io app.
- Before M4: accept the NVIDIA streaming-model licence on the test host, through the model download / setup flow.
- Before M6 (v0.8.x): request the AWS G and VT vCPU quota.
- Kernel lanes cannot run the kernel builder (`docker run`; the permission classifier refuses it for some lanes). The coordinator builds through `scripts/kernel-builder.sh` instead; allowing it for lanes is the owner's call.
- **O-2 (Wave E): are voiceprints "derived data" under legal hold?** Until decided, the migration worker fails closed: it never deletes the legacy speaker indexes while a held speaker or profile lacks its v5 copy, and the run pauses with a named reason.
- **File existence across the file API.** The search routes, tags and hidden files now answer another user's file as missing (404), per #1213. About 30 other file routes (`files/crud.get_media_file_by_uuid` and the routes built on it: info, subtitles, exports, summaries, topics, comments, speakers, status, retry, reprocess) still answer 403, and tests pin that deliberately. Changing it is a file-API policy decision.
- **Pinned ASR model revisions (L2-H).** Catalog downloads are now pinned to a commit; existing Whisper caches re-fetch once unless the pin equals the cached snapshot. To verify before release: offline/air-gapped installs and the upgrade rehearsal.
- Decisions batch, to be presented together: D22–D24 and X-1 (W3), the WE throttle, legal-hold and banner audience, DV-8 and DV-9 (W4), D25–D31 (W5/W6), DN-2 to DN-4 (WN), and D5, D7, D9–D13.
