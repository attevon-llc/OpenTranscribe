# v0.7.0 release runbook

What happens after the code is final: verification, rehearsal, and the public artifacts. A fresh agent must
be able to run it standalone. The release is cut ONLY through `./scripts/release/release.sh` (never hand-run
`git tag`, `docker push` or `gh release`); `tag`, `publish`, `promote` and `finish` need `--yes` and the
owner's go. Companions:
`docs-site/docs/developer-guide/releasing.md`, `.claude/skills/release/SKILL.md`.

## Branch and checkout
- `release/v0.7.0` is the prep branch. It is already pushed (the rehearsal scenarios that install from a
  manifest download it from `origin`, and `rehearse` exits 3 without it). Release commits (bump, CHANGELOG,
  docs, the legal documents) are normal conventional commits on this branch; push after each batch.
- **Run everything from the main checkout, on this branch.** No release worktree, no file copying: the
  gitignored files `preflight` needs (`nginx/ssl/server.crt` + `server.key`,
  `scripts/release-tests/.env.test-secrets`, `.env`) live there.
- Master is protected, so the bump commit lands via this branch. After `tag`, the PR
  `release/v0.7.0` -> `master` may be OPENED (as a MERGE commit, never squash), but it is MERGED only after
  `finish` has created the GitHub Release with its signature assets (see "Signed release and the merge
  order" below). Then check `git merge-base --is-ancestor v0.7.0 origin/master`.
- The image that is built, scanned and rehearsed must be the exact commit that is tagged: tag the branch
  head, never a later merge commit.

## Preconditions
1. The legal documents are vendored under `backend/app/legal/documents/` with no placeholders left, and
   the manifest hashes are refreshed. Run the legal unit tests, `scripts/dev/lane-check.sh`, the two
   pre-push guards and the openapi snapshot check.
2. Host dependencies match this branch: `backend/venv` (two-step install from `requirements.txt` then
   `--no-deps -r requirements-nodeps.txt`, then `requirements-dev.txt`), `npm ci` in `frontend/` and
   `docs-site/`.
3. The live dev stack is stopped for `rehearse` and `smoke` (`./opentr.sh stop`); `test` needs it UP.
   Only one OpenTranscribe stack runs at a time on GPU 1.
4. A quiet host slot (about 5 to 6 hours): other heavy jobs on the machine are paused first.
5. `scripts/dev/safe-precommit.sh run --all-files` and `... --hook-stage pre-push` are green on the head.

## Stages (each independently runnable and resumable; see `release.sh explain <stage>`)
```text
./scripts/release/release.sh reset 0.7.0         # clear rehearsal history before a REAL run
./scripts/release/release.sh preflight 0.7.0     # seconds, fails fast
./scripts/release/release.sh bump 0.7.0          # makes the version-bump commit; do not edit VERSION by hand
./scripts/release/release.sh verify 0.7.0
./scripts/release/release.sh test 0.7.0          # dev stack UP; full suites, e2e and the browser journeys
./scripts/release/release.sh build 0.7.0         # backend, backend-lite, frontend, docs
./scripts/release/release.sh scan 0.7.0          # an override needs --force-scan "reason" and is ledgered
./scripts/release/release.sh rehearse 0.7.0 --yes   # D (model download), fresh install, upgrade, lite
```
Then, on the same rehearsal images and back to back: the mutation verify for `lockout_admin` (#1373), alert
fault injection per rule (#791), a load run with the sizing numbers (#1174), the query re-measure (#1337).
The linux/arm64 legs build on the remote arm64 builder (`USE_REMOTE_BUILDER=true`); without it they run
under QEMU.

Each of `tag`, `publish`, `smoke` (stack stopped), `promote` and `finish` is a separate go from the owner.
Never chain them with `run --yes`. A red gate is investigated, never just re-run.

## Signed release and the merge order
One cosign key pair signs the container images and the update file list
(`docs/design/update_signing_plan.md`, `docs/design/container_image_signing_plan.md`, releasing.md,
"Release signing key"). The installer is served from `master` and installs the newest published
release, so `master` must receive the verifying installer only after a SIGNED release is the newest one:
before that, every new `curl | bash` install fails closed (v0.6.1 publishes no signature).

**Owner, once (before `verify` can pass):**
1. `scripts/ops/install-cosign.sh` installs the pinned, checksum-verified cosign (v3 or later).
2. `cd ~/secure-dir && cosign generate-key-pair` writes `cosign.key` (encrypted) and `cosign.pub`.
   The key stays outside every checkout, mode 0600. Store the key and its password in different places.
3. `scripts/release/signing-keys.sh add-public ~/secure-dir/cosign.pub`, then `signing-keys.sh check`.
   Commit `security/keys`, `scripts/lib/release-verify.sh` and `setup-opentranscribe.sh` together.
   `verify` fails (`signing-keyring-ready`) while the keyring is empty or differs.

**At `publish` and `finish`:** `export COSIGN_KEY=<path to cosign.key>` and
`read -rs COSIGN_PASSWORD && export COSIGN_PASSWORD`, run the stages, then `unset COSIGN_PASSWORD`.
- `preflight` and `publish` fail closed before any push without a usable key (`image-signing-ready`).
  `publish` signs the index digest it checked; `smoke` verifies the signatures; `promote` copies that
  digest to `:latest` and verifies it. Signatures go to the public Rekor log.
- `finish` signs `release-artifacts.sums` with the same key before `gh release create`; without a usable
  key it fails closed (`release-signing-key-configured`).
- `finish` then runs `verify-install-paths.sh --ref v0.7.0` against the published assets and records
  `signed-install-verified` (blocking). Confirm the assets too:
  `gh release view v0.7.0 --json assets --jq '.assets[].name'` lists `release-artifacts.sums` and its signature.

**Merge rule:** the PR `release/v0.7.0` -> `master` is merged ONLY after `finish` succeeded, as a merge
commit. Its `install-paths` check runs the default mode (the real one-liner, no override) and stays red
until the signed release is `latest`, so an early merge is visible. Then check
`git merge-base --is-ancestor v0.7.0 origin/master`.

## Pull request
The PR body lists one `Closes #N` per line (a comma list closes only the first issue). Verify issue state
and milestone after the merge.
