---
title: Release rehearsal cleanup and test media
description: The test media the rehearsal scenarios read, how the scenarios clean up and protect your data, crash recovery, known limitations and the secrets file.
---

Part of [Release rehearsal scenarios](./release-rehearsals.md).

## Test media

The scenarios read `TEST_MEDIA_DIR` (default
`${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/test-media`), sorted; the first two files are
seeded into the FROM release, and the first unseeded file is what phase 11
uploads after the upgrade. **Sorted** matters: `find` returns directory order, so
without it, which files get seeded varies per run and phase 11 cannot reliably
reserve an unseeded one.

Supply at least three files, and prefer real multi-speaker material — diarization
is only meaningfully exercised by content that has more than one speaker.
`TEST_MEDIA_MAX_SIZE` (default `100M`) bounds run time; it was previously a
hardcoded `5M`, which silently excluded every realistic sample.

## Cleanup and your data

`--cleanup` removes containers, volumes, networks and the test root. Because the
scenarios run under the installer's **stock** project name, their volumes are
called `opentranscribe_postgres_data` and so on — the same names a real
deployment uses. Deleting by name would therefore be indistinguishable from
deleting a user's database, so cleanup never does that. It removes a stock-named
resource only when all three hold:

1. preflight recorded it as **absent before this run**, so the run created it,
2. it carries no `.opentranscribe-live-data` marker (probed **inside a
   container** — a volume's mountpoint is root-owned, so a host-side check
   silently reports "no marker" for every volume), and
3. no container is using it.

A [namespaced scenario](./release-rehearsal-parallel.md) cleans up only its own project's
containers and volumes (its ownership stamp is per namespace); a stock scenario's cleanup skips
every other `ot-reltest-*` project. Scenarios of one kind share a release-test label, so a label
alone never decides what goes: `OT_SCENARIO_NS=<ns> ./scripts/release-tests/test-<x>.sh --cleanup --yes`.

No ownership record means no authority to delete, which is what protects a
machine whose live deployment happens to use named volumes. Bind-mounted data —
including the NAS object-store dataset — is not addressable by `docker volume rm` at
all, and is separately listed in `GR_PROTECTED_PATHS`.

`scripts/release-tests/selftest-cleanup.sh` runs these rules against real
volumes. It is worth running after any change to `guardrails.sh`: on its first
execution it caught the marker check deleting a volume it should have refused.

### Residue is refused before Scenario D

`rehearse` asks the host questions every scenario's preflight asks **once, before Scenario D**
(and in `--cold-cache-only`), through `scripts/release-tests/rehearse-preflight.sh`. It looks
for stock data volumes left by an unrecorded run, containers running on the stock names, and
other listeners on 5173-5180, then asks the same of every namespace of the run (its project,
`<ns>-*` names and port block). The live stack's own containers and ports do not count, because
`rehearse` stops that stack itself. When it finds any of these it exits 3 before any
scenario starts and prints each finding with its cleanup command (for example
`docker compose -p opentranscribe down --remove-orphans`, then a re-run with
`OT_RELEASE_TEST_RESET_VOLUMES=1`). Before this check, the same refusal came from Scenario A
after D had already spent its download time.

### Recovery from a crashed test run

If a previous run died after creating containers but before applying labels (rare — the safety harness applies labels via `cp_inject_labels` very early), you may have orphan resources. Find and remove them by **explicit name**, never by wildcard:

```bash
docker ps -a --filter name=^ot-reltest- --format '{{.Names}}'
docker volume ls --filter name=^ot_reltest_ --format '{{.Name}}'
```

Then `docker stop` / `docker rm` / `docker volume rm` each one individually after eyeballing it. The `--cleanup` flag only acts on labeled resources, so it won't help with orphans.

### Edge cases & known limitations

See the dedicated section in the planning doc and the `Edge Cases & Mitigations` section comments in `test-upgrade.sh`. The short list:

