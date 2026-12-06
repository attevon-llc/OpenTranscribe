# v0.8.0: open issues, test gaps, and the M0 measurement schedule

Written 2026-12-05 by the coordinator. One place for everything found but not yet closed, the tests
still missing around merged work, and when the host goes quiet for the baseline. The tracker
(`v080_tracker.md`) holds lane status; this file holds the work list and the schedule. Update a row
when its lane merges; delete the file when every row is closed.

## 1. Host rules every run follows (`~/host-coord/README.md`)

- **GPU 1 (RTX 3080 Ti, PCI 04:00) is the only card this project uses.**
  - GPU 0 and GPU 2 belong to OpenProcessor, GPU 2 since 2026-11-13. This overrides the root `CLAUDE.md` line that calls GPU 2 usable.
  - Every host-side CUDA run sets `CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1`.
- **Timing-sensitive runs** take the lock exclusively: `flock ~/host-coord/heavy.lock`. That covers M0 timing rows, benchmarks and load runs.
  - Write the holder into `heavy.lock.owner`.
  - Create `~/host-coord/yield-to-opentranscribe` for the window, so queued heavy jobs of other projects step aside.
- **Shared runs** use `flock -s ~/host-coord/heavy.lock nice -n 19 <cmd>`. That covers test waves, engine and kernel builds, and parity or correctness legs.
  - Append one line to `overlap.owner` and remove it when done.
  - Write `NO-OVERLAP opentranscribe <phase> until <time>` for e2e and Playwright phases.
- **Do not start a heavy run while the 1-minute load is above 40.** Lanes keep `CARGO_BUILD_JOBS` at 4–6 and run no full suites.
- **The coordinator broke these rules on 2026-12-05.** Waves and builds ran without the lock while load was 40–58. From test wave 5 on, every run follows them.

## 2. Open issues

| # | Issue | Found by | Fix owner | Test that proves it | Status |
|---|---|---|---|---|---|
| I1 | `clamp_overlapping_timestamps` can invert a segment (start 60.0, end 52.5); `split_sentences_nltk` drops words after the first unmatched one; the speaker carry is inconsistent between paths | L2-D | lane `v080-assembly-fixes` (Python first, Rust port follows the regenerated goldens) | property tests: `start <= end` for every segment and word; every word appears exactly once; Karpathy before/after counts reported | coding |
| I2 | Wave 5 unit reds (27), plus integration and e2e reds | wave 5 | wave 5 fix lanes | the failing tests themselves | wave running |
| I3 | `test_speaker_tenant_discipline` flags `voiceprint_upgrade/catchup.py::proposals`; deptry DEP001 on `grpc_status` in `engine_client/{embed,errors}.py`; the frontend bundle is 1329 B over budget | LE-C1 | wave 5 fix lanes | the guard tests, `guard-deptry`, `frontend-build` | queued |
| I4 | Erasure on engine deployments cannot verify the engine's job cache (no count or list RPC), so it is reported as partial | L2-F | contract lane (L1-B area) | erasure receipt shows `engine_job_cache` verified on an engine stack | planned |
| I5 | Speaker model per-file hashes unlocked: the v5 fingerprint cannot tell two builds apart | LE-A, LE-B | `models lock` during M0 / L1-F | `test_speaker_model_pin_matches_manifest` asserts the sha | waits on M0 |
| I6 | Silero v6 ONNX file has no download source; `libonnxruntime` is not shipped (`ORT_DYLIB_PATH`) | L2-0 | L2-B or L2-I image work | engine image smoke: VAD loads with the network off | planned |
| I7 | Pinned ASR revisions (L2-H) may re-fetch existing caches or break offline installs | L2-H | upgrade rehearsal (§3, T3) | offline upgrade loads the cached Whisper with `HF_HUB_OFFLINE=1` | planned |
| I8 | `test_service_token_lifecycle`: the "Close" locator matches 3 buttons | wave 4 | lane `v080-assembly-fixes` (separate commit) | the e2e test itself | coding |
| I9 | Orphaned `ot-demux-child` processes from the L0-E spike spun at 96% CPU for 16 h; the child had no parent-death or CPU limit | coordinator | decoder-child lane (after G0): `PR_SET_PDEATHSIG` plus `RLIMIT_CPU` on the child | a test kills the parent and asserts the child exits within the grace period | planned; the owner stops the stale processes |
| I10 | The gate container inherits the backend image healthcheck and shows "unhealthy" while pytest runs | coordinator | small fix in `scripts/lib/gate-container.sh` (`--no-healthcheck`) | a gate-container unit test asserts the flag | planned |
| I11 | A stopped voiceprint run does not cancel the in-flight Embed call; `ClassCap` only shrinks; single-window speakers always go to review | LE-B, L2-C, privacy review | Wave E / L2-E follow-ups | listed in their lanes | planned |
| I12 | Diarization parity DER 0.28 vs 0.15 is unexplained | earlier wave | triage after M0 S1 and B3 | S1 against B3 rows | waits on M0 |
| I13 | The FFmpeg WASM `-O3` fix also needs `release/v0.7.0` | wave 4 | owner decides when v0.7.0 ships | e2e `test_audio_extraction.py` on v0.7.0 | owner |

## 3. Tests still missing around merged work

