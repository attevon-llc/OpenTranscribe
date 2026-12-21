---
title: "Test matrix: deployment mode (stage 3)"
description: "Test matrix: deployment mode (stage 3)"
---

Part of [Full Application Test Matrix](./full-test-matrix.md).

## Stage 3 — Deployment mode (prod)

**~3-5h. Requires the dev stack STOPPED.**

```text
./opentr.sh stop
BUILD_MODE=local PUSH_LATEST=false ./scripts/build/docker-build-push.sh all
./scripts/release-tests/test-fresh-install.sh --yes
REQUIRE_PREVIOUS=1 ./scripts/release-tests/test-upgrade.sh --yes
./scripts/release-tests/test-lite-mode.sh --yes    # Scenario C, detailed below
```

Pass: every assertion in each scenario's `REPORT.md` is `PASS`. This sequence is exactly what
`./scripts/release/release.sh rehearse <v>` runs — **that is the preferred invocation**, since it owns the
ledger and records the run against a real version. Use the raw commands above only when
rehearsing outside a release cut.

`scripts/test/test-matrix.sh --only 3 --yes` runs the same sequence by calling the stage script both
callers share:

```text
scripts/release/65-rehearse.sh "$(tr -d '[:space:]' < VERSION)"
```

That is one engine with two callers, not two implementations: `65-rehearse.sh` runs Scenario A,
tears A's stack down so B can bind the stock ports, runs Scenario B, tears that down, then runs
Scenario C (lite). It is also *pure* — only `release.sh` writes the `.release/<version>/` ledger
— so running it from the matrix cannot corrupt a real release's recorded state. It replaced a
leg whose description said "fresh-install + upgrade" while its command was
`test-fresh-install.sh` alone.

⚠️ **Stage 2 leaves the dev stack UP and Stage 3 requires it STOPPED**, so `test-matrix.sh all`
reports every stage-3 leg `BLOCKED` unless you stop it. Either `./opentr.sh stop` between the
stages, or pass **`--auto-stop-stack`** — default OFF, and deliberately **not** implied by
`--yes`, because "I accept hours of runtime" is not the same consent as "you may stop the
deployment I am using". It prints the restart command when it stops the stack and again in the
summary.

### Stage 3, Scenario C — lite-mode full rehearsal

**~30-45 min. Part of leg `3`** (`65-rehearse.sh` runs it after Scenarios A and B), and
separately runnable by hand. **Requires the dev stack STOPPED** (same one-liner-defaults
constraint as `test-fresh-install.sh`/`test-upgrade.sh` — see
`scripts/release-tests/README.md`).

```text
./opentr.sh stop
./scripts/release-tests/test-lite-mode.sh --yes
```

There is deliberately **no separate `3-lite` matrix leg**. There used to be, from before
`65-rehearse.sh` gained Scenario C — so `test-matrix.sh 3` ran this ~30-45 minute rehearsal
**twice**. The duplicate leg was removed rather than adding a `--skip-lite` to the stage script,
because leg `3` must stay exactly what `./scripts/release/release.sh rehearse` runs.

Runs the real `deploy/compose/docker-compose.lite.yml` (no-GPU, cloud-ASR-only) topology against a **mocked**
cloud ASR provider (`scripts/test/mock-asr-server.py`, a Gladia stand-in) and a **mocked** LLM
(`scripts/test/mock-llm-server.py`), so it needs no GPU, vendor API key, or network egress. Where Cycle
2D's `lite-smoke.sh` only proves the no-GPU **topology**, this leg drives the real pipeline: ASR
config creation, file upload, transcription completion against the canned mock transcript, segment
count / speaker count / distinctive-token assertions, hybrid search, an OpenSearch ML
deployed-model check, a chat turn against the mocked LLM with a real citation, the Alembic head,
and a negative-path (`MOCK_ASR_SCENARIO=error`) upload reaching `error` status with no leaked
credential in the error message. It ends with the demo leg (phase 07d): the demo overlay started
on these same images, recorded as its own criterion `lite-demo-overlay`.