- **GPU contention**: tests default to CPU. Pass `CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=2` (or whichever slot is free) before invoking if you want GPU acceleration; without `PCI_BUS_ID` the index follows CUDA's `FASTEST_FIRST` order, not nvidia-smi's. Do not steal the GPU the live workers are using.
- **Disk space**: `lib/guardrails.sh` requires 80 GB free on the `$TEST_ROOT` partition and 10 GB on the docker root before it starts.
- **Docker Hub rate limits**: an unauthenticated pull is limited to 100/6h per IP. Login (`docker login`) if you're iterating. `ver_upgrade_sources`'s manifest *probes* are memoized (`OT_HUB_CACHE_DIR`, ~4 calls total for the default 2-series derivation) and shared across a multi-hop dispatch, but each hop still *pulls* its own FROM images — that cost is per hop, not memoized, so a multi-hop run against an unauthenticated IP is more likely to hit the limit than a single-hop one.
- **Test media**: the scenarios read `TEST_MEDIA_DIR` (default `${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/test-media`); `./scripts/release-tests/provision-test-media.sh` derives short real-speech clips from assets already in the repo: three audio clips and one 320 px video (`release-test-clip-v.mp4`). Fresh uploads two audio clips and the video, upgrade seeds two audio clips on the FROM release then uploads the unseen third plus the video on the upgraded stack, lite uploads its WAV and the video.
- **The Alembic migration chain is one-way, and the scenario refuses to run
  when FROM is not strictly older than TO** — that constraint is real and
  still holds. It used to be phrased as "Rollback is not supported", which
  conflated the migration chain with the separate backup/restore MECHANISM
  (`opentranscribe.sh backup`/`restore`, `opentranscribe.sh update --rollback`) — that
  mechanism **is** rehearsed, by `test-upgrade.sh`'s phases 13-17 (issue
  #598; the rehearsal itself stages `opentranscribe.sh` — the shipped production
  command — rather than `opentr.sh` since issue #613). What those phases prove:
  `opentranscribe.sh backup` and the shipped
  `pg_dump` recipe both restore an exact point-in-time database state
  (content digests, not just row counts), `update --rollback` puts the FROM
  image back and the FROM image serves the restored FROM database through
  its real API, and the documented recovery loop (roll back -> re-upgrade)
  completes cleanly. What it deliberately does NOT cover: backup
  `--encrypt` (unattended `gpg` needs a passphrase file the CLI does not
  support — filed as a follow-up), the in-app scheduled-backup system
  (`app/services/backup/backup_service.py` — a separate implementation, its own
  end-to-end restore rehearsal is a follow-up), and object store/OpenSearch restore
  (the DB restore does not touch either — asserted, not merely unclaimed).
  Flags: `--no-rollback` (or `ROLLBACK_REHEARSAL=0`) skips phases 13-17;
  `--only-rollback` resumes at phase 12 against an already-completed
  `TEST_ROOT` (run the full scenario first — it does not fabricate that
  state); `ROLLBACK_INJECT_FAULT=truncate|no-damage|stale-oracle`
  deliberately breaks one input of the tail so its own failure detection is
  exercised for real — see `test-upgrade.sh --help` and
  `selftest-rollback-fault-injection.sh` (a ~1-minute self-test against a
  throwaway isolated Postgres container, run it after any change to
  `lib/db-snapshot.sh`).
- **The Alembic head is derived, never recorded.** `expected-schemas.tsv` used to
  claim that role but was read by no script and never got its `v0.4.1` row.
  `lib/alembic-head.py` computes the single head from the `down_revision` graph —
  including for the FROM release, from that release's own worktree — and phase 10
  asserts measured-equals-derived. There is no table to keep up to date.

### Isolation summary

The scenarios are isolated from live **data**, not from live **names or ports** — which is why the
live stack has to be down. The only columns that differ from a real user's deployment are the data
root and the cleanup label.

