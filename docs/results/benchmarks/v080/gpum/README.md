# GPUM: diarization time, low VRAM, hardware matrix and the speakrs lease (GPU 1)

Small, targeted runs of the Rust engine (`ot-engine serve`, native Whisper large-v3-turbo plus
speakrs) on the RTX 3080 Ti (GPU 1), 2026-12-06 evening. Issues: #1180, #511, #713. The full paper
benchmark comes later; these runs answer four questions and say how far each answer can be trusted.

Paste-ready closing comments (not posted): `closing-1180.md`, `closing-511.md`, `closing-713.md`.
All raw results are under `runs/<name>/` (`probe.json` the probe's record, `summary.json` the
joined summary, `host.txt` host load and process memory at start); what each run was configured
with is in `configs.json`.

Numbers computed on AMI audio carry the citation of `docs/results/benchmarks/v080/wn/README.md`
(AMI Meeting Corpus, Carletta et al., 2005, CC BY 4.0). The local dev recording is not licensed data (local dev clip, not licensed data: not for publication); every row measured on it is development-only.

## How the runs were made

- **Engine**: `cargo build --release -p ot-engine-server --features cuda-rtx30` of
  `integration/v080-w9` (00653a264), with the scriptrs and cudakit patch files vendored by
  `cargo xtask upstream vendor` into the git-ignored `engine/.cargo/patches.local.toml`
  (neither is committed; `engine/Cargo.lock` was restored).
- **Card**: `CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1`. The card was not empty: the live
  v080w2 stack held 5136 MiB on it (its engine and celery worker) before and after every run and was
  not touched. One engine at a time, the shared host lock, `taskset -c 32-47`, nice 19.
  GPU 0 and GPU 2 were never opened (GPU 2 showed 39.5 GB in use by other work).
- **Operator file** (scratch, not committed): profile `rtx3080ti-12g`, `[gpu] reserved_external_mb = 0`
  (A3's value; the profile's 5270 left no room for the lazy Whisper load, as BITID found), `[openai]
  upload_dir` set to a writable directory. **I set `reserved_external_mb = 0` in every run.** Budgets
  other than the profile's 11908 were set with `[gpu] vram_budget_mb`; the engine has no
  `--vram-budget-mb` flag.
- **Driver**: `scripts/bench/wn_oracle/engine_concurrency_probe.py` (this lane) submits jobs together as
  a cell and reads the engine's `/metrics` before and after; `engine_probe_summary.py` joins that with
  the engine log run at `RUST_LOG=info,speakrs::timing=trace`. VRAM is the engine process's own
  `nvidia-smi` figure sampled every 0.25 s (the engine's `ot_engine_vram_bytes` gauges read 0, see
  "Engine findings").
