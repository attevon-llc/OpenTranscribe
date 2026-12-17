# Shell and tooling inventory (XL-1, R2)

Taken on `fe98b3f40` (branch `hardening/phase-1`), 2026-12-17. Read-only: no script, guard,
baseline or hook changed. Nothing listed here was run; every number comes from static reads of the
tree, ShellCheck 0.12.0 (the `shellcheck-py==0.12.0.1` pin in `backend/venv`) and the two shell
guards with `--empty`. Paths are today's; ROOT-1's `move-map.tsv` maps them. This note feeds SH-1,
SH-2, CLI-1, CTR-3, CTR-4, UPG-2, ROOT-2, FP-4, TST-5, DEP-6, RS-2, RS-5 and SCR-1; XL-3 verifies it.

Guides used: the Google Shell Style Guide (<https://google.github.io/styleguide/shellguide.html>:
errors go to STDERR, a `main` function, function layout), the ShellCheck wiki for SC2329 and SC2317
(<https://www.shellcheck.net/wiki/SC2329>, <https://www.shellcheck.net/wiki/SC2317>), and the
Docker Compose `.env` grammar as `docker compose config` (v5.8.1 here) applies it.

## 0. Proven problems (each has the lane that fixes it)

| ID | Problem | Evidence | Fix | Fixed by |
|---|---|---|---|---|
| F1 | `read_env_value` (shipped: `scripts/common.sh`, its copy in `opentranscribe.sh`, the fallbacks in `scripts/download-models.sh`, `scripts/fix-model-permissions.sh`, `scripts/download-password-blocklist.sh`) disagrees with Compose on a **repeated key** (returns the first, Compose uses the last) and on a **single-quoted value** (returns `'v'` with the quotes, Compose returns `v`). The manager then gates and chowns on a value the containers do not use: the same class as the leading-space `GPU_DEVICE_ID` bug the function's own docstring records. `scripts/demo/demo-*.sh` `env_value` takes the last match and strips `'`, so the shipped readers also disagree with each other. | A `.env` of `DUP=first`, `DUP=second`, `SQ='quoted'`, `export EX=exported`, `HC=5175  # comment` under a one-service compose file: `docker compose config` gives `DUP: second`, `SQ: quoted`, `EX: exported`, `HC: "5175"`; the `common.sh` pipeline gives `first`, `'quoted'`, `exported`, `5175`; the demo pipeline gives `second`, `quoted`. `backend/tests/unit/test_env_value_reader.py` has no repeated-key or single-quote case. | Take the last match and strip one pair of matching `"` or `'` in `common.sh`'s `read_env_value`; add both cases to `test_env_value_reader.py` (red first); then delete the copies (section 3, C1). | SH-1 (`common.sh`, the three shipped fallbacks, the demo pair); UPG-2 (the manager's copy) |
| F2 | The offline installer tells the operator to run `$INSTALL_DIR/scripts/fix-model-permissions.sh`, which the offline package never ships. | `scripts/install-offline-package.sh` `install_models` prints `Or use: $INSTALL_DIR/scripts/fix-model-permissions.sh`; `scripts/build-offline-package.sh` puts only `scripts/common.sh` and the generated `scripts/layout-migration.sh` under `${PACKAGE_DIR}/scripts/`, and the installer copies that folder as is. | Ship `scripts/fix-model-permissions.sh` in the package (it is a `release-manifest.txt` row for online installs) and extend UPG-1's `test_install_closure.py` offline arm to cover files the installers name to the operator. | ROOT-2 (owns the offline builder in phase 2) |
| F3 | `scripts/release/criteria-lib.sh` says 10-preflight and 30-verify "each carried their own copy of this machinery ... So it lives here and every consumer sources it". They still carry it: their own `SEVERITY`/`RECORDED` loading and a `record` whose body equals the library's but for the local colour variables. 13 other stages source the library. | `rg -n 'criteria-lib' scripts/release/10-preflight.sh scripts/release/30-verify.sh` finds nothing; `diff` of the two `record` bodies differs only in the `local RED=... NC=...` line and comment wrapping. | Both stages source `criteria-lib.sh` and drop their copies; `test_release_criteria_wiring.py` runs against them unchanged. | SH-1 (before REL-1 adds its criterion to 10-preflight) |
| F4 | The GPU-worker drain has drifted from the stack. All three copies stop `celery-worker`, `celery-worker-gpu-scaled`, `celery-redaction`, `celery-cpu-worker` as "the CUDA-holding services", but since v0.8.0 only `ot-engine*` holds CUDA; the offline copy also stops `diar-native`, a service no compose file defines any more. No live harm: `ot-engine` carries `stop_grace_period: 30s` itself. | `rg -l '^  diar-native:'` over the compose files finds nothing; `docker-compose.yml` gives `stop_grace_period` to the four celery services and `ot-engine`. | One drain in `scripts/common.sh` naming the engines (or none, if the compose `stop_grace_period` is the whole fix, as its comment says); delete the other two. | SH-1 (`common.sh`, `uninstall-offline-package.sh`); UPG-2 (the manager's fallback) |
| F5 | The Compose floor is enforced by one CLI out of four. `opentranscribe.sh` refuses Compose older than 2.24.0 because `docker-compose.yml` uses `env_file` with `required:`; `setup-opentranscribe.sh` and `scripts/install-offline-package.sh` only check that Compose exists, and `scripts/opentr-offline.sh` checks nothing, so an air-gapped host on an older Compose fails at `start` with a parse error and no remedy. | `OT_COMPOSE_MIN_VERSION` appears only in `opentranscribe.sh`; `rg 'required: false' docker-compose.yml` hits the base file the offline package copies. | One prerequisite check (Compose floor, daemon, NVIDIA runtime) in FP-4's planned `scripts/lib/doctor.sh`, called by the installer, the offline installer and both managers. | FP-4 |
| F6 | ShellCheck 0.12 reports a trap handler as never invoked (SC2329) when the script also calls `exit` (reproduced below with an `exit` as the last line; all 13 affected scripts call `exit`). SH-1's step "delete the functions SC2329 reports" would delete live trap handlers. | Five-line file `cleanup(){ echo bye; }; trap cleanup EXIT; exit 0` gives SC2329; the same file without `exit 0` gives none. Section 7 classifies all 108 baseline findings: none is dead code. | SH-1 deletes nothing on SC2329 alone; each finding gets SUP-1b's verdict (keep with a reasoned directive, or restructure). The `shell_dead_code` baseline cannot reach zero by deletion. | SH-1 with SUP-1b |
| F7 | `opentr.sh` `bench rag` arm: `exit $?` after `bench_rag`, which always exits. The one real SC2317. | `scripts/lib/bench-rag.sh` `bench_rag` ends in `exit $?`. | Delete the line. | CLI-1 |
| F8 | Stale line citations in the manager: four comments in `opentranscribe.sh` cite `release-manifest.txt:52` for the `scripts/common.sh` row, which is now line 74. | `rg -n 'release-manifest.txt:52' opentranscribe.sh` (lines 17, 62, 78, 88). | Cite the row by name, not line. | UPG-2 |
| F9 | The shell-helper guard misses five helper names. `check_shell_helpers.py` counts `die log info ok fail bad print_*`; `err`, `warn`, `step`, `pass` and `command_exists` are the same kind of private copy (section 2) and are not counted, so `scripts/release-tests/isolated-prod-env.sh` (`err`) and `scripts/run-summary-eval.sh` (`step`) have no baseline entry, and `scripts/release.sh` counts 2 of its 4. | `HELPER_NAMES` in the guard; table in section 11, column "Unguarded helper names" (16 files). | Add the five names to `HELPER_NAMES`, re-baseline once with the reason, `--tighten` from then on. | The guard's owner (XL-G's file; the coordinator assigns it), before SH-1 starts |

## 1. Counts (measured)

| Measure | Value | Command |
|---|---|---|
| Tracked shell files | **260** (the plan counted 254): 245 under `scripts/`, 3 at the root, 12 elsewhere | `git ls-files '*.sh'`; no tracked file without `.sh` has a shell shebang |
| Lines | 69,967 | `git ls-files '*.sh' \| xargs wc -l` |
| `scripts/` by folder | top level 86, `lib/` 62, `release-tests/` 35, `release/` 25, `perf/` 7, `e2e/` 7, `pki/` 5, `wn_oracle/` 5, `demo/` 4, `tests/` 3, `live_goldens/` 2, five folders 1 each | `git ls-files 'scripts/**/*.sh'` grouped by second path part |
| Function definitions | 1,751 | `rg -o '^[ \t]*(function[ \t]+)?NAME[ \t]*\(\)'` plus `function NAME {` over the 260 files |
| Names defined in more than one file | **127** (plan: 103) | the definitions above, `sort -u` by (file, name), names with 2+ files. Top: `usage` 40, `main` 19, `die` 10, `print_info` 9, `ok` 9, `print_warning`/`print_header`/`print_error` 8, `print_success` 7, `cleanup` 7, `run` 6, `log` 6, `bad` 6 |
| Shell-helper guard, `--empty` | 32 files, 71 definitions (equals the committed baseline); plus `setup-opentranscribe.sh` 5 on the allowlist | `backend/venv/bin/python scripts/guards/check_shell_helpers.py --empty` |
| Shell dead-code guard, `--empty` | 24 keys, 108 findings (equals the baseline) | `PATH=backend/venv/bin:$PATH backend/venv/bin/python scripts/guards/check_shell_dead_code.py --empty` (the system `shellcheck` is 0.9.0 and the guard refuses it) |
| `# shellcheck disable` directives | 112 in 40 files (plan: 114) | `rg -c '#\s*shellcheck\s+disable'` |
| Files excluded from `shfmt` | 29 (the `exclude:` of the `shfmt` hook) | `.pre-commit-config.yaml`, hook `shfmt` |
| Files over the 1,000-line cap | 9: the 6 in `baselines/file_size.txt` and the 3 on `allowlists/file_size.txt` | section 6 |
| Python embedded in shell | 22 heredocs (`python3 - <<`) in 15 files; 106 `python3 -c` in 33 files | `rg -c` |
| Shipped shell files | 13 `release-manifest.txt` rows plus `scripts/common.sh` (also in the offline package); `setup-opentranscribe.sh` (curl one-liner); 3 offline-package files; 6 run in or build an image | section 11, column "Ships" |

## 2. Logging and exit helpers: who defines each, shipped or not, same output or not

`scripts/lib/log.sh` is the home today: `print_info|success|error|warning` print `[LEVEL] msg` to
**stdout**, `print_header` prints a 40-wide `=` banner, `die` calls `print_error` (stdout) and
exits `${2:-1}`. Its header says no shipped script may source it, and it is not a
`release-manifest.txt` row. Every private `die` prints to stderr where `log.sh` prints to stdout,
so a straight swap changes what callers and tests read. The Google Shell Style Guide puts error
messages on STDERR. **Decision for SH-1, made first:** `die` and `print_error` in `log.sh` move to
stderr (a test pins it), and `log.sh` becomes a manifest row and an offline-package file, so
shipped scripts can source it.

| ID | Helper | Defined in (besides `scripts/lib/log.sh`) | Shipped definers | Same output as `log.sh`? | Home | Fixed by |
|---|---|---|---|---|---|---|
| H1 | `print_info`, `print_warning`, `print_error`, `print_success` | identical to `log.sh` in `scripts/download-models.sh`, `scripts/offline-common.sh`, `scripts/install-offline-package.sh`, `scripts/opentr-offline.sh`, `scripts/uninstall-offline-package.sh` (`download-models.sh` has no `print_success`); `[frontend-check]` tag in `scripts/frontend-check.sh`; emoji style in `setup-opentranscribe.sh`; no-op stubs in `scripts/verify-install-paths.sh` (one line, deliberate silencing) | `download-models.sh` (manifest); `install-offline-package.sh`, `opentr-offline.sh`, `uninstall-offline-package.sh` (offline package); `setup-opentranscribe.sh` (alone) | Yes for the 5 identical copies; no for `frontend-check.sh` (tag), `setup-opentranscribe.sh` (emoji) | `log.sh`, shipped. `frontend-check.sh` keeps its tag through a `log.sh` tag variable, not a copy. `setup-opentranscribe.sh` gets a generated copy (section 5) | SH-1; FP-4 for the installer |
| H2 | `print_header` | 64-wide banner with blank lines, identical in `scripts/build-all.sh` (which sources `log.sh` and then redefines it), `scripts/download-models.sh`, `scripts/offline-common.sh`, `scripts/install-offline-package.sh`, `scripts/uninstall-offline-package.sh`; a `━` banner in `scripts/test-all-auth.sh`; a `═` banner in `setup-opentranscribe.sh` | as H1 | **No**: every copy differs from `log.sh`'s 40-wide banner | `log.sh` adopts the 64-wide form the five copies share (one visible change, to the 6 `log.sh` users' headers); then the copies go | SH-1 |
| H3 | `die` | 9 copies, 9 bodies: `backend/docker/ffmpeg.sh`, `scripts/cleanup-test-leftovers.sh`, `scripts/e2e/styling-ab.sh`, `scripts/e2e/update-visual-baselines.sh`, `scripts/nemo-parity-refs.sh`, `scripts/release-tests/provision-test-media.sh`, `scripts/release/20-bump.sh` (also writes the `--json` verdict), `scripts/run-diarization-gpu-tests.sh`, `scripts/voiceprint-short-clip-eval.sh` | `backend/docker/ffmpeg.sh` (in three images) | **No**: all 9 write to stderr (`log.sh` writes to stdout), each with its own prefix; default exit is 2 in five, 1 in three, `$EXIT_FAIL` in one | `log.sh` `die` on stderr with an optional tag; exit codes passed explicitly where they are not 1. `20-bump.sh` keeps a wrapper that writes its JSON then calls `die`. `backend/docker/ffmpeg.sh` runs in an image without `scripts/`: it keeps its own (CTR-3 decides) | SH-1; CTR-3 for `ffmpeg.sh`; SH-2 for `update-visual-baselines.sh` |
| H4 | Tagged stderr loggers `log`/`ok`/`warn`/`err`/`die` | `scripts/release.sh` `[release]`, `scripts/release/20-bump.sh` `[bump]`, `scripts/release-tests/provision-test-media.sh` `[media]`, `scripts/setup-watch-source-test-data.sh` `[watch-test]` (stdout), `scripts/release-tests/lib/guardrails.sh` `gr_*` `[guardrails]`, the standalone fallback of the same names in `scripts/release-tests/lib/versions.sh` `[versions]`; untagged `info`/`err` identical in `scripts/pki/run-pki-e2e-leg.sh` and `scripts/test-matrix.sh`; `err` in `scripts/release-tests/isolated-prod-env.sh`; `log` variants in `scripts/cleanup-test-leftovers.sh` (writes a file), `scripts/e2e/update-visual-baselines.sh`, `scripts/pki/generate-test-env.sh` (quiet flag) | none | No: same shape, different tag per script | One tagged family in `log.sh` (`OT_LOG_TAG`); `cleanup-test-leftovers.sh`'s file logger is not a print helper and stays | SH-1; SH-2 for `guardrails.sh`, `update-visual-baselines.sh` |
| H5 | Test-harness counters `ok`/`bad`/`fail`/`pass`/`info` | `ok - x`/`FAIL - x` with `pass`/`fail` counters identical in `scripts/tests/test-publish-platforms.sh`, `test-scan-not-a-pass.sh`, `test-verify-apply-mutant.sh`; `PASS`/`FAIL` with `PASS`/`FAIL` counters identical in `scripts/release-tests/selftest-cleanup.sh`, `selftest-rollback-fault-injection.sh`; a third form in `scripts/test-lan-install.sh`; `pass`/`fail`/`info` in `scripts/test-all-auth.sh`, `scripts/verify-install-paths.sh`, `scripts/public-smoke.sh` | none | No: three formats | One `scripts/lib/selftest.sh` (`ok`, `bad`, summary, exit code). Compare first: nothing in `backend/tests` parses these lines today (`rg "ok - "` finds no reader) | SH-1 |
| H6 | `fail` that exits (JSON-aware) | identical in `scripts/gpu-scale-smoke.sh`, `scripts/lite-smoke.sh` | none | Yes (pair) | `log.sh` `die` plus a JSON verdict helper beside it | SH-1 |
| H7 | `command_exists` | identical in `scripts/build-all.sh`, `scripts/install-offline-package.sh`, `scripts/offline-common.sh`, `scripts/security-scan.sh`, `scripts/uninstall-offline-package.sh` | the two offline-package files | Yes | `log.sh` (or a `scripts/lib/host.sh`, shipped) | SH-1; DEP-6 for `security-scan.sh` |
| H8 | `step` | `scripts/run-diarization-gpu-tests.sh`, `scripts/run-summary-eval.sh` | none | No (two bodies) | `log.sh` | SH-1 |
| H9 | `get_dir_size`, `check_root` | `get_dir_size` identical in `scripts/download-models.sh`, `scripts/offline-common.sh`; `check_root` identical in `scripts/install-offline-package.sh`, `scripts/uninstall-offline-package.sh` | `download-models.sh`; the offline pair | Yes | the shipped host helper file of H7 | SH-1 |