| Property | Live deployment | Scenario A | Scenario B |
|---|---|---|---|
| Compose project name | `transcribe-app` | `opentranscribe` (one-liner default) | `opentranscribe` (one-liner default) |
| Container prefix | `opentranscribe-` | `opentranscribe-` | `opentranscribe-` |
| Frontend port | 5173 | 5173 | 5173 |
| Backend port | 5174 | 5174 | 5174 |
| Postgres port | 5176 | 5176 | 5176 |
| Data root | `/mnt/nas/opentranscribe-minio`, `/mnt/nvm/opentranscribe/pg` | `$TEST_ROOT/install/.../data/` | `$TEST_ROOT/before/.../data/` then upgraded in place |
| Cleanup label namespace | none | `ot-reltest-fresh` | `ot-reltest-upgrade` |
| Label | none | `com.opentranscribe.release-test=fresh-install` | `com.opentranscribe.release-test=upgrade` |

Scenario C (`test-lite-mode.sh`) differs: it hand-builds the lite chain and sets
`COMPOSE_PROJECT_NAME` to its label namespace (`ot-reltest-lite`) rather than the one-liner's
`opentranscribe`, but it still binds the standard ports and `lib/guardrails.sh` still refuses to
start beside a live stack.

Every port is overridable (`FRONTEND_PORT`, `BACKEND_PORT`, `POSTGRES_PORT`, …) if you need to move
them, but the container names are not — they come from the installer being tested.

### Secrets file

The scenarios read `scripts/release-tests/.env.test-secrets` (gitignored, so per checkout): this
checkout's file, else the main checkout's (`lib/test-secrets.sh`, through `git rev-parse
--git-common-dir`), so a worktree uses the operator's file without a copy. Nothing creates it; copy
`.env.test-secrets.example` and fill it in:

```bash
HUGGINGFACE_TOKEN=hf_xxxxxxxxxxxxxxxxxxxxxxxxxxxx   # Scenario B only (its FROM release's PyAnnote)
LLM_PROVIDER=                                       # optional
VLLM_BASE_URL=
VLLM_API_KEY=
VLLM_MODEL_NAME=
OPENAI_API_KEY=
OPENAI_MODEL_NAME=
```

The release under test needs no Hugging Face token: every engine model set is ungated, so Scenarios
A, C and D run without the file. Scenario B upgrades FROM v0.6.x and older, which load the gated
PyAnnote community-1 pipeline with the token; B and `preflight`'s `release-test-secrets` require it.
LLM keys are optional — AI-summary assertions are skipped when absent.

### Future releases

Each future release follows the same flow. Only one file needs an edit:

**Nothing needs an edit.** Both scenarios discover their own versions:

- **TO** comes from the `VERSION` file. It cannot come from anywhere else: when
  the scenarios run, the new tag does not exist yet and the new images are not on
  Docker Hub.
- **FROM** is DERIVED as a **set** (issue #783), not a single tag: the newest
  git tag with published Docker Hub images from each of the last
  `OT_UPGRADE_SOURCE_MINORS` (default **2**) minor series strictly below TO —
  for v0.5.0, `{v0.4.1, v0.3.3}`. A tag with no images is not something a user
  could be running, so it is never a valid upgrade source. A patch TO
  collapses to a single hop (a patch adds no Alembic revisions, so a second
  hop would re-measure the identical chain at full price).

`test-upgrade.sh` **re-execs itself once per derived source**, tearing down
between hops so the next one can bind the stock names/ports the previous one
is still holding. Run `./test-upgrade.sh --list-sources` to see the set that
would be used without starting anything.

Overrides still work — `FROM_VERSION` (singular) pins exactly one hop and
skips the dispatcher; `TO_VERSION` overrides the target; `FROM_VERSIONS`
(plural, space-separated) REPLACES the derived set outright and still runs
once per listed source. `FROM_VERSIONS` is an override of the derivation —
the derivation itself is what keeps the oldest supported hop exercised as
auto-detection moves FROM forward; it needs no env var to "turn on".

`REQUIRE_PREVIOUS=1` turns "no published previous release" into a failure instead
of a skip; the release gate sets it, a first-ever release does not.

For pre-release testing on a feature branch:

```bash
TO_BRANCH=feat/whatever ./test-fresh-install.sh
```
