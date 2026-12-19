---
title: "Test matrix: dev-mode integration (stage 2)"
description: "Test matrix: dev-mode integration (stage 2)"
---

Part of [Full Application Test Matrix](./full-test-matrix.md).

## Stage 2 — Dev-mode integration

**~2.5-4h total across four stack cycles.** Each cycle is a separate `./opentr.sh start dev ...`
invocation because the overlay combinations genuinely conflict (see 2B) or because isolating them
keeps a failure attributable to one leg.

### Cycle 2A — baseline + LLM + auth (one stack start, ~90-120 min)

```text
./opentr.sh start dev --with-mock-llm --with-llm-test --with-ldap-test --with-keycloak-test --with-authentik-test
```

These five overlays safely co-run on one stack: each binds a distinct loopback port (mock-llm
`5199`, `--with-llm-test`'s vLLM `5195`, lldap `3890`/`17170` (LDAPS `6360`), Keycloak `8180`, Authentik `9022`),
none of them touches Celery worker scaling or `COMPOSE_PROFILES` (that's Cycle 2B's job), and only
`--with-llm-test` takes a GPU — pinned via `LLM_TEST_GPU_DEVICE_ID`.

⚠️ **`LLM_TEST_VLLM_GPU_UTIL <= 0.45` alone does NOT make the default model fit a 12 GB card — it
does not fit at ALL, at any tested setting** ([#608](https://github.com/attevon-llc/OpenTranscribe/issues/608)).
Measured on an idle 12 GB card (11.62 GiB visible to the container, every other GPU-resident
container stopped first so the *entire* card was free):

- Loading the model's weights alone (`--dtype float16 --quantization awq`, both hardcoded in
  `deploy/compose/dev/docker-compose.llm-test.yml`) consumes **~8.85–9.3 GiB**, independent of
  `--gpu-memory-utilization` — that flag only bounds the *planned* KV-cache pool, never weight
  loading.
- With weights loaded (~9.32 GiB) and the default `VLLM_COMPILE` mode's inductor autotuning then
  running, the engine crashes trying to allocate **another ~1.25 GiB** of scratch
  (`~10.87 GiB in use` when the allocation is attempted) — a floor of roughly **~10.6–10.9 GiB**
  against the 11.62 GiB visible, and this crash is not bounded by `--max-num-batched-tokens`,
  `--max-num-seqs`, or `--max-model-len` either.

So on a host whose only usable GPU has 12 GB, leg 4 (real vLLM) of this cycle is currently **⊘ NOT
MEASURED** — do not spend time chasing a `LLM_TEST_VLLM_GPU_UTIL` value that will fit; none does. Two options,
neither verified yet:

1. Set `LLM_TEST_VLLM_EXTRA_ARGS=--enforce-eager` (compose passthrough added alongside this doc
   fix) to disable `torch.compile`/CUDA graph capture — the standard vLLM VRAM workaround, and the
   escape hatch that did not exist when #608 was measured. This removes the ~1.25 GiB compile
   overhead but was **not** re-measured against a 12 GB card; confirm it actually fits before
   trusting it as the new guidance.
2. Point `LLM_TEST_MODEL` at a smaller model that is known to fit instead.

On a **multi-GPU** host, point `LLM_TEST_GPU_DEVICE_ID` at a larger idle card (the default model is
proven on a 48 GB card; see the compose file header), or sequence the LLM legs (3-4 below) after
the transcription-heavy legs (1-2) finish if only the transcription GPU is available.

Run these legs serially against that one stack. LLM provider and auth method are both
single-valued DB-backed `SystemSettings`, so concurrent legs would race each other's config —
each leg restores its own configuration on exit.

`scripts/test/test-matrix.sh --only 2a` runs legs 1, 2, 3 and 5 of this table as the release `test`
stage, on the legs `release.sh build` made (one gate run per round, on the images that ship):

```text
scripts/release/release.sh test "$(tr -d '[:space:]' < VERSION)"
```

That stage (`scripts/release/60-test.sh`) brings up its own `--fresh` stack with
`--local-images <version>` and runs `run-dev-tests.sh --backend-only --e2e-only --frontend-only
--all-overlays --search-quality` (the same phases as `--full`), then `run-auth-e2e.sh --cleanup
--skip-pki`, plus the first-run wizard e2e (the release journeys run inside the full e2e suite). Run `release.sh build <v>`
first (the stage exits 3 without `legs.tsv`). The leg runs last in stage 2 and needs the dev stack
stopped, because its fresh stack takes the same GPU; `--auto-stop-stack` lets the matrix stop it.
When this round's `status.tsv` already has leg `1.1b` PASS on the same clean commit, the matrix
passes it to the stage as `OT_FRONTEND_PROVEN_BY` and the gate runs without `--frontend-only`
(the `frontend-build` hook of leg `1.1b` ran that check); otherwise the full gate runs.

`run-dev-tests.sh` is what supplies the overlay orchestration (it starts mock-llm / lldap /
keycloak itself, reconciles the `auth_config` rows they need, and restores them on exit), which is
why the leg goes through it rather than calling `run-integration-tests.sh` directly;
`--search-quality` exists on that script specifically so this leg matches row 1 exactly. Leg 3's
chat suites run inside row 2's `run-e2e.sh` with the mock-LLM overlay up. **Row 4 (real vLLM) is
deliberately NOT in that chain** — `--with-llm-test` reserves a real GPU and is excluded from
`run-dev-tests.sh`'s overlay table by design, and on a single 12 GB card the default model does
not fit at any tested setting (#608, above). Run it separately on a multi-GPU host, or with a
confirmed-fitting `LLM_TEST_MODEL`.

| # | Command | Pass criterion |
|---|---|---|
| 1 | `./scripts/test/run-integration-tests.sh --coverage --search-quality --cleanup` | Exit 0; the search-quality phase reports a non-zero collected-test count |
| 2 | `./scripts/test/e2e/run-e2e.sh` | 0 failed. Visual-regression baseline failures must be explicitly triaged before release — never ignored as "known flaky" |
| 3 | `pytest backend/tests/e2e/test_chat.py test_chat_grounding.py test_chat_trace_panel.py` against `mock-gpt`/`mock-echo`/`mock-error`/`mock-reasoning` | Citations resolve, redaction masks apply, SSE completes, each error model surfaces the error it models |
| 4 | Same three files, provider repointed at `http://llm-test-vllm:8000/v1` | Real citations resolve to real segment ids; the local-provider redaction exemption fires (no masking of local-model input). **⊘ NOT MEASURED on a single 12 GB GPU** — the default model does not fit at any tested setting ([#608](https://github.com/attevon-llc/OpenTranscribe/issues/608), see above); run it on a multi-GPU host or a confirmed-fitting `LLM_TEST_MODEL` |
| 5 | `./scripts/test/run-auth-e2e.sh --cleanup --skip-pki` (PKI is Stage 3 only — no dev-mode PKI variant exists) | Per-method summary green; `GET /api/auth/session` returns 200 anonymous afterward, proving config was restored |
| 6 | — | The `RUN_*`-gated security suites (both FIPS modes) already run inside leg 1's `run-integration-tests.sh` — do not re-run them separately here |

### Cycle 2B — GPU scaling (separate stack cycle, mandatory, ~30-45 min)

```text
./opentr.sh stop
./opentr.sh start dev --gpu-scale
```

This is a genuine conflict with 2A, not a convenience separation: `--gpu-scale` sets
`COMPOSE_PROFILES=gpu-scale` and swaps in `deploy/compose/docker-compose.gpu-scale.yml`'s worker topology (N
parallel Celery workers pinned to `GPU_SCALE_DEVICE_ID`), which is additive with none of 2A's
overlays. On a single-GPU host, set `GPU_SCALE_DEVICE_ID` to that GPU and stop `--with-llm-test`'s
vLLM first — both want VRAM.

`./opentr.sh start dev --gpu-scale --gpu-scale-default-worker 0|1` sets `GPU_SCALE_DEFAULT_WORKER`
**after** `.env` is sourced, so it wins where a pre-exported value would be silently overwritten
(`.env` is shared with the live stack and must not be edited). Use `0` when the engine runs on another card so the default `celery-worker` does not consume the `gpu` queue. Only `0` or `1`
are accepted and it requires `--gpu-scale`; misuse exits 2.

Run via `scripts/test/gpu-scale-smoke.sh`. `deploy/compose/docker-compose.gpu-scale.yml` runs exactly ONE celery
process (`gpu-scaled@%h`) with `--concurrency=GPU_SCALE_WORKERS`, so "N workers register in
Flower" was never the right pass criterion — it checks the pool's `max-concurrency` on that one
process instead, plus the optional default worker (`gpu-transcription@%h`) when
`GPU_SCALE_DEFAULT_WORKER=1`. Pass: the `gpu-scaled@*` worker is present in Flower's
`/api/workers?refresh=1` (⚠️ **not** the same URL without `?refresh=1` — that endpoint is a one-shot
snapshot cached at Flower's own process startup and never re-inspects on a timer, so a worker
still starting up when Flower booted is absent from it forever; see
[#609](https://github.com/attevon-llc/OpenTranscribe/issues/609)) with `stats.pool.max-concurrency
== GPU_SCALE_WORKERS`, at least 3 concurrent uploads all reach `completed`, no CUDA OOM string in
`celery-worker-gpu-scaled` logs during the run, and batch wall-clock is less than N times a
single-file baseline.

#### Engine placement under gpu-scale — hardware-gated

The engine is one container shared by every worker topology, so there is no per-topology
sidecar routing to prove any more. What a static check cannot clear is **which card the engine
holds**: `ENGINE_GPU_DEVICE_ID` (default `GPU_DEVICE_ID`, else 1; never GPU 0) is applied by
`deploy/compose/docker-compose.engine-gpu.yml`, and the live proof is
`backend/tests/integration/test_engine_live.py`, `integration`/`gpu`-marked and therefore **never
run in CI**. It takes ground truth by process, not by the `device_ids:` reservation: the engine's
`docker top` pids against `nvidia-smi --query-compute-apps=pid,gpu_uuid`, mapped to nvidia-smi
indices, and fails if the engine holds memory on GPU 0 or on a card other than the configured one.
On the cpu profile it asserts the container carries no device reservation instead.

`--gpu-device N` moves `ENGINE_GPU_DEVICE_ID` with the other device ids. Use the flags, not
exports: `opentr.sh` sources `.env` after your environment, so an exported device id is
overridden, and it prints a warning for each one that lost.

```bash
./opentr.sh start dev --fresh xcard --gpu-scale --port-offset 300 --gpu-device <gpu>

cd backend && POSTGRES_PORT=<offset+5176> BACKEND_PORT=<offset+5174> \
  venv/bin/python -m pytest tests/integration/test_engine_live.py \
  --override-ini="addopts=" -m "integration or gpu" -v
```

The default worker (`celery-worker`, scaled up via `GPU_SCALE_DEFAULT_WORKER=1`) is also
diarize-capable; when it is up beside `celery-worker-gpu-scaled` the broker picks the worker and
the result is unattributable. Stop it with `docker stop` (not a signal) before measuring.

### Cycle 2C — engine readiness (~5 min, can fold into 2A)

The engine is a service of every stack, so Cycle 2A already exercises it; this leg asks the
questions a completed job does not answer. Run:

```text
./scripts/engine/engine-smoke.sh
```

Pass: the container has never restarted, `ot-engine healthcheck --ready` exits 0, every set
`ot-engine models list` names reports `verified`, and on a GPU profile the engine's process
holds non-zero device memory. There is no PyAnnote fallback to rehearse: v0.7.0 has no Python
diarization path, so an engine that is down fails the transcription instead of degrading it.

### Cycle 2D — lite / CPU-only (~20 min)

```text
./opentr.sh stop
./opentr.sh start dev --lite --fresh litecheck --port-offset 200
```

Run via `scripts/test/lite-smoke.sh`. Pass: stack healthy, no `celery-worker-gpu*` container in
`docker ps`, no stack process holding memory on any GPU (`nvidia-smi`). A transcription pass needs
a cloud ASR key — if one isn't configured, record `⊘ NOT MEASURED`, never a pass. Cover `--cpu`
mode with the same script and the same criteria.

⚠️ **This cycle is TOPOLOGY-only — it does not exercise the pipeline.** `lite-smoke.sh` proves the
absence of a GPU worker and of resident GPU memory, and needs a real cloud ASR key to go further
than that. It does **not** upload a file, run ASR, index it, search it, or chat over it. The actual
upload -> ASR -> segments/speakers -> search -> chat pipeline for a lite deployment is covered
with no vendor key required by **Scenario C inside Stage 3's leg `3`**
(`scripts/release-tests/test-lite-mode.sh`) — see that section for what it asserts.