Colour constants (`RED`, `GREEN`, ... `NC`) are redefined in most of the 260 files; they go with
the helpers that use them.

## 3. Duplicated concepts (searched by concept, not by name)

| ID | Concept | Implementations | Shipped? | Same behaviour? | One home | Fixed by |
|---|---|---|---|---|---|---|
| C1 | Reading one `.env` value | `read_env_value` in `scripts/common.sh` (strips leading space and an `export` prefix) and its fallback copy in `opentranscribe.sh` (same, pinned by `test_opentranscribe_fallbacks_match_common.py`); fallbacks without that strip in `scripts/download-models.sh`, `scripts/fix-model-permissions.sh`, `scripts/download-password-blocklist.sh` (used only when `common.sh` is absent); `env_value` (last match, strips `'`) in `scripts/demo/demo-reset.sh`, `scripts/demo/demo-upgrade.sh`; `_env_value` via `scripts/lib/env_reader.py` (python-dotenv, real grammar) in `scripts/bulk-processing-cheatsheet.sh`, `scripts/speaker-profiles-backup.sh`; whole-file `source .env` (shell grammar, runs code) in `opentranscribe.sh` `show_access_info`, `cmd_health`, in `scripts/opentr-offline.sh` twice and in `opentr.sh` (`set -a`); raw `grep \| cut` reads in `setup-opentranscribe.sh` (6), `opentranscribe.sh` (secret keys on purpose), `scripts/release-tests/lib/compose-chain.sh` (3), `scripts/release.sh`, `scripts/lib/service-credentials.sh`, `scripts/demo/demo-target.sh`, `scripts/release-tests/test-upgrade.sh` | `common.sh`, the manager, the 3 fallback scripts, the 3 demo files, `service-credentials.sh` | **No** (F1): four grammars | `common.sh` `read_env_value`, corrected to Compose's rule (F1). Shipped scripts source `common.sh` unconditionally (the manifest ships it with them since v0.5.0); dev scripts that already need python3 keep `env_reader.py`. `source .env` in the managers is replaced by reads of the named keys | SH-1; UPG-2 for the manager; ROOT-2 for `opentr-offline.sh` in phase 2 |
| C2 | NVIDIA runtime / GPU detection | `docker_runtime_has_nvidia` (tri-state 0/1/2, three tries) identical in `opentr.sh` and `setup-opentranscribe.sh` (hand copy, "MUST MOVE TOGETHER", no parity test); `detect_nvidia_runtime` (two-state, a daemon error reads as CPU) and `nvidia_gpu_offer_available` in `opentranscribe.sh`; `nvidia-smi -L` on the host in `scripts/opentr-offline.sh` (the driver, not the container toolkit); `nvidia-smi` plus a `dpkg`/`rpm` toolkit check in `scripts/install-offline-package.sh`; `detect_nvidia_gpu`/`check_gpu_support` in `setup-opentranscribe.sh`; `engine_check_gpu` in `scripts/lib/engine-overlay.sh`; 29 files call `nvidia-smi` | setup, manager, offline pair | **No**: three rules (Docker runtime, host driver, driver plus package) | One tri-state probe in a shipped lib (FP-4's `scripts/lib/doctor.sh`); the installer gets a generated copy (section 5) | FP-4; CLI-1 drops `opentr.sh`'s copy |
| C3 | GPU device choice | `select_gpu_device` in `setup-opentranscribe.sh` and `scripts/install-offline-package.sh` (two bodies, different prompts); `scripts/lib/gpu-device.sh` (dev, `opentr.sh`) | setup, offline installer | No | `doctor.sh` beside C2 | FP-4 |
| C4 | Draining GPU workers on stop | `ot_drain_gpu_workers` in `scripts/common.sh`, the manager's fallback, `scripts/uninstall-offline-package.sh` (adds `diar-native`); `ot_drain_gpu_workers_by_container` in `opentr.sh` | yes | No (F4) | `common.sh` (F4) | SH-1; UPG-2; CLI-1 |
| C5 | Building the compose `-f` chain | `get_compose_files` and `compose_overlay_*` in `opentranscribe.sh`; `add_*_overlay`, `overlay_field`, `fresh_compose_chain` in `opentr.sh` and the `scripts/lib/*-overlay*.sh` files; `build_compose_files` in `scripts/opentr-offline.sh`; the overlay lists of `setup-opentranscribe.sh`, `scripts/install-offline-package.sh`, `scripts/uninstall-offline-package.sh`; test mirrors `cc_expected_*` in `scripts/release-tests/lib/compose-chain.sh`, `resolve_chain` in `scripts/validate-deployments.sh`, `uv_chain` in `scripts/release-tests/lib/upgrade-variants.sh` | yes | No: each CLI holds its own overlay rules | `deploy/compose/overlays.tsv` (structural decision 8), read by both CLIs | ROOT-2, then FP-4 |
| C6 | Waiting for health | `docker compose up --wait` in 8 files (`common.sh` `verify_stack_health`, `opentranscribe.sh`, `opentr.sh`, `scripts/run-dev-tests.sh`, `scripts/demo/demo-reset.sh`, `scripts/pki/run-pki-e2e-leg.sh`, `scripts/release-tests/isolated-prod-env.sh`, `scripts/release-tests/lib/demo-leg.sh`); hand-written `curl /health` + `sleep` loops in `opentr.sh` (`wait_for_bench_backend_health`, `check_health`), `opentranscribe.sh` (`cmd_health`, `perform_phased_restart`), `scripts/seed-fresh-deployment.sh`, `scripts/run-dev-tests.sh`, `scripts/e2e/styling-ab.sh`; `wait_for_http`/`wait_for_port` in `scripts/run-auth-e2e.sh`; `ac_wait_for_health`/`ac_wait_for_frontend` in `scripts/release-tests/lib/api-client.sh`; `cmd_health` in `scripts/opentr-offline.sh` | yes | No: the compose healthchecks are the truth for `up --wait`; the curl loops each pick their own URL, timeout and interval | `docker compose up --wait --wait-timeout` for "the stack is up"; one `wait_for_http URL TIMEOUT` in `scripts/lib/` for the probes that need a URL | SH-1; CLI-1 for `opentr.sh`; UPG-2 for the manager |
| C7 | Port checks | `port_open` via `/dev/tcp`, identical in `scripts/run-integration-tests.sh`, `scripts/run-mutation-tests.sh` (no timeout); a host-argument variant in `scripts/e2e/run-e2e.sh`; a `timeout 2` variant in `scripts/run-auth-e2e.sh`; `fresh_port_in_use`/`ot_port_holder_is_ours` in `opentr.sh`; `gr_check_ports_free` in `scripts/release-tests/lib/guardrails.sh`; `scripts/lib/stock-port-owners.sh`; `/dev/tcp`, `ss`, `lsof` probes in `scripts/test-matrix.sh`, `scripts/release/60-test.sh`, `scripts/e2e/styling-ab.sh` | no | Nearly (the timeout differs) | `port_open HOST PORT` with `timeout` in a `scripts/lib/` file | SH-1; CLI-1; SH-2 for `guardrails.sh` |
| C8 | Secret generation | credentials: `setup-opentranscribe.sh` (openssl, then python3 `secrets`, then `/dev/urandom`), `scripts/install-offline-package.sh` (openssl only), `scripts/release-tests/test-upgrade.sh` and `scripts/release-tests/lib/env-template.sh` (tests); MinIO KMS key `ensure_minio_kms_secret` in `common.sh`; engine secret (32 random bytes, hex, 0600) in `opentranscribe.sh` `ensure_engine_secret`, `scripts/opentr-offline.sh` `ensure_engine_secret`, `scripts/lib/engine-overlay.sh`, `setup-opentranscribe.sh`, `scripts/install-offline-package.sh` | yes | Same bytes; the offline installer has no fallback when openssl is missing | `common.sh` (`ot_random_hex N`, `ensure_engine_secret`); setup gets a generated copy | SH-1; FP-4 for setup; ENV-3 for the `.env` writer |
| C9 | Version comparison | inline `printf \| sort -V \| head -1` 4 times in `opentranscribe.sh` (`ot_compose_version_ok` and three tag checks), twice in `scripts/verify-install-paths.sh`; `ver_lt` in `scripts/release-tests/lib/versions.sh` | manager | Yes (all `sort -V`) | `ver_lt` moves to a shipped lib; the inline idioms call it | SH-1; UPG-2 |
| C10 | Prerequisite checks | `check_docker` in `scripts/common.sh` and `scripts/docker-build-push.sh` (two bodies); Docker/Compose checks in `setup-opentranscribe.sh` `check_prerequisites`, `scripts/install-offline-package.sh`, `ot_compose_version_ok` in the manager; `preflight_checks` in `scripts/build-all.sh`, `scripts/build-offline-package.sh`, `scripts/build-windows-installer.sh` | yes | No (F5) | `doctor.sh` | FP-4; CTR-4 for the build script |
| C11 | Model-cache ownership | `fix_model_cache_permissions` in `common.sh` and the manager (two bodies: the manager ignores an exported `MODEL_CACHE_DIR` and prints in colour; pinned "behaviourally identical" by `test_fix_model_cache_permissions_parity.py`, which does not see the export difference); `scripts/fix-model-permissions.sh`; inline `chown -R 1000:999` in `scripts/install-offline-package.sh`; `CONTAINER_UID_GID` set in `common.sh`, the manager and `fix-model-permissions.sh` | yes | No | `common.sh` | SH-1; UPG-2 |
| C12 | Hostname and LAN address | `ot_is_valid_hostname`, `ot_detect_lan_ip` identical in `common.sh`, the manager (fallback) and `setup-opentranscribe.sh`; `ensure_env_permissions` identical in `common.sh` and setup; `resolve_default_branch` in the manager and setup (two bodies) | yes | Yes except `resolve_default_branch` | `common.sh`; setup gets generated copies | SH-1; FP-4; UPG-2 |
| C13 | Stack lifecycle commands | `cmd_start`, `cmd_stop`, `cmd_restart`, `cmd_status`, `cmd_logs`, `cmd_shell`, `cmd_health`, `cmd_clean`, `show_help`, `ensure_engine_secret` in both `opentranscribe.sh` and `scripts/opentr-offline.sh`, all with different bodies | both | No | Decision needed: the offline package ships `opentranscribe.sh` with an offline mode, or `opentr-offline.sh` sources the manager's command modules. Until then the two drift by construction | ROOT-2 decides in phase 2; FP-4 |
| C14 | Offline and Windows package builders | `preflight_checks`, `setup_directories`, `extract_infrastructure_images`, `extract_docker_images`, `download_models`, `copy_configuration`, `finalize_package` in both `scripts/build-offline-package.sh` and `scripts/build-windows-installer.sh`, all different bodies, although both source `scripts/offline-common.sh` for exactly this | no (they build shipped packages) | No | `scripts/offline-common.sh` | ROOT-2 (builder), SH-1 |
| C15 | Release-test scenario scaffolding | `phase_done`, `phase_check` identical in `scripts/release-tests/test-fresh-install.sh`, `test-lite-mode.sh`, `test-upgrade.sh`; `phase` identical in the first two; `phase_00_preflight`, `phase_01_build_local_images`, `phase_02_run_one_liner`, `phase_04_start_stack`, `phase_05_wait_for_health`, `ensure_secrets_file`, `ensure_live_deployment_stopped`, `_init_report` in two or three of them with different bodies | no | Partly | `scripts/release-tests/lib/scenario.sh` (the `lib/` pattern is already there) | SH-1 (fresh-install, lite-mode); SH-2 (test-upgrade) |
| C16 | Release-stage verdicts | `record` (F3); `fail_out` in `scripts/release/70-tag.sh` and `95-finish.sh` (two bodies); `record` in `scripts/smoke-container-free.sh` (unrelated, same name) | no | F3 | `scripts/release/criteria-lib.sh` | SH-1 |
| C17 | JSON in shell | 106 `python3 -c` one-liners in 33 files, most parsing JSON (`scripts/speaker-profiles-backup.sh` 6, `scripts/release-tests/lib/api-client.sh` 6, `scripts/gpu-scale-smoke.sh` 5); 22 Python heredocs in 15 files, the largest `assert_corpus_is_the_seed` in `scripts/e2e/update-visual-baselines.sh` (about 200 lines) | some | n/a | A heredoc over about 20 lines becomes a `.py` module beside the script (SCR-1's rules apply to it); JSON field reads go through one helper | SH-1; SH-2 for `update-visual-baselines.sh` |
| C18 | Demo host helpers | `run` identical in `scripts/demo/demo-reset.sh` and `demo-upgrade.sh`; `env_value` (C1) | yes (optional rows) | Yes for `run` | `scripts/demo/demo-target.sh`, already shipped beside them | SH-1 |

The remaining names on the 127 list need no change: per-script entry points (`usage` 40, `main`
19, `show_help` 4, `show_usage` 3, `parse_args`, `cleanup` 7, `teardown`, `provision`, `run_*`,
`check_preconditions`, `check_verdict`, `cmd_run`, `print`, `interactive_setup`, `audio_root`);
test stubs that replace a sourced function on purpose (`scripts/tests/test-scan-not-a-pass.sh`: 15
names; `scripts/release-tests/selftest-feature-checks.sh`: the 7 `fc_*` and `ver_alembic_head`;
`scripts/tests/test-publish-platforms.sh`: `engine_run`); the generated, tested copy of
`scripts/lib/release-verify.sh` inside `setup-opentranscribe.sh` (17 names, kept equal by
`scripts/release/signing-keys.sh sync` and `test_release_signing_verify.py`); and
`engine-cargo-hook.sh` against `engine-spikes-gate.sh` (`run_fmt`, `run_clippy`, `run_deny`,
`run_doc`, `run_shear`, `run_test`), which RS-2 resolves by deleting the spikes gate.

## 4. Shipped scripts and what they may source

A shipped script may source only shipped files. Today that holds: no manifest row sources
`scripts/lib/log.sh`. The three shipped scripts that need `read_env_value` (`download-models.sh`,
`fix-model-permissions.sh`, `download-password-blocklist.sh`) source `common.sh` when it is
present and keep a fallback copy otherwise. Those three are manifest rows downloaded together with
`common.sh` (a row since v0.5.0: `git show v0.5.0:release-manifest.txt`), so their fallbacks are
reachable only in a damaged install: SH-1 makes the sources unconditional, with a clear error when
the file is missing, and deletes the fallbacks.

The manager is different. The documented 0.6.x to 0.7.0 upgrade
(`docs-site/docs/operations/upgrading-to-0-7-0.md`, step 3) has the user fetch the new
`opentranscribe.sh` **alone** and run `update-full` on top of the old install's files. Until
`update_full_download_and_hand_over` has downloaded, verified and exec'd the new rows, the new
manager runs beside the **old** `common.sh`, and because its fallbacks are `declare -F` guarded,
the old definitions win over its own copies (an install older than v0.5.0 has no `common.sh`
and gets the fallbacks). So the manager must carry exactly what `cmd_update_full` runs before the
handover: `check_environment`, `resolve_config_ref` (with `read_env_value` and
`resolve_default_branch`), the signature and downgrade checks, the Compose floor and the download.
Everything after the handover finds every new row present. UPG-2 keeps those fallbacks (unguarded,
so the new code wins), deletes the rest, and proves it with UPG-1's Scenario B from v0.6.0 and
v0.6.1. New rows SH-1 needs in phase 3a: `scripts/lib/log.sh`, and the files it splits out of
`common.sh` (section 6).
The offline package copies files by hand in `scripts/build-offline-package.sh`, so each new row is
also a copy there (ROOT-2) and a case of UPG-1's `test_install_closure.py`.

## 5. The three root CLIs

| File | How it reaches a user | Must carry by design | Can come from `scripts/lib/` |
|---|---|---|---|
| `setup-opentranscribe.sh` (2,723 lines) | Alone, by `curl \| bash`; it then downloads the manifest rows | Everything it runs before the download: its own log helpers, argument and prompt handling, Docker/Compose/GPU probe, `.env` writer and secret generation, the signature verifier, the manifest download | Nothing at run time. But its copies need not be hand-kept: the `release-verify` block is already **generated** between `BEGIN`/`END` markers and checked by `test_release_signing_verify.py`. The same mechanism should embed the log helpers (H1, H2), the NVIDIA probe (C2), `ot_is_valid_hostname`, `ot_detect_lan_ip`, `ensure_env_permissions` (C12) and the secret helper (C8) from their `scripts/lib/` homes. Today `docker_runtime_has_nvidia` is a hand copy with no test |
| `opentranscribe.sh` (2,591 lines) | A `release-manifest.txt` row, installed beside `scripts/common.sh` by the installer and by update-full; **and** fetched alone by the user in the documented 0.6.x to 0.7.0 upgrade (section 4) | The dispatcher, the help text, everything `cmd_update_full` runs before the handover (section 4), and the layout migration (which `build-offline-package.sh` extracts by markers) | Everything that runs after the handover: it already sources `common.sh`, `service-credentials.sh`, `stale-env-values.sh` and `release-verify.sh`. The fallbacks not needed before the handover, and its own `fix_model_cache_permissions`, go |
| `opentr.sh` (3,770 lines) | Dev checkout only | Nothing: it sources 18 files already | All of it except a dispatcher (CLI-1, section 6) |

## 6. Oversize shell files and the allowlist

Cap: 1,000 lines for `.sh` (`scripts/guards/check_file_size.py`, `CODE_CAP`). Proposed modules
are by concern, named by the functions they take; each split moves code verbatim first.

| ID | File (lines) | Concerns today | Modules | Fixed by |
|---|---|---|---|---|
| S1 | `opentr.sh` (3,770) | help; hardware and compute mode (`docker_runtime_has_nvidia`, `detect_and_configure_hardware`, `apply_compute_mode`); overlays (`add_*_overlay`, `overlay_*`); fresh deployments (`fresh_*`, about 900 lines); ports (`ot_compose_project`, `ot_port_holder_is_ours`, `fresh_port_in_use`, `preflight_ports_or_die`); data paths (`resolve_data_paths`, `write_live_data_markers`, `print_data_paths`, `chown_watch_folder`); options (`parse_stack_options`); `start_app` (668 lines alone); `reset_and_init` (273); restart (`restart_*`); stop and purge (`ot_drain_gpu_workers_by_container`, `ot_rm_anonymous_volumes`, `stop_all_containers`, `remove_system`, `purge_system`); health (`wait_for_bench_backend_health`, `healthcheck_all`, `check_health`); the dispatcher with the bench arms (lines 3300 to 3770) | `scripts/cli/help.sh`, `hardware.sh` (probe from C2's lib), `overlays.sh` (then ROOT-2's table), `fresh.sh`, `ports.sh`, `data-paths.sh`, `options.sh`, `start.sh` (split again: `start_app` is itself over the function size a reader can hold), `reset.sh`, `restart.sh`, `stop.sh`, `health.sh`, `bench.sh`; `opentr.sh` keeps `main` and the dispatcher | CLI-1 |
| S2 | `scripts/docker-build-push.sh` (1,266) | preflight (`check_docker`, `check_docker_login`, `detect_changes`); scan (`update_security_tools`, `assert_components_scannable`, `assert_platform_table_matches_scan_components`, `run_security_scan`, `evaluate_scan_statuses`, `run_parallel_scans`, `scan_only`); platforms (`list_platforms`, `effective_platforms_for_target`, `build_platforms`, `assert_local_mode_is_single_platform`, `build_platform_list`); build arguments (`build_cache_args`, `build_output_flag`, `build_tag_args`, `build_leg_tag`, `build_*_identity_args`, `build_announce`, `component_repo`); publish (`assemble_capability_index`, `sign_pushed_images`); tag clean-up (`cleanup_old_tags`, `delete_tag`); `main` and an inline block of about 120 lines after `return_early_if_missing` | `scripts/lib/build-scan.sh`, platforms into the existing `component-platforms.sh`, build arguments into `component-builds.sh` and `build-identity.sh`, signing into `image-signing.sh`, `scripts/lib/build-tags.sh`; `check_docker` from C10's lib | CTR-4 |
| S3 | `scripts/release-tests/test-upgrade.sh` (2,820) | argument parsing (lines 191 to 268); multi-hop dispatch (`_ot_hop_assertion_counts`, `_ot_dispatch_multi_hop_upgrade`); scaffolding (C15); FROM-stack preparation (`phase_00` to `phase_05`, `phase_03_prepare_v033_compose` 150 lines); snapshots (`snapshot_state`, `_capture_minio_etags`); manager staging (`_stage_manager_at`, `_manager_source_for`, `_replay_release_manifest`); backup and swap (`phase_06b`, `phase_07`); assertions (`phase_10_assert_and_report` 225 lines, `phase_11*`); rollback (`phase_12` to `phase_17`, about 900 lines) | `lib/scenario.sh` (C15), `lib/upgrade-args.sh`, `lib/upgrade-hops.sh`, `lib/upgrade-from-stack.sh`, `lib/upgrade-snapshot.sh`, `lib/upgrade-manager.sh`, `lib/upgrade-assert.sh`, `lib/upgrade-rollback.sh`; the script keeps the phase order | SH-2 (after UPG-1) |
| S4 | `scripts/fetch-rag-eval-data.sh` (1,219) | dataset table (`DATASETS`, `META`, lines 142 to 309); multilingual table (310 to 564); arguments; licence guard; archive helpers (`sha_of`, `verify_archive`, `download_archive`, `extract_archive`); main loop; multilingual arms (`ml_*`); BEIR extract; four manifest writers | The two tables become data files (TSV beside the script, read once), which removes about 420 lines; `lib/rag-eval-archive.sh`, `lib/rag-eval-multilingual.sh`, `lib/rag-eval-manifests.sh` | SH-2 |
| S5 | `scripts/release-tests/lib/guardrails.sh` (1,112) | logging (H4); exit checks (`gr_run_exit_checks`, `gr_register_exit_check`); project, root, name and volume checks; ports (C7); disk; confirmation; `gr_cleanup` (190 lines); stale stock volumes and holders; probe image; live markers; image provenance (`gr_assert_image_is_the_code_under_test`); repo `.env` and backup fingerprints | `guardrails-names.sh`, `guardrails-cleanup.sh`, `guardrails-volumes.sh`, `guardrails-provenance.sh`, `guardrails-fingerprints.sh`; `guardrails.sh` keeps `gr_preflight` and sources them | SH-2 |
| S6 | `scripts/e2e/update-visual-baselines.sh` (1,022) | usage and arguments; surface and port derivation; stack safety asserts; capture stack start, stop, destroy, rebuild; `assert_corpus_is_the_seed` (about 200 lines of Python heredoc, C17); snapshot and restore of baselines; capture; report; verdict | `assert_corpus_is_the_seed` to a `.py` module; `scripts/e2e/lib/capture-stack.sh`, `scripts/e2e/lib/baseline-files.sh`; the script keeps `main` | SH-2 |

Allowlist review (`scripts/guards/allowlists/file_size.txt`, which plan 15 gives to XL-1):

| File | Allowlisted at | Today | Reason given | Verdict |
|---|---|---|---|---|
| `setup-opentranscribe.sh` | 3,068 | 2,723 | Downloaded and run alone | **Holds.** Keep; lower the number to today's size so it cannot regrow 345 lines unseen. Its copies become generated blocks (section 5) |
| `opentranscribe.sh` | 2,913 | 2,591 | "user-downloaded installer kept as one self-contained file" | **Holds only for the part before the handover.** The user fetches it alone in the 0.7.0 upgrade, so the pre-handover closure (section 4) must stay in the file. The rest runs after `update_full_download_and_hand_over` has fetched and verified every row, and already sources four of them, so it can be `scripts/manager/*.sh` rows. Split, then remove the entry; until then lower the number to 2,591 |
| `scripts/common.sh` | 1,898 | 1,774 | "shipped with every install via release-manifest.txt, so it stays one file" | **Does not hold.** The manifest already ships four `scripts/lib/` files beside it. Split by concern into shipped rows, `common.sh` sourcing them: `lib/env.sh` (C1, `ensure_env_permissions`), `lib/host.sh` (`check_docker`, `host_architecture`, `effective_deployment_mode`, C12), `lib/model-cache.sh` (C11, `create_required_dirs`, `fix_pipeline_scratch_permissions`), `lib/secrets.sh` (C8), `lib/pg-restore.sh` (`pg_*`), `lib/stack-health.sh` (`compose_run_migrate`, `verify_stack_health`, one-shot tidy-up, C4), `lib/voiceprint-backup.sh` (`voiceprint_*`, `os_*`), `lib/backup.sh` (`backup_database`, `restore_database`). Each is a manifest row and an offline-package copy (section 4) |

The fixing items for the two splits: SH-1 for `common.sh` (phase 3a, with the manifest rows),
before CTR-3 edits its image names; UPG-2 or a later manager item for `opentranscribe.sh`, which
the coordinator names (SH-1 does not touch the manager).

## 7. Dead-code baseline review (SC2329, SC2317)

All 108 findings were read against the source. None is dead code.

| Kind | Findings | Files |
|---|---|---|
| Trap handler in a script that also calls `exit` (F6), and the functions only it calls | 17 | `scripts/benchmark_transcription.sh` `stop_log_followers`; `scripts/check-image-hygiene.sh`, `scripts/e2e/styling-ab.sh`, `scripts/mypy-hook-negative-control.sh`, `scripts/validate-deployments.sh` `cleanup`; `scripts/pki/run-pki-e2e-leg.sh` `teardown_stack`; `scripts/release-tests/isolated-prod-env.sh`, `scripts/run-summary-eval.sh` `teardown`; `scripts/release-tests/test-cold-model-download.sh` `stop_own_containers`; `scripts/release/60-test.sh` `teardown_fresh`; `scripts/release/65-rehearse.sh` `restore_live_stack` and `teardown_scenario_stack_on_interrupt` (called from it); `scripts/release/85-smoke.sh` `restore_dev_stack_after_smoke`, `smoke_exit`; `scripts/run-auth-e2e.sh` `cleanup_on_exit` and the two it calls (`restore_admin_local_auth`, `print_summary`) |
| Phase function called by name (`phase NN fn` runs `"$fn"`), and the helpers only they call | 57 | `scripts/release-tests/test-upgrade.sh` 31, `test-lite-mode.sh` 14, `test-fresh-install.sh` 12 |
| Callback passed by name | 3 | `scripts/run-dev-tests.sh` `_rdt_exit_cleanup`, `scripts/run-integration-tests.sh` `_rit_remove_scratch` (to `tds_sweep_at_exit`); `scripts/fetch-rag-eval-data.sh` `ml_fetch_one` (`export -f`, then `bash -c`) |
| Test stubs replacing a sourced function, and the helpers only they call | 29 | `scripts/tests/test-scan-not-a-pass.sh` 16, `scripts/release-tests/selftest-feature-checks.sh` 13 |
| SC2317, unreachable | 2 | `opentr.sh` line 3732 `exit $?` (truly unreachable: F7); `scripts/release-tests/lib/test-runs-dir.sh` `return 1 2>/dev/null \|\| exit 1` (the sourced-or-run idiom: false) |
| Commands to re-count | | `shellcheck --severity=info --include=SC2329,SC2317 --format=json1 -x <the 24 files>` with the pinned binary; for each function, `rg -nw NAME FILE` for its `trap`, `phase`, `export -f` or callback use |

So the `shell_dead_code` baseline shrinks by one (F7) through deletion. The other 107 each need a
verdict from SUP-1b (a `# shellcheck disable=SC2329` with the reason, or a restructure such as
dropping the final `exit` where it only repeats the status), applied by the owner of each file.

## 8. Python tooling under `scripts/`

480 Python files outside `scripts/guards/` (44 there). Compared by function name and AST body
against `backend/app` and against each other.

| ID | Finding | Where | Home | Fixed by |
|---|---|---|---|---|
| P1 | No tool copies a backend function body exactly (0 identical ASTs among 247 shared names; the shared names are generic, `_call`, `_fail`, `_key`) | `scripts/**/*.py` against `backend/app/**/*.py` | n/a | none |
| P2 | Cosine similarity re-implemented in `scripts/verify-embedding-models.py` `_cosine`; the backend itself holds two (`services/embeddings/parity.py`, `services/chat/retrieval_cache.py`, which BE-1 owns). The kNN score conversion is not copied: `scripts/live_goldens/gen_voiceprint.py` imports `app.utils.cosine_space`, and `scripts/voiceprint-backup.py` (shipped) states why it does not apply | as named | one backend `cosine` helper (BE-1's call); the tool imports it or keeps a reasoned copy because it runs on the host | SCR-1 after BE-1 |
| P3 | Sixteen tools log in to the API on their own | `def login`/`get_auth_token`/`authenticate`/`_login` in `scripts/stack_app/client.py`, `scripts/e2e_bench/backend_api.py`, `scripts/bench_parallel/backend_api.py`, `scripts/cleanup_test_data/api.py`, `scripts/perf/load/personas_base.py`, `scripts/benchmark_upload_baseline.py`, `scripts/chat_probe/stack_state.py`, `scripts/soak_seed_audio.py`; inline `/api/auth/token` calls in `scripts/update-a11y-baseline.py`, `scripts/playback-load-test.py`, `scripts/run_benchmark.py`, `scripts/voiceprint_upgrade_rehearsal/stack.py`, `scripts/demo/generate_demo_conversations.py`, `scripts/release/warm_frontend.py`, `scripts/perf/load/routes.py`, `scripts/perf/query-review/drive.py` | `scripts/stack_app/client.py` `login` | SCR-1 |
| P4 | Seven function bodies copied between tools | `_stack_target` (3: `scripts/bench_common.py`, `scripts/cleanup-test-users.py`, `scripts/dev-test-auth-config.py`); `main` (`scripts/engine-asr-runs.py`, `scripts/stack-app-runs.py`); `fmt_duration` (`scripts/bench_parallel/formatting.py`, `scripts/benchmark_projection.py`); `collect_vram_profile`/`collect_vram_data` (`scripts/bench_parallel/runner.py`, `scripts/e2e_bench/stages.py`); `sha256_file` (`scripts/speaker_bank/store.py`, `scripts/wn_oracle/wn_common.py`); `resolve_user_id` (`scripts/rag_bench/corpus.py`, `scripts/reindex_eval_corpus.py`); `_sibling_module` (`scripts/spacy_oracle/dump_pipeline.py`, `dump_tokens.py`) | one module each (`scripts/lib/stack_target.py` for the first; `scripts/bench_common.py` for the bench ones) | SCR-1 |
| P5 | Four tools read `.env` with python-dotenv directly, beside `scripts/lib/env_reader.py` | `scripts/check-schema-drift.py`, `scripts/cleanup_test_data/settings.py`, `scripts/cleanup-test-users.py`, `scripts/dev-test-auth-config.py` | `scripts/lib/env_reader.py` gains an importable `read_env(path)`; same grammar, so no behaviour change | SCR-1 |
| P6 | Database URLs built in six tools | `psycopg.connect`/`create_engine` in `scripts/cleanup_test_data/planes.py`, `scripts/cleanup_test_data/cli.py`, `scripts/cleanup-test-users.py`, `scripts/dev-test-auth-config.py`, `scripts/lib/mutation_isolation.py`, `scripts/pii_oracle/v070_analyzer.py` | one connection helper in `scripts/lib/` beside `stack_target.py` | SCR-1 |

Command: an AST pass over `git ls-files 'scripts/**/*.py'` (minus `scripts/guards/`) and
`backend/app`, comparing top-level function names and `ast.dump` of their bodies; the login and
`.env` greps are the `rg` patterns named in each row.

## 9. Shell files outside `scripts/` (15)

| File | What runs it | Fixed by | Note |
|---|---|---|---|
| `opentr.sh` | developers | CLI-1 | S1, F7 |
| `opentranscribe.sh` | installed manager | UPG-2 (then FP-4, ENV-3, CTR-3 for their parts) | sections 4, 5; F8 |
| `setup-opentranscribe.sh` | `curl \| bash` | FP-4 (ENV-3 the `.env` writer, ROOT-2 the overlay list) | section 5 |
| `backend/docker/ffmpeg.sh` | backend, backend-lite and engine images (build and `ot-ffmpeg`) | CTR-3 | private `die` (H3): stays, the images have no `scripts/` |
| `backend/scripts/api-start.sh` | backend image `CMD` | CTR-3 | |
| `frontend/docker-entrypoint.d/15-flower-basic-auth.sh` | frontend prod image entrypoint | CTR-3 | |
| `frontend/docker-entrypoint.dev.sh` | frontend dev image entrypoint | CTR-3 | |
| `frontend/ffmpeg-wasm-build/build-scripts/ffmpeg.sh` | build stage of `frontend/Dockerfile.prod` and of `frontend/ffmpeg-wasm-build/Dockerfile` | CTR-3 | the same two `COPY` lines in two Dockerfiles: CTR-1's finding |
| `frontend/ffmpeg-wasm-build/build-scripts/ffmpeg-wasm.sh` | as above | CTR-3 | |
| `frontend/ffmpeg-wasm-build/build.sh` | developers (drives the builder image) | CTR-3 | |
| `frontend/ffmpeg-wasm-build/test/generate-fixtures.sh` | developers | CTR-3 | |
| `tools/engine-spikes/whisper-native/kernels/build-ptx.sh` | spike | RS-2 (deletes `tools/**`) | |
| `tools/engine-spikes/whisper-native/scripts/gate.sh` | spike | RS-2 (deletes) | |
| `benchmark/diarization-boundary/karpathy/karpathy_kwSVtQ7dziU/download.sh` | a person fetching one benchmark sample | SH-1 | |
| `.claude/skills/docs-screenshots/scripts/capture-gif.sh` | the docs-screenshots skill | SH-1 | |

`scripts/check-lan-hostnames.sh`, which XL-N was to delete, is already gone.

## 10. Hand-offs that are not a shell lane's

- **G1, guard gap (F9):** five helper names missing from `check_shell_helpers.py`.
- **G2:** the file-size allowlist numbers sit 345, 322 and 124 lines above today's sizes
  (section 6); the entries should carry today's numbers.
- **G3:** 29 shell files are outside `shfmt` (its `exclude:`). Each owner above formats its files
  in a format-only commit and drops them from the list when it next touches them.
- **G4:** `scripts/lib/log.sh`'s header forbids shipped scripts from sourcing it; section 2
  reverses that, so its header, `test_release_manifest.py` and the offline builder change with the
  manifest row (SH-1, ROOT-2).

## 11. Every tracked shell file (260)

"Helper defs (guard)" is what `check_shell_helpers.py` counts in the file (it skips
`scripts/lib/`); "Unguarded helper names" are the F9 names the file also defines. "Fixed by" owns
the file's helper, concept, dead-code and suppression findings; "Also edited by" are items that
change other parts of it. "SH-1; RS-5 if ..." marks the engine scripts ROOT-1 may move to
`scripts/engine/`.

| Path | Lines | Ships | Helper defs (guard) | Unguarded helper names | SC2329/SC2317 | `shellcheck disable` | Fixed by | Also edited by |
|---|---:|---|---:|---|---:|---:|---|---|
| `.claude/skills/docs-screenshots/scripts/capture-gif.sh` | 85 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `backend/docker/ffmpeg.sh` | 511 | image: backend, backend-lite, engine (build stage and /usr/local/bin/ot-ffmpeg) | 1 |  | 0 | 0 | CTR-3 |  |
| `backend/scripts/api-start.sh` | 39 | image: backend (CMD) | 0 |  | 0 | 0 | CTR-3 |  |
| `benchmark/diarization-boundary/karpathy/karpathy_kwSVtQ7dziU/download.sh` | 23 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `frontend/docker-entrypoint.d/15-flower-basic-auth.sh` | 34 | image: frontend prod (entrypoint) | 0 |  | 0 | 0 | CTR-3 |  |
| `frontend/docker-entrypoint.dev.sh` | 30 | image: frontend dev (entrypoint) | 0 |  | 0 | 0 | CTR-3 |  |
| `frontend/ffmpeg-wasm-build/build-scripts/ffmpeg-wasm.sh` | 64 | image build stage: frontend prod, ffmpeg-wasm builder | 0 |  | 0 | 0 | CTR-3 |  |
| `frontend/ffmpeg-wasm-build/build-scripts/ffmpeg.sh` | 33 | image build stage: frontend prod, ffmpeg-wasm builder | 0 |  | 0 | 0 | CTR-3 |  |
| `frontend/ffmpeg-wasm-build/build.sh` | 17 | dev/CI only | 0 |  | 0 | 0 | CTR-3 |  |
| `frontend/ffmpeg-wasm-build/test/generate-fixtures.sh` | 31 | dev/CI only | 0 |  | 0 | 0 | CTR-3 |  |
| `opentr.sh` | 3770 | dev/CI only | 0 |  | 1 | 28 | CLI-1 | ROOT-2 (chain), FP-4 (chain, dispatcher), CTR-3 (image names) |
| `opentranscribe.sh` | 2591 | release-manifest | 0 |  | 0 | 0 | UPG-2 | ROOT-2 (overlay selector), ENV-3 (env report), FP-4 (compose files, help), CTR-3 (image names) |
| `scripts/benchmark_concurrency_sweep.sh` | 259 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/benchmark_transcription.sh` | 224 | dev/CI only | 0 |  | 1 | 0 | SH-1 |  |
| `scripts/buf-breaking.sh` | 88 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/build-all.sh` | 491 | dev/CI only | 1 | command_exists | 0 | 0 | SH-1 |  |
| `scripts/build-offline-package.sh` | 586 | dev/CI only | 0 |  | 0 | 2 | SH-1 | ROOT-2, AUD-2 (README lines) |
| `scripts/build-windows-installer.sh` | 470 | dev/CI only | 0 |  | 0 | 2 | SH-1 |  |
| `scripts/bulk-processing-cheatsheet.sh` | 430 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/check-dependency-parity.sh` | 137 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/check-image-hygiene.sh` | 174 | dev/CI only | 0 |  | 1 | 0 | SH-1 |  |
| `scripts/check-prometheus-rules.sh` | 34 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/cleanup-test-leftovers.sh` | 414 | dev/CI only | 2 |  | 0 | 1 | SH-1 |  |
| `scripts/common.sh` | 1774 | release-manifest, offline package | 0 |  | 0 | 22 | SH-1 | CTR-3 (image names) |
| `scripts/demo/demo-reset.sh` | 127 | release-manifest | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/demo/demo-target.sh` | 65 | release-manifest | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/demo/demo-upgrade.sh` | 170 | release-manifest | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/demo/refresh-cloudflare-ips.sh` | 80 | release-manifest | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/diagnose-file-integrity.sh` | 94 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/docker-build-push.sh` | 1266 | dev/CI only | 0 |  | 0 | 2 | CTR-4 |  |
| `scripts/docs-build.sh` | 51 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/download-models.sh` | 473 | release-manifest | 4 |  | 0 | 0 | SH-1 |  |
| `scripts/download-password-blocklist.sh` | 82 | release-manifest | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/e2e/run-e2e-first-run.sh` | 21 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/e2e/run-e2e-release.sh` | 29 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/e2e/run-e2e-smoke.sh` | 15 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/e2e/run-e2e.sh` | 536 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/e2e/styling-ab-deps.sh` | 33 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/e2e/styling-ab.sh` | 197 | dev/CI only | 1 |  | 1 | 0 | SH-1 |  |
| `scripts/e2e/update-visual-baselines.sh` | 1022 | dev/CI only | 2 |  | 0 | 0 | SH-2 |  |
| `scripts/engine-cargo-hook.sh` | 179 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/engine-image-build.sh` | 135 | dev/CI only | 0 |  | 0 | 0 | SH-1; RS-5 if ROOT-1 maps it to scripts/engine/ |  |
| `scripts/engine-smoke.sh` | 124 | dev/CI only | 0 |  | 0 | 0 | SH-1; RS-5 if ROOT-1 maps it to scripts/engine/ |  |
| `scripts/engine-spikes-gate.sh` | 103 | dev/CI only | 0 |  | 0 | 0 | RS-2 (deletes) |  |
| `scripts/engine-test-ffmpeg.sh` | 66 | dev/CI only | 0 |  | 0 | 0 | SH-1; RS-5 if ROOT-1 maps it to scripts/engine/ |  |
| `scripts/engine_fixtures/run_parakeet_baseline3.sh` | 115 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/fetch-rag-eval-data.sh` | 1219 | dev/CI only | 0 |  | 1 | 0 | SH-2 |  |
| `scripts/fix-model-permissions.sh` | 178 | release-manifest | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/fix-shared-volume-perms.sh` | 95 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/frontend-check.sh` | 389 | dev/CI only | 4 |  | 0 | 0 | SH-1 |  |
| `scripts/gate-container-python.sh` | 204 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/gen-engine-proto.sh` | 123 | dev/CI only | 0 |  | 0 | 0 | SH-1; RS-5 if ROOT-1 maps it to scripts/engine/ |  |
| `scripts/generate-architecture-diagrams.sh` | 80 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/generate-ssl-cert.sh` | 284 | release-manifest | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/gpu-scale-smoke.sh` | 312 | dev/CI only | 1 |  | 0 | 0 | SH-1 |  |
| `scripts/inject-eval-corpus.sh` | 211 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/install-cosign.sh` | 74 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/install-offline-package.sh` | 757 | offline package (as install.sh) | 5 | command_exists | 0 | 1 | SH-1 | UPG-2 (layout call), ROOT-2 (overlays), AUD-2 (README lines) |
| `scripts/kernel-builder.sh` | 68 | dev/CI only | 0 |  | 0 | 1 | SH-1; RS-5 if ROOT-1 maps it to scripts/engine/ |  |
| `scripts/lane-check.sh` | 190 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/artifacts-dir.sh` | 51 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/bench-parity.sh` | 223 | dev/CI only | 0 |  | 0 | 1 | SH-1 |  |
| `scripts/lib/bench-rag.sh` | 105 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/bench-stack.sh` | 21 | dev/CI only | 0 |  | 0 | 1 | SH-1 |  |
| `scripts/lib/build-identity.sh` | 41 | dev/CI only | 0 |  | 0 | 0 | CTR-4 |  |
| `scripts/lib/builder-select.sh` | 55 | dev/CI only | 0 |  | 0 | 0 | CTR-4 |  |
| `scripts/lib/component-builds.sh` | 198 | dev/CI only | 0 |  | 0 | 0 | CTR-4 |  |
| `scripts/lib/component-platforms.sh` | 86 | dev/CI only | 0 |  | 0 | 5 | CTR-4 |  |
| `scripts/lib/compose-labels.sh` | 40 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/compose-project.sh` | 195 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/dev-test-overlays.sh` | 590 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/dev-test-quiesce.sh` | 290 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/dev-test-stack.sh` | 36 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/docker-build-push-usage.sh` | 107 | dev/CI only | 0 |  | 0 | 0 | CTR-4 |  |
| `scripts/lib/embeddings-overlay.sh` | 206 | dev/CI only | 0 |  | 0 | 3 | SH-1 |  |
| `scripts/lib/engine-overlay.sh` | 340 | dev/CI only | 0 |  | 0 | 1 | SH-1 |  |
| `scripts/lib/engine-patched-cargo.sh` | 64 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/engine-scale.sh` | 93 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/engine-smoke-phase.sh` | 27 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/fresh-images.sh` | 47 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/fresh-prod.sh` | 55 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/fresh-synonyms.sh` | 82 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/gate-container.sh` | 189 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/gate-engine-env.sh` | 64 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/gate-synonyms-dir.sh` | 28 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/gate-tail-phases.sh` | 82 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/gpu-device.sh` | 159 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/gpu-free-vram.sh` | 48 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/host-churn-guard.sh` | 26 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/image-signing.sh` | 269 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/image-source.sh` | 228 | dev/CI only | 0 |  | 0 | 4 | SH-1 |  |
| `scripts/lib/ldap-test-overlay.sh` | 27 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/lite-demo-overlay.sh` | 28 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/live_keys.sh` | 100 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/log.sh` | 43 | dev/CI only | 6 |  | 0 | 2 | SH-1 |  |
| `scripts/lib/model-cache-dir.sh` | 85 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/mutation-evidence.sh` | 135 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/mutation-report.sh` | 56 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/mutation-stack.sh` | 195 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/mutation-verify.sh` | 160 | dev/CI only | 0 |  | 0 | 1 | SH-1 |  |
| `scripts/lib/no-selection.sh` | 24 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/prod-images.sh` | 96 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/rag-eval-beir-meta.sh` | 83 | dev/CI only | 0 |  | 0 | 1 | SH-1 |  |
| `scripts/lib/rag-eval-model-parity.sh` | 93 | dev/CI only | 0 |  | 0 | 1 | SH-1 |  |
| `scripts/lib/refuse_live_stack.sh` | 17 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/release-verify.sh` | 242 | release-manifest | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/restart-services.sh` | 93 | dev/CI only | 0 |  | 0 | 0 | FP-4 |  |
| `scripts/lib/scan-db.sh` | 86 | dev/CI only | 0 |  | 0 | 0 | DEP-6 |  |
| `scripts/lib/scan-dockle.sh` | 58 | dev/CI only | 0 |  | 0 | 0 | DEP-6 |  |
| `scripts/lib/scan-grype.sh` | 76 | dev/CI only | 0 |  | 0 | 0 | DEP-6 |  |
| `scripts/lib/scan-report-dir.sh` | 18 | dev/CI only | 0 |  | 0 | 0 | DEP-6 |  |
| `scripts/lib/scan-reuse.sh` | 123 | dev/CI only | 0 |  | 0 | 0 | DEP-6 |  |
| `scripts/lib/scan-trivy.sh` | 104 | dev/CI only | 0 |  | 0 | 0 | DEP-6 |  |
| `scripts/lib/scan-verdict.sh` | 35 | dev/CI only | 0 |  | 0 | 0 | DEP-6 |  |
| `scripts/lib/service-credentials.sh` | 82 | release-manifest | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/stack-target.sh` | 65 | release-manifest | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/stale-env-values.sh` | 90 | release-manifest | 0 |  | 0 | 0 | ENV-3 |  |
| `scripts/lib/stock-port-owners.sh` | 129 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/test-data-sweep.sh` | 93 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/throwaway-pg.sh` | 327 | dev/CI only | 0 |  | 0 | 0 | TST-5 |  |
| `scripts/lib/visual-baseline-provenance.sh` | 141 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lib/visual-seed-corpus.sh` | 98 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/link-shared-node-modules.sh` | 76 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/lite-smoke.sh` | 103 | dev/CI only | 1 |  | 0 | 0 | SH-1 |  |
| `scripts/live_goldens/regen_all.sh` | 23 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/live_goldens/run_diart_container.sh` | 54 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/model_parity/run-model-parity.sh` | 198 | dev/CI only | 0 |  | 0 | 2 | SH-1 |  |
| `scripts/mypy-hook-negative-control.sh` | 126 | dev/CI only | 0 |  | 1 | 0 | SH-1 |  |
| `scripts/nemo-parity-refs.sh` | 295 | dev/CI only | 1 |  | 0 | 0 | SH-1 |  |
| `scripts/offline-common.sh` | 126 | dev/CI only | 5 | command_exists | 0 | 0 | SH-1 |  |
| `scripts/opentr-info.sh` | 126 | dev/CI only | 0 |  | 0 | 2 | SH-1 |  |
| `scripts/opentr-offline.sh` | 439 | offline package | 4 |  | 0 | 0 | SH-1 | ROOT-2 (overlay paths) |
| `scripts/opentr-targets.sh` | 176 | dev/CI only | 0 |  | 0 | 1 | SH-1 |  |
| `scripts/orphan-check.sh` | 36 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/paper_bench/build.sh` | 65 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/perf/load/run.sh` | 145 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/perf/load/tools/build_snapshot.sh` | 65 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/perf/load/tools/capture_logs.sh` | 13 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/perf/load/tools/chain.sh` | 23 | dev/CI only | 0 |  | 0 | 1 | SH-1 |  |
| `scripts/perf/load/tools/pg_probe.sh` | 30 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/perf/load/tools/run_profile.sh` | 38 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/perf/query-review/explain.sh` | 84 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/pki/generate-test-env.sh` | 518 | dev/CI only | 1 |  | 0 | 0 | SH-1 |  |
| `scripts/pki/issue-test-server-cert.sh` | 141 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/pki/run-pki-e2e-leg.sh` | 207 | dev/CI only | 1 | err | 1 | 0 | SH-1 |  |
| `scripts/pki/setup-test-pki.sh` | 223 | dev/CI only | 0 |  | 0 | 1 | SH-1 |  |
| `scripts/pki/test-pki-auth.sh` | 167 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/public-smoke.sh` | 169 | dev/CI only | 1 | pass | 0 | 0 | SH-1 |  |
| `scripts/push-security-reports.sh` | 115 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-rehearse-safe.sh` | 63 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/isolated-prod-env.sh` | 309 | dev/CI only | 0 | err | 1 | 0 | SH-1 |  |
| `scripts/release-tests/lib/api-client.sh` | 750 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/assertions.sh` | 187 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/compose-chain.sh` | 233 | dev/CI only | 0 |  | 0 | 1 | SH-1 |  |
| `scripts/release-tests/lib/compose-patch.sh` | 287 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/contracts.sh` | 48 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/db-snapshot.sh` | 392 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/demo-leg.sh` | 149 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/env-template.sh` | 23 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/feature-checks.sh` | 789 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/guardrails.sh` | 1112 | dev/CI only | 0 |  | 0 | 0 | SH-2 |  |
| `scripts/release-tests/lib/install-source.sh` | 47 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/main-checkout.sh` | 17 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/model-cache.sh` | 306 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/protected-paths.sh` | 22 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/raw-mirror.sh` | 81 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/scenario-targeting.sh` | 43 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/stack-evidence.sh` | 76 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/stack-ownership.sh` | 434 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/test-runs-dir.sh` | 30 | dev/CI only | 0 |  | 1 | 0 | SH-1 |  |
| `scripts/release-tests/lib/test-secrets.sh` | 56 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/update-commands.sh` | 198 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/upgrade-layout.sh` | 70 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/upgrade-variants.sh` | 314 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/lib/versions.sh` | 495 | dev/CI only | 0 |  | 0 | 1 | SH-1 |  |
| `scripts/release-tests/lib/voiceprint-upgrade.sh` | 105 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/provision-test-media.sh` | 138 | dev/CI only | 3 | warn | 0 | 0 | SH-1 |  |
| `scripts/release-tests/reap-abandoned-stacks.sh` | 45 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/selftest-cleanup.sh` | 390 | dev/CI only | 2 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/selftest-feature-checks.sh` | 445 | dev/CI only | 0 |  | 13 | 1 | SH-1 |  |
| `scripts/release-tests/selftest-rollback-fault-injection.sh` | 260 | dev/CI only | 2 |  | 0 | 0 | SH-1 |  |
| `scripts/release-tests/test-cold-model-download.sh` | 329 | dev/CI only | 0 |  | 1 | 0 | SH-1 |  |
| `scripts/release-tests/test-fresh-install.sh` | 898 | dev/CI only | 0 |  | 12 | 0 | SH-1 | FP-5 (--footprint) |
| `scripts/release-tests/test-lite-mode.sh` | 924 | dev/CI only | 0 |  | 14 | 0 | SH-1 |  |
| `scripts/release-tests/test-upgrade.sh` | 2820 | dev/CI only | 0 |  | 31 | 0 | SH-2 | UPG-1 (variants, phase 2) |
| `scripts/release-tidy.sh` | 250 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release.sh` | 613 | dev/CI only | 2 | err,warn | 0 | 0 | SH-1 |  |
| `scripts/release/10-preflight.sh` | 432 | dev/CI only | 0 |  | 0 | 0 | SH-1 | REL-1 (one criterion) |
| `scripts/release/20-bump.sh` | 217 | dev/CI only | 3 |  | 0 | 0 | SH-1 | K8S-2 (chart appVersion step) |
| `scripts/release/30-verify.sh` | 304 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/40-build.sh` | 583 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/50-scan.sh` | 354 | dev/CI only | 0 |  | 0 | 0 | DEP-6 |  |
| `scripts/release/60-test.sh` | 221 | dev/CI only | 0 |  | 1 | 2 | SH-1 |  |
| `scripts/release/65-rehearse.sh` | 768 | dev/CI only | 0 |  | 2 | 0 | SH-1 | UPG-1, FP-5, K8S-3 (scenario calls) |
| `scripts/release/70-tag.sh` | 291 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/80-publish.sh` | 584 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/85-smoke.sh` | 480 | dev/CI only | 0 |  | 2 | 0 | SH-1 |  |
| `scripts/release/90-promote.sh` | 277 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/95-finish.sh` | 486 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/criteria-lib.sh` | 161 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/demo-status-lib.sh` | 52 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/fresh-stack-lib.sh` | 328 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/gh-account-lib.sh` | 29 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/live-stack-lib.sh` | 155 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/patch-lib.sh` | 223 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/published-repos.sh` | 45 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/rehearse-local-source.sh` | 257 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/release-assets.sh` | 210 | dev/CI only | 0 |  | 0 | 2 | SH-1 |  |
| `scripts/release/sign-artifacts.sh` | 93 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/signing-keys.sh` | 235 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/signing-lib.sh` | 128 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/release/tested-legs-lib.sh` | 28 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/rerun-failed.sh` | 54 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/reset-retries.sh` | 27 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/run-auth-e2e.sh` | 913 | dev/CI only | 0 |  | 3 | 2 | SH-1 |  |
| `scripts/run-backend-tests.sh` | 513 | dev/CI only | 0 |  | 0 | 1 | TST-5 |  |
| `scripts/run-dev-tests.sh` | 758 | dev/CI only | 0 |  | 1 | 1 | SH-1 |  |
| `scripts/run-diarization-gpu-tests.sh` | 171 | dev/CI only | 1 | step | 0 | 0 | SH-1 |  |
| `scripts/run-integration-tests.sh` | 964 | dev/CI only | 0 |  | 1 | 0 | SH-1 |  |
| `scripts/run-mutation-tests.sh` | 935 | dev/CI only | 0 |  | 0 | 1 | SH-1 |  |
| `scripts/run-summary-eval.sh` | 363 | dev/CI only | 0 | step | 1 | 0 | SH-1 |  |
| `scripts/safe-precommit-selftest.sh` | 154 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/safe-precommit.sh` | 144 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/scale-data.sh` | 75 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/security-scan.sh` | 958 | dev/CI only | 0 | command_exists | 0 | 0 | DEP-6 |  |
| `scripts/seed-fresh-deployment.sh` | 279 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/seed-query-review.sh` | 18 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/setup-remote-builder.sh` | 381 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/setup-watch-source-test-data.sh` | 131 | dev/CI only | 1 | err,warn | 0 | 0 | SH-1 |  |
| `scripts/smoke-container-free.sh` | 127 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/speaker-profiles-backup.sh` | 303 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/speaker_bank/run-bank.sh` | 159 | dev/CI only | 0 |  | 0 | 1 | SH-1 |  |
| `scripts/test-all-auth.sh` | 779 | dev/CI only | 4 | pass | 0 | 2 | SH-1 |  |
| `scripts/test-download-recovery.sh` | 93 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/test-fedramp.sh` | 349 | dev/CI only | 0 |  | 0 | 2 | SH-1 |  |
| `scripts/test-frontend-dev-nonroot.sh` | 47 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/test-lan-install.sh` | 230 | dev/CI only | 2 |  | 0 | 0 | SH-1 |  |
| `scripts/test-ldap-auth.sh` | 169 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/test-matrix.sh` | 667 | dev/CI only | 1 | err | 0 | 0 | SH-1 | REL-1, K8S-3 (legs) |
| `scripts/test-playlist-recovery-fix.sh` | 86 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/test-search-indexing-recovery.sh` | 98 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/test-watch-e2e.sh` | 23 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/testrun-registry.sh` | 82 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/tests/test-publish-platforms.sh` | 834 | dev/CI only | 2 |  | 0 | 3 | SH-1 |  |
| `scripts/tests/test-scan-not-a-pass.sh` | 789 | dev/CI only | 2 |  | 16 | 2 | SH-1 |  |
| `scripts/tests/test-verify-apply-mutant.sh` | 175 | dev/CI only | 2 |  | 0 | 0 | SH-1 |  |
| `scripts/uninstall-offline-package.sh` | 428 | offline package (as uninstall.sh) | 5 | command_exists | 0 | 1 | SH-1 | ROOT-2 (overlays) |
| `scripts/validate-deployments.sh` | 365 | dev/CI only | 0 |  | 1 | 2 | SH-1 | FP-4 (footprint rows) |
| `scripts/verify-install-paths.sh` | 499 | dev/CI only | 3 | pass | 0 | 1 | SH-1 |  |
| `scripts/voiceprint-short-clip-eval.sh` | 131 | dev/CI only | 1 |  | 0 | 0 | SH-1 |  |
| `scripts/voiceprint-upgrade-rehearsal.sh` | 31 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/wn_oracle/leg-common.sh` | 72 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/wn_oracle/run-baseline3-engine.sh` | 189 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/wn_oracle/run-baseline3.sh` | 175 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/wn_oracle/run-kernel-leg.sh` | 104 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/wn_oracle/run-pipeline-leg.sh` | 192 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `scripts/zap-baseline.sh` | 105 | dev/CI only | 0 |  | 0 | 0 | SH-1 |  |
| `setup-opentranscribe.sh` | 2723 | curl one-liner (alone) | 5 |  | 0 | 0 | FP-4 | ROOT-2 (overlay list), ENV-3 (.env writer) |
| `tools/engine-spikes/whisper-native/kernels/build-ptx.sh` | 69 | dev/CI only | 0 |  | 0 | 0 | RS-2 (deletes) |  |
| `tools/engine-spikes/whisper-native/scripts/gate.sh` | 43 | dev/CI only | 0 |  | 0 | 0 | RS-2 (deletes) |  |