| # | Gap | Plan | When |
|---|---|---|---|
| T1 | **No run has gone through the real engine.** Every wave used mock ASR and the Python path. | Engine-path wave on a `--with-engine` stack on GPU 1: upload → `engine_job` → transcript, cancel within 2 s, reattach after `restart-backend --only celery-cloud-asr-worker`, Forget on purge, LE-B Embed, L2-C `real_device`. | after M0 phase A |
| T2 | Native Whisper kernels proven only on synthetic data (K-1) | **K-2: real weights on real audio.** Export turbo and large-v3, build O-real oracles from Karpathy plus AMI windows (`oracle_real_faster_whisper.py dump` → `windows`; `oracle_real_transformers.py`), then `run-kernel-leg.sh --gpu 1 --set O200` and `run-pipeline-leg.sh --sets karpathy,karpathy-10m,ami-test16`. Token identity and word timing against faster-whisper. | M0 phase A |
| T3 | No v0.7.0 → v0.8.0 upgrade rehearsal with real data | LE-F harness: v479, the `speakers_v5` alias move, a voiceprint run end to end (including a held file), the pinned-model re-download, an offline install | after T1 |
| T4 | No fresh-install rehearsal on the merged tree | `scripts/release.sh rehearse` (live stack stopped) | after T3 |
| T5 | New UI never opened in a browser; visual phase never compared on a seeded stack | Light, dark and `ar` check of the L2-H picker and per-file model, SM-E and SQ-P, and LE-C2; seed with `update-visual-baselines.sh --keep` | after LE-C2 |
| T6 | Skipped legs: PKI auth e2e, mutation ratchet, search quality | the next full wave with PKI; mutation runs on the L2-F and L2-H modules, whose red-first evidence was weak | wave 6 |
| T7 | CI runs no e2e, so the FFmpeg WASM break lived for 3 weeks | GitHub Actions job: build or load the WASM core in headless Chromium and extract one fixture | small lane |

## 4. M0 schedule (GPU 1; timing rows on a quiet host)

Plan: `v080_opt_wave0_baseline_and_gates_plan.md` §8. Baseline commit for B-rows: **a213e319d** (Wave 0 merged, before any Wave 1 lane). Spike and tooling rows run from the current release head (PCI-order guards).

| Phase | Window (local) | Lock | What | Why it can or cannot share |
|---|---|---|---|---|
| A: correctness | Sat 2026-12-05, after test wave 5 ends (about 19:30) → 22:00 | shared (`flock -s`, nice), `overlap.owner` line | Stop `otfresh-v080w2`. B0 smoke; B3 accuracy Tier S (AMI test-16, ICSI s8, Karpathy); T2/K-2 real-data kernel and pipeline legs; the accuracy halves of S1, S2, S3, S4/S4b, S9; S13 (CPU, MinIO) | Accuracy and token identity do not depend on host load |
| B: quiet timing | **Sat 22:00 → Sun 2026-12-06 about 12:00** | **exclusive** `flock ~/host-coord/heavy.lock` plus `yield-to-opentranscribe` | B1 concurrency sweep conc 1/2/3/4 (10–15 h); S12 transfer; S14 batching knees; S8 decode throughput; S5, S7; B5 (#1180); B6 cold start | Throughput, latency and RTF need an idle CPU; **no OpenTranscribe lane builds during it, and OpenProcessor runs no heavy or timing job** |
| C: long rows | Sun 12:00 onward, in agreed windows | B2: exclusive. B4: shared. | B2 duration curve, full corpus (~58 h sequential; may be split by ladder across nights); B4 Tier F accuracy (~2.7 h GPU) | B2 is timing, so exclusive; B4 is accuracy, so shared |
| M0-N | inside phase B | exclusive | native Whisper spike S11 measurements, turbo and large-v3 | timing |

**Owner rule, 2026-12-05 (overrides the windows above): baseline-3.** No multi-hour soak runs and no
clip sets. Three **whole** real files are the baseline: Karpathy full (66.5 min, hand-labelled), AMI
ES2004a (17.5 min) and AMI IS1009a (14.0 min). Run them once through v0.7.0, then through the Rust code,
and re-run the same three with one command (`scripts/wn_oracle/run-baseline3.sh`, lane `v080-ln-bench`)
after every Rust improvement. First number: v0.7.0 faster-whisper turbo, beam 5, whole Karpathy:
WER 0.0487, 91.1% of word starts within 100 ms, 45 s for 66.5 min of audio (87.9x real time). The
same three files are the timing rows (v0.7.0 vs Rust) and the diarization rows (DER through the app).
B1 sweeps, B2 and B4 are dropped from M0.

**Video rows use real videos, never generated ones (owner, 2026-12-05).** S13 and every demux/decode
row read real MP4s already in the main checkout's `benchmark/test_audio/`: a short one
(`seed_t1_309s_846798e2_…mp4`, 5 min) and a long one (`seed_t2_2588s_541b4bda_…mp4`, 43 min). The
synthetic 4.7 h/2.2 h fixture build (`build_video_fixtures.sh`) is dropped and its output deleted.

B7 (#713 multi-GPU rows) is **deferred**: GPU 2 is OpenProcessor's.

Every timing row records `uptime`, `/proc/loadavg`, the `overlap.owner` contents, and `nvidia-smi` at its start and end. A row whose 1-minute load exceeded 8 is re-run.

## 5. Order of work after this file

1. Test wave 5 finishes; its reds go to one or two fix lanes (I2, I3).
2. Merge LE-C1, LE-D, the 404 lane and the assembly-fix lane as they report; then start LE-C2.
3. M0 phase A, then the quiet phase B overnight.
4. G0 write-up (L0-G); then the decoder child (with I9), L1-G2b, L2-A and L2-B, LN-C4 and the CUDA lane device.
5. T1 engine-path wave, T3 upgrade rehearsal, T4 fresh install, T5 browser and visual checks.