Pass: every assertion in `REPORT.md` is `PASS`. Known gap, deliberately deferred (see
`backend/tests/CLAUDE.md`): the mock's per-request `?scenario=` override is not reachable from
`GladiaProvider` itself (issue tracked in the "known deviation" note in
`backend/tests/integration/test_lite_mode_mocked_providers.py`), so this leg's negative-path check
restarts the `mock-asr` container with `MOCK_ASR_SCENARIO=error` mid-run rather than driving it
per-request — safe here because, unlike the shared pytest module, this script owns its own compose
lifecycle serially.

**PKI/mTLS is prod+nginx ONLY.** There is no dev-mode variant and none should be invented — Vite
cannot terminate mTLS.

```text
./scripts/ops/pki/setup-test-pki.sh
./opentr.sh start prod --with-pki --local-images vX.Y.Z   # the legs release.sh build made
RUN_PKI_E2E=true pytest backend/tests/e2e/test_pki.py -v
```

Before a release, run the leg on the images `./scripts/release/release.sh build vX.Y.Z` already made:
`OT_LOCAL_IMAGES_TAG=vX.Y.Z scripts/test/test-matrix.sh --only 3-pki --yes` (or
`scripts/ops/pki/run-pki-e2e-leg.sh --yes --local-images vX.Y.Z`). Without a tag the leg builds prod images
itself (`start prod --build`).

Pass: a client cert from `scripts/ops/pki/test-certs/clients/*.p12` authenticates at
`https://localhost:5182`; a request with no cert is rejected at the TLS layer (nginx), not served
as an anonymous 200.

`scripts/test/test-matrix.sh --only 3-pki --yes` runs
[`scripts/ops/pki/run-pki-e2e-leg.sh`](https://github.com/attevon-llc/OpenTranscribe/blob/master/scripts/ops/pki/run-pki-e2e-leg.sh),
which owns those three commands plus the orchestration they need and nothing else: it clears any
release-test stack still holding the stock `opentranscribe-*` names from an earlier Stage 3 leg
(via each scenario's own labelled `--cleanup`, which cannot reach production volumes), generates
the CA, brings up prod+nginx+PKI, waits for the mTLS listener on 5182, runs the suite with
`RUN_PKI_E2E=true` (without which `test_pki.py` skips wholesale and the leg would "pass" having
run nothing), and stops the stack again. `--keep-stack` leaves it up for inspection. It follows
the standard exit contract: `0`/`1`/`2`/`3`/`4`/`5`.

**Scope decisions, stated explicitly:**

- No separate prod pass is run for `--lite`/`--gpu-scale`. Compose validity is checked in Stage
  1.6, runtime behavior in 2B/2D, and prod images behave identically to dev images for those
  flags. This is a deliberate scope decision, not an oversight.
- Offline/air-gapped deployment is **config-validated only** (Stage 1.6). A real
  network-namespaced offline install pass is a known, currently uncovered gap — do not read
  Stage 1.6 as proving offline mode works end to end.
- **`opentranscribe.sh backup`/`restore` and `opentranscribe.sh update --rollback` ARE rehearsed**,
  by `test-upgrade.sh`'s phases 13-17 ([#598](https://github.com/attevon-llc/OpenTranscribe/issues/598)).
  Phase 12 asserts the rollback precondition (`# OT_PREVIOUS_IMAGE_TAG`) a real
  `update --version` records; phase 15 restores the phase-06b pre-upgrade backup over damage
  inflicted through the real API and asserts content digests, not row counts, match exactly
  (a delete+insert pair leaves counts unchanged); phase 16 runs the real
  `update --rollback` and asserts the FROM image serves the restored FROM database through its
  real API (login, file list, transcript text) — not merely that the command exited 0; phase 17
  proves the documented recovery loop (roll back -> re-upgrade) completes cleanly. A
  `ROLLBACK_INJECT_FAULT` self-check (`truncate`/`no-damage`/`stale-oracle`) deliberately breaks
  the tail so its own failure detection is exercised for real — see
  `scripts/release-tests/selftest-rollback-fault-injection.sh`. **Still NOT covered, deliberately**:
  `backup --encrypt` (unattended `gpg` needs a passphrase file the CLI does not support), the
  in-app scheduled-backup system (`app/services/backup/backup_service.py` — a separate implementation
  with its own real unit/API coverage but no end-to-end restore proof), and object store/OpenSearch
  restore (the DB restore does not touch either — asserted as R-11, not merely unclaimed). Full
  detail: `scripts/release-tests/README.md`.
