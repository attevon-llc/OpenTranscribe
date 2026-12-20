# scripts — `run-dev-tests.sh` (quick dev-cycle check)

Moved intact from `scripts/CLAUDE.md` ("Which script to reach for"). Read this before changing or relying on `run-dev-tests.sh`, `run-backend-tests.sh --summary` or the overlay reconciliation.

- **Quick dev-cycle check** — `run-dev-tests.sh --full` (or `--fast`/`--backend-only`/
  `--e2e-only`/`--frontend-only`). Chains `run-integration-tests.sh` → `e2e/run-e2e.sh` →
  `frontend-check.sh` and prints one consolidated pass/fail report with per-phase logs under a
  fresh `/tmp/ot-run-dev-tests.*` dir. **Not** `test-matrix.sh`: this is the fast "does my
  current branch work" loop for ordinary development (minutes), `test-matrix.sh` is the
  exhaustive deployment-mode rehearsal (dev/prod/lite/PKI/GPU-scale/fresh-install/upgrade,
  stages 1-4) run before cutting a release (up to hours). Owns no test logic itself — same
  convention as `test-matrix.sh` below — if a phase needs new behavior, add it to the wrapped
  script. `--fast` swaps the backend phase's `--coverage` for `--e2e-smoke` and skips the full
  e2e phase, for a quicker loop when iterating. Measured `--fast` on this host: ~22 min
  end-to-end, dominated by the integration-marked phase (~9 min of real live-stack roundtrips).
  Mode flags are composable (union their phases). **Overlay auto-orchestration**
  (`scripts/lib/dev-test-overlays.sh`, issue #630): mock-LLM/Keycloak/LDAP test containers
  needed by the requested phase start automatically and tear back down on exit, restoring any
  `auth_config` DB setting they flipped — an overlay already running before the script started
  is left alone. `ldap_enabled` is forced on for the LDAP overlay; `oidc_enabled` is only
  snapshotted and restored, never forced, because OIDC without a configured client is a broken
  login page (`client_id=` in the authorize URL — the deterministic v0.8.0 T1 OIDC red).
  `test_ldap_oidc.py` provisions the Keycloak realm, client and users and configures the app
  itself, and is the one OIDC login suite; for a fresh stack run it with
  `scripts/test/run-auth-e2e.sh --fresh <name>`. `--all-overlays` also brings up
  `--with-watch` (the only `all`-tier overlay; `mock-asr` is `auto`-tier, started
  by the phase that needs them); `--with-gpu-scale` exercises the multi-GPU worker topology
  and auto-skips with a clear message on a single-GPU deployment (never auto-started under any
  other flag); `--no-overlays` is the escape hatch (stack already configured, skip all
  auto-detection); `--list-overlays`/`--dry-run` print the resolved plan without starting
  anything. Every `opentr.sh --with-*` flag is either in the overlay table or explicitly
  exempted with a written reason there — `test_run_dev_tests_overlay_coverage.py` fails the
  build on any flag that's neither. **The engine is not an overlay any more** (v0.8.0): `ot-engine` is a service of
  every stack, so no integration phase needs an extra flag for it, and the gate runs
  `scripts/engine/engine-smoke.sh` FIRST (readiness, verified model sets, device residency on a GPU
  profile, and a real call to every served role through the app's own client code), before
  the backend and e2e phases, which are not started when it fails; `run-integration-tests.sh`
  runs the same smoke before its suites when called alone, and is told by `OT_ENGINE_SMOKE_AT_ENTRY=parent`
  that the wrapper already did; a caller that already ran it against the same stack exports
  the same variable (the release `test` stage does, before its second call), and then the
  wrapper skips it too. **One stack start per run**: the phase overlays, `--with-gpu-scale`'s
  `--gpu-scale` and the pipeline smoke's `--with-llm-test` go into ONE `setup_overlays` call
  (its extra arguments), a single `up --wait` that also waits for vLLM's healthcheck (no
  `/v1/models` poll). `OT_GATE_START_FLAGS` (e.g. `--local-images vX.Y.Z`) is appended to that
  start by `start_stack_or_die`, so a stack started on built images is never rebuilt by it. An engine that is absent is a gate FAILURE, not a skip. `OVERLAY_TEARDOWN_EXEMPT` now holds only `watch` (no container to stop). `compose_project_name()` (now in `scripts/lib/compose-project.sh`, sourced by that file) resolves the live
  stack's actual compose project from a running `postgres` container's label, not
  `basename $REPO_ROOT` — the latter breaks when this script runs from a git worktree
  (`.claude/worktrees/<name>`), since `$REPO_ROOT` then resolves to the worktree's own
  directory name, not the main checkout's. **Three more phases, all STRICT opt-in — never
  included by `--full`/`--fast`, each also a valid phase selector on its own**:
  `--with-gpu-diarization` wraps `run-diarization-gpu-tests.sh` (see its own entry below —
  cargo builds, several minutes, needs an idle GPU); `--with-mutation-tests`
  runs a single-module `run-mutation-tests.sh --module` pass (default module `spans`, override
  with `MUTATION_TEST_MODULE=<module>`; never `--all` through this flag — that's hours, run it
  by hand); `--with-summary-eval` runs `scripts/bench/run-summary-eval.sh --inputs smoke` (one I1
  summary per rule set against the same `--with-llm-test` model; it asserts the arm was applied
  and the output is schema-valid, and measures no verdict; NOT MEASURED until the lead's
  `arms/new.json` exists); `--with-pipeline-smoke` runs `tests/e2e/test_full_pipeline_smoke.py` — the one test
  in the whole suite that pushes a real fixture (`backend/tests/fixtures/media/sample_short.wav`,
  10s of real speech) through real upload -> real WhisperX/diarization -> real search indexing ->
  a real local LLM chat answer, start to finish, and asserts on the result. Every other e2e test
  either checks an upload merely lands in the backend (`test_upload.py`, never waits for
  completion) or drives the UI against a file that was already `status == "completed"` from an
  earlier session. It brings up `--with-llm-test` itself (real GPU-backed vLLM on
  `LLM_TEST_GPU_DEVICE_ID`, default GPU 2) if not already running and stops it again on exit if
  this run started it — same "bring it up, tear it back down" shape as `--with-gpu-scale`, except
  this one *does* revert (cheap to stop, unlike the gpu-scale worker topology). All three need
  the live stack's `.env` and (for GPU diarization) the provisioned speakrs models under `MODEL_CACHE_DIR` — none of these are checked into a fresh git
  worktree, only symlinked in by hand alongside `.env`/`backend/venv`; a worktree missing any of
  them fails the wrapped script's own precondition check (not a bug in the flag itself). GPU diarization
  targets a card through `ENGINE_GPU_DEVICE_ID` (`ENGINE_GPU_DEVICE_ID=2
  ./scripts/test/run-dev-tests.sh --with-gpu-diarization`); `--with-pipeline-smoke` from a cold `llm-test-vllm` — real model load, real
  10s-clip transcription (1 segment, 19 words), real diarization, real search hit on a word
  pulled from the actual transcript, real chat answer from the real model — 3/3 passed (99s),
  llm-test-vllm correctly stopped afterward since this run started it.
- ⚠️ **`run-backend-tests.sh --summary` runs NO tests** — it re-reports
  `/tmp/ot-backend-tests/<checkout-hash>/last.xml` (per-checkout since 2026-11-09). On 2026-09-06
  `test-matrix.sh` leg 1.2, then that command, passed by reading a **986-byte, two-day-old, 5-test**
  artifact from a different commit; the leg now runs the suite itself (`--throwaway-db`).
  `--require-fresh [<sha>]` refuses an artifact with no `last.meta`, from a different commit, or
  older than `OT_SUMMARY_MAX_AGE_S` (default 7200), and the refusal exits 5 (NOT MEASURED), as does
  a missing run. The run path writes `last.meta`
  (`sha=`/`epoch=`) when it publishes.

- **A wave on a throwaway stack goes through `run-dev-tests.sh`, with a durable artifact directory.**
  `scripts/test/run-dev-tests.sh --full --fresh NAME --all-overlays --search-quality --artifacts DIR`
  (`--fresh`/`--project` name the stack; the overlays are started in that project and the DB config
  reconciled there). A bare `--fresh` stack has no mock LLM, mock ASR, identity providers or watch
  overlay, so `run-e2e.sh --fresh NAME` or `run-integration-tests.sh --fresh NAME` called directly skip
  every overlay-gated test and report NOT MEASURED (the 2026-12 W-pre wave: Phase 1 53 skips against 23,
  chat 29 against 2, visual 2 against 0). The e2e phase sets `E2E_PIPELINE_VIEW=1` itself. `--artifacts DIR`
  (or `OT_ARTIFACTS_DIR`, honoured by `run-dev-tests.sh`, `run-integration-tests.sh`, `e2e/run-e2e.sh` and
  `run-backend-tests.sh`; `scripts/lib/artifacts-dir.sh`) keeps the whole wave in one folder:
  `report/` (phase logs), `backend/` (unit.xml, integration.xml, ..., `coverage.xml`, `run.log`), `e2e/`
  (junit, playwright traces, `run.log`), `pipeline-smoke/`, `backend-runs/`. Without it, `/tmp` is used as
  before and is cleaned mid-session. One directory per wave; an explicit `GATE_ARTIFACT_DIR`,
  `E2E_ARTIFACT_DIR` or `OT_TEST_OUT_DIR` still wins. `--dry-run` prints the resolved evidence directories.

- **Test-runner artifacts are per checkout and per run** — `run-backend-tests.sh` writes to `$OT_TEST_OUT_DIR` (default `/tmp/ot-backend-tests`) `/<12-hex hash of the checkout path>/` with `last.{log,xml,meta}` plus `runs/<timestamp>-<pid>.{log,xml}`; `--summary`/`--failures`/`--log` read only THIS checkout's last run (parallel worktrees used to overwrite one shared `last.log`). Newest `OT_TEST_KEEP_RUNS` (10) runs kept per checkout; the end-of-run "Full output:" path is the per-run log.

## Where the backend pytest phases run: the stack's image (default) or the host venv

Since 2026-12-05 every pytest phase of `run-integration-tests.sh` (Unit/API, the FIPS re-run,
integration, gpu-marked, schema drift, search quality, collection determinism) runs **inside
the backend image of the stack under test**, so the gate exercises the Python 3.13, the pinned
packages, the `backend/docker/ffmpeg.sh` ffmpeg and the model caches that ship. The host venv
(3.12, Ubuntu ffmpeg, no GLiNER weights) produced reds no deployment could have: a media
classification test on host ffmpeg, GLiNER weights missing.

```bash
./scripts/test/run-dev-tests.sh --full                       # container (default)
./scripts/test/run-integration-tests.sh --fresh v080t1       # container, image of otfresh-v080t1
./scripts/test/run-dev-tests.sh --backend-only --host-venv   # quick loop on backend/venv; NOT evidence
GATE_GPU_DEVICE=2 ./scripts/test/run-integration-tests.sh    # GPU phases on card 2 (default: the card the stack's engine runs on, else 1; 0 refused)
```

- **Image.** `scripts/lib/gate-container.sh` (`gc_setup`) reads the image the stack's backend
  container was created from (`opentranscribe-backend:latest`, `:otfresh-<name>`), refuses it
  when its `/app/requirements.txt` or `docker/ffmpeg.sh` differ from
  the checkout's (rebuild: `./opentr.sh rebuild-backend`) or when it does not run as your uid,
  and builds `backend/Dockerfile.test --target gate` on it as
  `opentranscribe-backend-test:gate-<base>`. Built **once per gate run**, and skipped when the
  tag's `org.opentranscribe.gate.inputs` label already equals the sha256 of the base image id,
  `Dockerfile.test`, `requirements-test.txt` and `requirements-dev.txt`. The `gate` target adds
  the host tooling roughly a hundred test modules drive (git, docker CLI with compose/buildx
  from `docker:29.9.3-cli`, Node 26 with npm/npx from `node:26-trixie-slim` (the major
  `frontend/.nvmrc` pins, for the guard tests that run the frontend's own eslint/stylelint/knip;
  they need the checkout's `frontend/node_modules`), jq, shellcheck, envsubst, ps, ripgrep, ...)
  plus `pytest-cov`, `import-linter`, `identify`, `ruff`, `mypy`, `mypy-extensions`, `vulture`,
  `grpcio-tools` and `python-slugify` at their `requirements-dev.txt` pins. Two host conventions
  the repo's shell scripts assume are reproduced, since their tests run them with
  `PATH=<stubs>:/usr/bin:/bin` and often `HOME=<tmp>`: `python3` at `/usr/bin/python3` (a link
  to the image's interpreter), and a `.pth` in the interpreter's site-packages naming appuser's
  user site, so a child with another `HOME` still imports PyYAML and the app's packages, as a
  venv does. `LANE_CHECK_PYTHON` / `RERUN_PYTHON` point `lane-check.sh` and `rerun-failed.sh` at
  the image's interpreter instead of the host venv's. Python, app packages and ffmpeg are the
  base image's, untouched. The default target is still the plain diarization test image.
- **What the shipped ffmpeg cannot do.** `backend/docker/ffmpeg.sh` links only the external
  libraries the app uses, so there is no libvorbis, libopus or libvpx and no native
  Vorbis or Opus encoder: the product decodes Vorbis, Opus and VP9 and never encodes them. Test
  media for those is a committed fixture remuxed with `-c copy`
  (`backend/tests/fixtures/ffmpeg_encoders.py`); never widen the shipped ffmpeg for a test.
  **It has no `lavfi` device either**, which a fixture that synthesises its input needs
  (`-f lavfi -i sine=...`). The gate uses the engine's test ffmpeg for that, not a second build:
  `scripts/engine/engine-test-ffmpeg.sh` (the same pinned release and flags as the image's, plus lavfi
  and the fixture components) is run once by `run-integration-tests.sh`, and the shim mounts its
  install read-only and forwards `OT_ENGINE_TEST_FFMPEG`; `tests/fixtures/lavfi_ffmpeg.py` turns
  that into an argv and environment (its `lib/` goes on `LD_LIBRARY_PATH` for that child only,
  never the container). A test that needs lavfi and finds none FAILS.
- **Running.** Each phase calls `scripts/test/gate-container-python.sh` in place of `venv/bin/python`.
  It `docker run`s the gate image with:
  - `--network host`: conftest pins `POSTGRES_HOST=localhost` and probes the stack's
    *published* ports (`MINIO_PORT`, `OPENSEARCH_PORT`, ... as `st_target` exported them), and
    the throwaway-container suites reach their sibling containers' published ports on
    localhost. Joining the compose network instead would break both and change the DSNs from
    host mode. Docker docs, "Host network driver": the container shares the host's network
    stack.
  - `--pid host`: testrun-registry liveness and the `ps`/nvidia-smi readers see host pids.
  - Same-path bind mounts of the checkout, `/tmp` and (from a worktree) the git common dir,
    plus `backend/` at `/app`, as the dev stack does. A path a test hands to `docker run -v`
    therefore names the same file on the host daemon. Junit XML, `.coverage` and
    `$GATE_ARTIFACT_DIR` land on the host where the gate already reads them; an artifact dir
    outside `/tmp` and the checkout is added as one more same-path mount. In a worktree the
    targets of the `.env` and `backend/venv` symlinks are mounted read-only at their own paths,
    so neither dangles (tests read paths under the venv; nothing runs it).
  - The model cache subdirs (`huggingface`, `torch`, `nltk_data`, `sentence-transformers`)
    mounted at `/home/appuser/.cache/*` as the workers mount them. Every mount uses `--mount`, never `-v`: per Docker's bind-mount docs a
    missing source is an error rather than a root-owned empty stub.
  - The docker socket plus `--group-add <its gid>`.
  - The host environment forwarded **by name** (`-e NAME`), so a password is never in argv. The
    exceptions are interpreter and session variables (`PATH`, `HOME`, `VIRTUAL_ENV`,
    `PYTHONPATH`, `CUDA_VISIBLE_DEVICES`, `HF_HOME`, `XDG_*`, `LC_*`, `DOCKER_HOST`, ...).
  - The phase's `nice` carried over as `--cpu-shares`.
  - **The engine, for the live phases only.** The engine publishes no port and the app finds it
    by `OT_ENGINE_URL` + `OT_ENGINE_INTERNAL_SECRET_FILE`, so `run-integration-tests.sh` resolves
    both from the stack's `ot-engine` container (`scripts/lib/gate-engine-env.sh`: the container's
    bridge address, which the host can route to, and the host path of its secret mount) and
    prefixes the integration and gpu-marked phases with them (`ENGINE_ENV`). The shim mounts
    that file read-only at its own path; only the path is ever in argv or the log. The unit and
    FIPS phases run under `UNIT_ENV`, which unsets both: the default test environment has no
    engine, so the "no engine" refusal paths stay reachable and a unit test that needs one
    installs `fake_text_engine`. A test that needs the REAL engine's behaviour (Punkt
    abbreviations, model output) is `integration`-marked and fails, never skips, without one.

  `--dry-run` prints the exact argv and exits 4, so it can never read as a pass.
- ⚠️ **The gate container must never claim to be a stack member.** Compose stamps
  `com.docker.compose.project`/`service`/`version` on every image it builds, and `FROM` inherits
  labels, so the first real container run (2026-12-05) started each phase in a container labelled
  `project=otfresh-v080w2, service=backend`. conftest's stack preflight then failed every phase
  with `WRONG_PROJECT(21) ... container 'tender_kowalevski' is not named otfresh-v080w2-*`. That
  check was right: the run really did contain a foreign container claiming the project, and
  `st_container backend`, `compose-project.sh` and the artifact sweep would all have counted it
  too. Docker cannot delete an inherited label, so `gc_build` overrides every non-empty
  `com.docker.compose.*` label of the base with an empty value. Every reader treats an empty
  project as "not a compose container". `gc_assert_not_a_stack_member` refuses an image that
  still carries one. Containers are named `otgate-<project>-<phase>-<pid>`, which no anchored
  `^<project>-` lookup matches. `scripts/lib/gate-container.sh` and `scripts/lib/compose-labels.sh`
  are part of the build-inputs hash, so a recipe change rebuilds the image.
  **The same holds for every other throwaway container that runs a locally built stack image
  with a plain `docker run`** (the base-image probe in `gc_check_base`, the backup round-trip and
  chown tests, the cold-cache rehearsal, the image-parity probe): each passes
  `cl_blank_label_args` (shell, `scripts/lib/compose-labels.sh`) or `blank_label_args` (Python,
  `scripts/lib/compose_labels.py`, via `tests/fixtures/docker_ops.no_compose_identity`) so it carries no
  compose project or service, and a fixed name the artifact sweep can match. A new
  `docker run <stack image>` in a test or script needs the same two things.
- **GPUs.** Only the two phases that can select `gpu` tests (the live integration lane and
  GPU-marked) get `env OT_GC_GPU=<GATE_GPU_DEVICE>` (unset: the card of the stack's `ot-engine` container, so its process is visible to the placement tests; else 1), which becomes `--gpus "device=N"` (Docker
  docs, "Resource constraints: GPUs"). Every other phase gets no `--gpus` and
  `NVIDIA_VISIBLE_DEVICES=void` (NVIDIA Container Toolkit: runc behaviour even under an
  nvidia default runtime). Any list naming GPU 0 is refused. Inside the container the card is
  ordinal 0.
- **What stays on the host.** The phase-0 / exit test-data sweeps and the `--cleanup` report
  (scripts, not pytest), dependency parity (it compares the venv with the image, which is the
  point), the session-lifetime audit, the mutation ratchet, and the frontend (vitest, eslint,
  svelte-check, vite). **Playwright e2e stays on the host**, by decision: the image has no
  browser, builds no frontend, and `requirements-test.txt` keeps
  `pytest-playwright`/`playwright` out of every container on purpose. Headed runs need the
  host's X display (`DISPLAY=:11`). e2e drives the deployed stack over HTTP and the browser
  against its frontend, so the Python it runs in is not what it measures.
- **Packages the test image carries, and the ones it does not.** `requirements-test.txt` is the
  list: pytest and its plugins, the accuracy scorers (meeteval, pyannote-metrics, scipy),
  `safetensors` (the speaker-bank and oracle files) and `matplotlib` (the paper figures). The
  engine is the only model runtime, so torch and transformers stay out
  (`test_no_removed_ml_package.py`) and Playwright stays on the host. A test that needs one of
  those carries `host_venv_only`: the container runtime deselects it in the unit phase (printed at
  the start of the phase) and in the integration and GPU phases, and the host venv and CI run it.
  The eval-only metric packages (`requirements-eval.txt`, a licence boundary) are in that set;
  a module that only needs a package for a type hint imports it under `TYPE_CHECKING`
  (`tests/e2e/media_matrix.py`).
- **The mutation ratchet phase is a reader, not a measurement.** Phase 7 (`run-mutation-tests.sh
  --check-baseline`, in `scripts/lib/gate-tail-phases.sh`) compares the last 30-90 minute run per
  module, kept in the MAIN checkout's `.mutation/` (`<key>.log` plus a `<key>.meta` of the source
  and test hashes it was measured against), with `scripts/test/mutation-baselines.tsv`. A module whose
  source or test list changed since its run is NOT MEASURED (exit 4), and the phase is NOT MEASURED
  unless every module is measured (a partial pass is refused on purpose). That is the correct
  answer for a tree that changed those files; it is not a harness fault, and no gate run produces
  the evidence (the opt-in `--with-mutation-tests` measures one module). To make the phase
  measure, the coordinator runs the stale modules ONCE on the merged tree, beside the wave and
  never inside a lane (CPU-bound, Postgres and Redis from a `--fresh` stack, no GPU):
  `OT_MUTATION_OUT_DIR=<main checkout>/.mutation ./scripts/test/run-mutation-tests.sh --fresh <name>
  --parallel --modules <the keys the phase named>`, then `--clean`. The 2026-12-07 run named
  `dependencies external_token lifecycle_gates security session spans`
  (last measured 2026-11-29).
- **Unchanged ceilings.** No skip ceiling moved for this. A test that needed a host tool the
  gate image still lacks now skips or fails visibly, and the phase reports NOT MEASURED or red.
  Add the tool to the `gate` target; never raise a ceiling for it.