- **Host load**: the host is shared and was heavily loaded: 1-minute load average 45 to 69 for
  `12g-a`, `12g-b`, `8g-a`, about 30 for the later `l2` and `l4` runs. The Silero VAD runs on the CPU
  and its wall time moves with that load (one 17-minute file: 17 to 41 s at load 45 to 69, 2 to 4 s at
  load 30), so wall times in this directory are not comparable between runs. Every cell record carries the
  load before and after. Conclusions below rest on stage times that do not depend on the CPU
  (the GPU part of diarization, Whisper's decode) and on the pass or refuse outcome.
- Files: ES2004a (1049 s), IS1009a (839 s), local dev recording (full) (3991 s). Cells: `warm` (first job, loads
  Whisper), `s_<id>` (one job alone), `c2` (ES2004a with IS1009a), `c3` (all three together).

## #1180: where diarization time goes

Engine job stages (`JobResult.stage_timings`): `vad`, `asr` and `diarization` overlap. The job starts
VAD-then-ASR and diarization at the same moment (`tokio::try_join!` in `jobs/work.rs`); `asr` is the
time after the VAD (language settle and Whisper), `diarization` is the diarization stage's whole wall
including its wait in the runner queue. Median of three runs (`12g-a`, `12g-b`, `8g-a`: the 8 GB
budget changes nothing at these settings, see #511), range in brackets:

| cell | job | audio s | VAD s | ASR s | diarization s | diarization / ASR | job wall s |
|---|---|---|---|---|---|---|---|
| alone | ES2004a | 1049 | 22.9 (17.2-40.7) | 3.5 (3.3-3.5) | 3.8 (3.3-5.4) | 1.1 (0.9-1.6) | 26.9 (21.2-45.0) |
| alone | IS1009a | 839 | 11.5 (10.4-21.3) | 2.9 (2.8-3.0) | 2.5 (2.4-3.0) | 0.8 (0.8-1.1) | 14.8 (13.7-24.9) |
| alone | local dev recording (full) | 3991 | 52.0 (39.5-129.2) | 21.5 (18.7-22.6) | 9.0 (8.9-9.7) | 0.5 (0.4-0.5) | 72.6 (64.7-153.2) |
| 2 together | ES2004a | 1049 | 35.6 (15.6-70.8) | 3.5 (3.2-3.5) | 7.3 (4.2-8.3) | 2.1 (1.3-2.4) | 40.3 (19.5-75.5) |
| 2 together | IS1009a | 839 | 27.5 (13.0-61.2) | 3.1 (2.7-3.3) | 5.1 (3.1-5.7) | 1.8 (0.9-1.9) | 31.0 (16.8-65.3) |
| 3 together | ES2004a | 1049 | 30.8 (11.2-85.5) | 3.7 (3.2-4.8) | 7.5 (6.4-8.8) | 2.3 (1.3-2.4) | 34.9 (16.5-90.3) |
| 3 together | IS1009a | 839 | 26.4 (9.5-80.2) | 3.3 (2.7-4.2) | 4.4 (4.0-5.6) | 1.6 (0.9-1.7) | 29.8 (14.1-84.4) |
| 3 together | local dev recording (full) | 3991 | 89.5 (43.3-158.3) | 19.9 (18.0-20.7) | 12.6 (9.8-14.1) | 0.6 (0.6-0.7) | 112.9 (63.0-181.2) |

Sub-stages of the diarization (speakrs, from the `speakrs::timing` trace and the engine's
`ot_engine_model_*` metrics), summed over the cell's files, median of the same three runs:

| cell | GPU segmentation + embedding s (embedding s, segmentation wait s) | runner queue s | AHC s | PLDA s | VBx s | clustering total s | load 1m |
|---|---|---|---|---|---|---|---|
| ES2004a alone | 1.5 (1.3, 0.2) | 0.0 | 0.2 | 0.4 | 1.2 (0.7-2.5) | 1.5 (0.9-2.9) | 45-69 |
| IS1009a alone | 1.2 (1.1, 0.1) | 0.0 | 0.1 | 0.0 | 0.6 (0.5-1.0) | 0.7 (0.6-1.2) | 47-60 |
| local dev recording (full) alone | 6.0 (5.7, 0.1) | 0.0 | 1.0 | 0.1 | 1.1 (0.9-1.8) | 2.5 (2.2-3.1) | 46-55 |
| ES2004a + IS1009a | 2.8 (2.3, 0.5) | 1.1 | 0.8 | 0.8 | 5.4 (0.6-6.8) | 6.5 (0.9-8.0) | 47-63 |
| all three | 9.4 (7.0, 2.1) | 2.2 | 1.5 | 0.7 | 5.5 (1.1-8.2) | 7.6 (2.0-10.8) | 45-67 |

Assembly (`ot_engine_stage_seconds{stage="assemble"}`) is 0.00 to 0.13 s per file. The remaining
0.5 to 0.8 s of a diarization stage is mapping the audio and building the result.

What this shows:

1. **The old "4 to 5 times ASR" does not hold on the engine.** Alone, diarization is 0.5 times the
   ASR stage for the longest file and 0.8 to 1.1 times for the two shorter ones. With two or three
   jobs it is 1.6 to 2.3 times for the two short files and 0.6 for the long one; the high ratios come
   from the clustering and the queue below, not from the GPU, and are partly the host's load (the same
   cell at load 45 gave 1.3 and 0.95, at load 60 gave 2.4 and 1.9). The issue's 120 to 210 s against 40
   to 45 s was fleet data from L4 and A10G cards on the v0.7.0 Python pipeline and cannot be re-measured
   here. The v0.7.0 app on this card, alone (`benchmark/results/v080/baseline3/v070-app`, load
   25 to 45): the diarization sidecar joined after 17.1 s (ES2004a), 13.3 s (IS1009a), 69.2 s
   (local dev recording (full)) against a GPU task of 20.9, 16.7 and 76.5 s: 0.8 to 0.9 times, not 4 to 5. The
   engine diarizes the same files in 3.8, 2.5 and 9.0 s alone: 4.5 to 7.7 times faster than that
   sidecar (a different load, so indicative).
2. **Diarization is not on the job's critical path.** It runs beside the VAD, which finishes later in
   every row above. The job wall is `vad + asr` (plus decode, 1 to 6 s), and the VAD is Silero on the
   CPU. At load 45 to 69 the VAD is 80 to 90 percent of a job's wall; at load 30 (`l2-b6200-full`,
   `l4-b6600-full`) it is 1 to 4 s for the AMI files. A diarization-only job (`external` family, no
   Whisper) takes 3.1 s for ES2004a, 10.2 s for local dev recording (full) and 11.4 s for the three together:
   roughly 340 to 390 times real time.
3. **Where the diarization time goes.** On the GPU, embedding takes 85 to 95 percent of the
   segmentation-plus-embedding wall (1.3 of 1.5 s for ES2004a); segmentation runs in a second worker and
   only 0.1 to 0.2 s of it is not hidden (the embedder's wait for it). That GPU part is stable: 1.5, 1.2,
   6.0 s alone, 9.4 s for the three together (the sum of the three alone is 8.7 s), so concurrency
   costs the GPU no throughput, it queues the files (1.1 s for two, 2.2 s for three in the runner queue,
   and the segmentation wait grows to 2.1 s because three jobs share the card). The CPU
   clustering is what varies: AHC 0.1 to 1.0 s, PLDA 0.0 to 0.4 s, VBx 0.5 to 2.5 s alone and up to
   8 s when two or three files are clustered while the host is loaded. Alone it is 28 to 40 percent of
   the diarization wall of the AMI files; with two files together at load 60 to 67 it is 6.5 of the
   7.3 s, and it is the cause of the rise under concurrency.
4. **Cheap fixes, described, not implemented.** (a) Nothing is needed on the GPU side for this issue:
   it is not slow and not critical-path. (b) If user-visible latency matters, the long pole is the
   CPU VAD under host load: more VAD threads or a lower-priority-aware pool, or running the VAD on the
   card, would cut a job's wall far more than any diarization change. (c) For clustering under load,
   a larger or higher-priority clustering pool (the engine's `cpu budget` log line shows profile
   Server, 16 threads, nice 19) is the candidate; I did not vary it, so this is a lead, not a result.
   (d) Cross-file batching of the embedder was already measured flat (S14: 420, 420, 369, 416, 418,
   419 windows/s for 1 to 32 windows per unit), so it is not a lever.

The structural fix named in the audit (the engine scheduler: one bounded model runner, a separate
clustering pool, diarization started beside the VAD) is what these numbers measure; the issue can close
on this write-up.

## #511: what low VRAM already delivers

The engine, not hybrid mode: `[gpu] vram_budget_mb` bounds what the governor leases; the Python
hybrid tier it asked about no longer exists. Pinned at start: speakrs 2593 MiB, the PCM arena
512 MiB, headroom 928 MiB (all from the profile): 4033 MiB. Whisper's native footprint is leased when
the first ASR job loads it (the registry decides, the lane shape sets the size: `lane.groups` default 8
windows, `config/defaults.toml`), and it needs what is left; if it cannot be had the job waits
`admission.load_wait_s` (30 s) and fails.

| budget MiB | lane groups | what happened | process peak MiB |
|---|---|---|---|
| 11908 (profile) | 8 | everything runs | 6054 |
| 7812 (an 8 GB card) | 8 | everything runs, same speed as 11908 within the noise | 6054 |
| 7400, 7300, 7200 | 8 | one job runs | 5828-5860 |
| 7000 | 8 | ASR refused | 2822 |
| 6500 | 8 | ASR refused | 2822 |
| 6600 | 4 | everything runs | 5440 |
| 6200 | 2 | everything runs | 5114 |
| 5860 (a 6 GB card) | 8, 4 and 2 | ASR refused in all three | 2886-3048 |
| 4900 | 2 | ASR refused | 2886 |
| 4033 | 8 | ASR refused; diarization alone runs | 2886-3048 |
| 3716 with `pcm_arena_mb = 0` (a 4 GB card) | 8 | diarization alone runs | 3048 |

So the room Whisper needs beyond the pinned 4033 MiB is more than 2967 and at most 3167 MiB at 8
groups (budget 7000 refuses, 7200 runs), more than 1827 and at most 2567 MiB at 4 groups, and more
than 1827 and at most 2167 MiB at 2 groups (5860 refuses all three, 6200 and 6600 run).
**Smallest card that runs the whole engine: 8 GB at default settings** (7812 against 7200), **6.5 GB
with `lane.groups = 4`**, 6.2 GB with 2 groups; 6 GB and 4 GB cards run diarization only.

Throughput by lane size (ASR stage seconds; the host load differed, 45 to 67 for the first two and about
30 for the others, the ASR stage is GPU work and is much less affected):

| config | peak MiB | ES2004a alone | IS1009a alone | local dev recording (full) alone | in the 3-job cell (ES2004a / IS1009a / local dev recording (full)) |
|---|---|---|---|---|---|
| 8 groups, 11908 | 6054 | 3.5, 3.5 | 3.0, 2.8 | 21.5, 18.7 | 3.7, 4.8 / 3.3, 4.2 / 19.9, 18.0 |
| 8 groups, 7812 | 6054 | 3.3 | 2.9 | 22.6 | 3.2 / 2.7 / 20.7 |
| 4 groups, 6600 | 5440 | 3.9 | 3.3 | 24.3 | 17.8 / 16.0 / 31.1 |
| 2 groups, 6200 | 5114 | 5.5 | 4.6 | 33.7 | 22.5 / 22.1 / 44.9 |

The 8 GB tier is free: the same speed, the same 6054 MiB peak, no refusal. Halving the lane to 4 groups
costs 10 to 30 percent alone and about 1.6 times when three jobs share the lane; 2 groups costs 1.5 to
1.8 times alone and 2.3 times shared, and saves 940 MiB.

Refusals, as they reach a client: `RESOURCE_EXHAUSTED (queue_full); retry after 1s` after the 30 s
wait, with no log line naming VRAM, and the diarization of the file has already run and is thrown
away. `ot-engine config check` calls every one of these budgets valid ("vram budget: 4033 of 5860 MB
committed"): it sums only the pinned leases, not the lazy Whisper lease that decides whether a job
can run. No 4 GB or 6 GB tier with ASR exists: Whisper needs more than 1.8 GiB beyond the pinned 4033 MiB even
at 2 groups.

## #713: hardware matrix rows

The issue's table is v0.7.0-image shaped (diar-native sidecar, CTranslate2, Python torch). On v0.8.0
the matrix is engine profiles and builds. Everything this host can run on GPU 1:

| row | result |
|---|---|
| `rtx3080ti-12g` on this card: whole engine, alone and 3 concurrent | run, `runs/12g-a`, `12g-b`; solo against concurrent identity is BITID's |
| profile auto-selection on this card | `gpu.profile = auto` resolves to `rtx3080ti-12g` (`config print --effective --opened-card`) |
| 8 GB card (7812), 6.5 GB (lane 4), 6.2 GB (lane 2), 6 GB, 4 GB | run, table above |
| diarization-only on a 4 GB card's budget | run, `runs/spk-4gcard`, `spk-ext-4g` |
| profile files `a6000-48g`, `a10g-24g`, `l4-24g`, `t4-16g`, `cpu` | `config check --deny-pending` exits 3 for all five, with 27 (15 for `cpu`) values pending a measurement row (`matrix/chk-*.txt`); `rtx3080ti-12g` exits 0 |

Blocked, and why:

| row | blocker |
|---|---|
| `a6000-48g` measurement rows (M5) | the A6000s are GPU 0 (never touched) and GPU 2, which was reserved for other work and held 39.5 GB at the time; the profile's numbers are `pending M5 a6000-48g` |
| `t4-16g`, `l4-24g`, `a10g-24g` (sm75, sm89, sm86 on a different card) | no such card on the host; profiles are `pending GPU-BUDGET <card>` and need the AWS runs (g4dn, g6, g5) |
| Blackwell (`ot-ptx-sm120` kernels, RTX 50, B200) | no card; no profile file; needs an AWS run (g7e) |
| arm64 (`lite-arm64`, engine CPU build) | no aarch64 host; the engine's CPU Whisper is unmerged (`v080/cpu-w`), so even an x86 CPU engine cannot serve ASR in this tree; the `cpu` profile's values are pending |
| multi-GPU routing (`gpu-scale`, `gpu-split`, two engines) | needs two cards: GPU 1 is the only one this lane may use |
| remote builder capacity (item 9) | not a GPU row; it needs ssh to the arm64 builder (read-only `docker system df`), outside this lane's GPU-1 scope |
| items 1 to 3 (diar-server, OpenSearch ML Commons on aarch64) | no arm64 host; items 2 and 4 name v0.7.0 components (diar-native, CTranslate2) that v0.8.0 removes |
| item 5, `Dockerfile.blackwell` builds on amd64 | buildable here, not run: lanes may not build images (listed for the coordinator's wave) |
| Parakeet rows on this card | the models are not provisioned in the v080w2 root (the engine logs "not provisioned"); `models pull` downloads ~2.5 GB, which this lane did not start |

## The speakrs lease

BITID saw speakrs "use about 770 MiB against a 2593 MB lease". That number is the engine's own warning
(`the model took more or less VRAM than its lease`, `error_bytes -1945108480`, `leased_bytes
2718957568`): 773849088 bytes = 738 MiB. It is taken right after the model loads and after one
one-chunk warm-up call, **before** any arena has grown. It is not the peak. Following the warning's
advice (`fix [models.speakrs-community1.vram]`) would under-lease the model by about 1.4 GiB.

Measured with diarization-only jobs (the `external` family: Whisper never loads) on the card, the
engine process's `nvidia-smi` figure:

| run | idle after start MiB | peak MiB | what it contains |
|---|---|---|---|
| `spk-pcm0-nogender`, ES2004a (1049 s) | 1116 | 2460 | CUDA context + speakrs |
| `spk-pcm0-nogender`, local dev recording (full) (3991 s), and all three together | 1116 | 2592 | the same |
| `spk-pcm0` (gender classifier loaded) | 1532 | 3048 | + gender: 416 idle, 456 at peak |
| `spk-ext` (profile pcm arena 512) | 1532 | 3048 | the arena is not allocated until Whisper uses it |

So the CUDA context is about 378 MiB (idle 1116 minus the 738 loaded), shared by every model and
leased by none (it sits inside the 928 MiB headroom). **speakrs' own peak: 2082 MiB for a 17-minute
file, 2214 MiB for a 66-minute file, the same with three files at once** (the file's audio is the
growth: about 45 MiB per 1000 s of audio, 162 MiB per hour). The profile's 2593 MiB (33 weights + 2560
workspace) is S1's figure, which included the context: against the engine's accounting it carries 17
percent headroom over the 66-minute peak, and covers about 3.4 hours of audio on the measured slope.

**Profile lease now: `weights_mb = 33`, `workspace_mb = 3340` (3373 MiB), measured on the RTX 3080 Ti.**
The 2593 MiB above (33 + 2560) was S1's figure and is superseded. It left out the gender classifier,
which runs beside speakrs on this card and leases nothing (456 MiB at peak, the 3048 versus 2592 MiB
rows above). The full engine, running its role probe (`transcribe_diarize`, then gender) in the
2026-12-08 gate run, logged 3,536,135,420 B taken (3372.3 MiB) against the 3049 MiB lease, with the
other models' leases already subtracted by the lease watch. 33 + 3340 = 3373 MiB is that figure
rounded up. Source: the comment on `[models.speakrs-community1.vram]` in
`engine/config/profiles/rtx3080ti-12g.toml`. The lasting defect is the load-time warning, which
measures at the wrong time and tells the operator to do the wrong thing (see below).

The budget rows earlier in this file ("pinned at start: speakrs 2593 MiB") were measured under the old
lease and are not re-measured here; add 780 MiB to the pinned total to read them against today's profile.

## Engine findings (not fixed here)

1. The load-time lease warning (`ot-engine-server`, `diar::speakrs::real`) compares the lease with the memory after the
   warm-up call, not after the arenas have grown. It prints on every start and recommends a lease 1.4 GiB
   too small. It should measure after a representative batch, or not claim a fix.
2. A refused Whisper load reaches the client as `queue_full` after 30 s, the file's diarization runs
   and is discarded, and nothing in the log says VRAM. It should fail at admission with the lease it
   could not get and the budget it had.
3. `ot-engine config check` accepts budgets under which Whisper can never load (4033 of 5860 "committed");
   it should add the largest lazy lease of the lane shape to the pinned total.
4. The profile's `[models.whisper-large-v3-turbo.vram]` (1545 + 2830 MiB, CTranslate2 era) is not what
   the native backend leases; its lease is `ot_whisper::residency::resident_bytes` of the lane shape
   (between 2967 and 3167 MiB at 8 groups). The tuner lane should replace the row.
5. `profiles/rtx3080ti-12g.toml` still has `reserved_external_mb = 5270`, the v0.7.0 Python worker; with it
   the whole engine cannot run beside speakrs (A3 sets 0 on `int-a3`).
6. `ot_engine_vram_bytes{kind}` and `ot_engine_gpu_memory_used_bytes` read 0 in every run, and
   `ot-engine-server` does not start an `NvmlSampler` (it is exported by `ot-engine-gpu` and used by no
   caller I could find), so the governor never sees the 5 GiB the live stack holds on the card.
7. `engine.toml`'s `tune_volume` defaults to `/models`, which is not writable here: every start logs
   "the tuned GEMM algorithms were not saved" and replans.

## Reproduce

```bash
# engine: see "How the runs were made"; then, per run (the scratch launcher is not committed):
engine_concurrency_probe.py --grpc 127.0.0.1:18731 --http http://127.0.0.1:18730 \
  --secret-file S --gpu 1 --engine-pid PID --audio ES2004a=... --audio IS1009a=... \
  --audio local dev recording (full)=... --group s_ES2004a=ES2004a --group c2=ES2004a,IS1009a --out probe.json
engine_probe_summary.py RUN_DIR      # RUN_DIR holds probe.json and engine.log (RUST_LOG=info,speakrs::timing=trace)
```

The engine logs are not committed (400 KB each at trace level); `summary.json` holds what was read
from them.
