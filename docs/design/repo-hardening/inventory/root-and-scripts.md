# Root, `scripts/` and `backend/scripts/` inventory (ROOT-1)

Written by ROOT-1 on 2026-12-17 from `hardening/phase-1` at 317e394d8. Ledger: [`move-map.tsv`](move-map.tsv). Every verdict is `proposed`: XL-3 verifies, ROOT-2 and ROOT-3 apply. Read-only: nothing was moved or deleted.

## Counts

| | Before | After the ledger is applied | verified |
|---|---|---|---|
| Tracked root entries | 82 | 34 (the 33 of D1 plus `tools/`, held for RS-2) | corrected: after the ledger the root holds 33 entries, not 34 (32 present D1 entries incl. new deploy/, plus tools/; .git-blame-ignore-revs is FE-2); scripts/root\_sim.py |
| Compose files at the root | 37 | 1 | confirmed (git ls-files root docker-compose\*.yml = 37; simulated ledger leaves docker-compose.yml only) |
| Loose files at the top of `scripts/` | 176 (plus the two guides) | 0 | confirmed (git ls-files scripts depth 1 = 178 = 176 + README.md, CLAUDE.md; simulated ledger leaves the 2 guides) |
| Ledger rows | | 1090: 770 move, 290 keep, 30 DELETE | confirmed (awk over move-map.tsv: 1090 rows = 770 move, 290 keep, 30 DELETE) |
| Rows under `scripts/` | 925 tracked paths | 925 rows, one each (`--coverage scripts` shape holds) | corrected: 925 at 317e394d8, 930 at HEAD; 5 later scripts/guards files (baselines/ZERO, rust\_unused\_pub.txt, check\_baseline\_zero.py, check\_unused\_pub.py, scip.proto) lack rows |
| Rows under `backend/scripts/` | 22 | 22 rows: 8 keep, 6 move, 8 DELETE | confirmed (22 rows: 8 keep, 6 move, 8 DELETE); but see verdicts on lines 287, 296, 299 for 3 of the 8 DELETEs |
| `self-paths` = y | | 345 files that find others from their own location | confirmed (move-map.tsv self-paths=y count = 345) |

The layout guards, run on the tree the ledger produces (a simulation over `git ls-files` with the ledger applied, using `scripts/guards/check_layout.py` rules): `scripts` 176 findings before, 0 after; `root` 51 before, 1 after (`tools`, held).

## Ledger format

`move-map.tsv`, tab separated, header row, sorted by `old path`. Columns: `old path`; `new path` (a path, or the word `keep`, or the word `DELETE`, as L5 item 2 says); `action` (`move`, `keep` or `DELETE`, repeating the word so a reader of the README form also works); `work item` (who applies it: ROOT-2 for compose, ROOT-3 for the rest, AUD-2 for the three root documents, RS-2 for `tools/`); `contract row` (C-number from the README); `self-paths` (`y` when `rg -l 'BASH_SOURCE|dirname "\$0"|__file__'` style forms match: the move commit must fix those lines); `status` (`proposed`, `keep`, `held`). `tools/` is one directory row (179 files under `tools/engine-spikes`, not enumerated). Every other row is a file.

Ledger checks (step 7), run by a script over the TSV and `git ls-files`: no path twice as `old` (0); no `new` equal to another row's `old` (0); no two rows share a `new` (0); no `new` equals a tracked path that stays (0); every tracked path under `scripts/` has exactly one row (925 of 925); every `old` is tracked (the one exception is the directory row `tools/`). The merge rows below (`embeddings-gpu-b/-c`, `engine-fast-diarization`) are `DELETE` with the target named in the notes, so no two rows share a `new`.

## How consumers were found

`git grep -lwF` over all 11,683 tracked files for the path and the base name (and the module name for `.py`). Not counted as a consumer: the hardening plan, `scripts/README.md` and `scripts/CLAUDE.md` (an index lists everything), guard baselines and allowlists, `CHANGELOG.md`, `.gitleaksignore`, dated `docs/design/` plans, `backend/.test_durations`. "Strong" consumers are CI, hooks, scripts, compose, the manifest, docs-site, tests outside the file's own test, code. "Weak" (tests, `docs/` engineering notes) are shown after `weak:`. Rule applied: **DELETE only when nothing outside the excluded set mentions the file.** Files with only weak consumers are kept and listed in "Kept on weak evidence" for XL-3 or the owner.

## 1. Loose files at the top of `scripts/` (176)

Folder per D4 (prefix rule, then the placements the rule does not decide, see "Placements the D4 prefix rule does not decide"). Names do not change in a move (the layout guard accepts every current name).

| File | New folder | self-paths | Consumers (strong ; weak) | Note | verified |
|---|---|---|---|---|---|
| `analyze-test-timing.py` | `scripts/test/` | - | docs 2, docs-site 1, hook 1, other 1, script 3 ; weak: test 1 |  | corrected: "hook 1" was a comment at 317e394d8:.pre-commit-config.yaml:53, removed by 87d82af3e; no hook names it now. Other strong consumers remain, move holds |
| `audit-error-disclosure.py` | `scripts/guards/` | - | docs 1, docs-site 1, hook 1, other 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 5 non-excluded files vs 5 claimed) |
| `audit-route-coverage.py` | `scripts/guards/` | y | docs 1, docs-site 1, hook 1, script 2 ; weak: test 11 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 16 non-excluded files vs 16 claimed) |
| `audit-session-lifetime.py` | `scripts/guards/` | - | docs 4, docs-site 1, hook 1, other 10, script 3 ; weak: test 5 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 24 non-excluded files vs 24 claimed) |
| `audit-tests.py` | `scripts/guards/` | - | ci 1, docs 3, docs-site 4, hook 1, other 3, script 6 ; weak: docs 1, test 40 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 60 non-excluded files vs 59 claimed) |
| `bench-transcript-document.py` | `scripts/bench/` | y | docs 1, docs-site 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `bench_common.py` | `scripts/bench/` | y | script 8 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 9 non-excluded files vs 9 claimed) |
| `bench_identity.py` | `scripts/bench/` | y | script 6 ; weak: test 2 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 8 non-excluded files vs 8 claimed) |
| `benchmark_concurrency_sweep.sh` | `scripts/bench/` | y | none ; weak: test 1 |  | confirmed (only tests or docs/ notes name it: 1 hit(s); D4 placement and self-paths=y re-checked) |
| `benchmark_concurrent_uploads.py` | `scripts/bench/` | - | script 1 ; weak: docs 1, test 1 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 3 non-excluded files vs 3 claimed) |
| `benchmark_e2e.py` | `scripts/bench/` | - | script 7 ; weak: docs 3, test 1 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 11 non-excluded files vs 11 claimed) |
| `benchmark_parallel.py` | `scripts/bench/` | - | other 1, script 15 ; weak: docs 3, test 6 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 25 non-excluded files vs 25 claimed) |
| `benchmark_projection.py` | `scripts/bench/` | - | none ; weak: docs 1 |  | confirmed (only tests or docs/ notes name it: 1 hit(s); D4 placement and self-paths=- re-checked) |
| `benchmark_rag.py` | `scripts/bench/` | - | docs 4, docs-site 3, other 2, script 7 ; weak: docs 1, test 5 | C19: 2 user-page refs | confirmed (D4 folder, self-paths=- and consumers re-checked: 22 non-excluded files vs 22 claimed) |
| `benchmark_router.py` | `scripts/bench/` | y | none ; weak: docs 1 |  | confirmed (only tests or docs/ notes name it: 1 hit(s); D4 placement and self-paths=y re-checked) |
| `benchmark_summary.py` | `scripts/bench/` | - | docs-site 1, script 5 ; weak: test 3 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 9 non-excluded files vs 9 claimed) |
| `benchmark_transcription.sh` | **DELETE** | y | none | no consumer: see section 4 | confirmed (git grep -lF basename and -wF stem: only scripts/README.md, scripts/CLAUDE.md, guard baselines, dated plans; no CI, hook, compose, manifest, doc or test caller) |
| `benchmark_upload_baseline.py` | `scripts/bench/` | - | script 1 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 1 non-excluded files vs 1 claimed) |
| `benchmark_upload_matrix.py` | **DELETE** | - | none | no consumer: see section 4 | confirmed (git grep -lF basename and -wF stem: only scripts/README.md, scripts/CLAUDE.md, guard baselines, dated plans; no CI, hook, compose, manifest, doc or test caller) |
| `buf-breaking.sh` | `scripts/guards/` | y | docs-site 1, hook 1, other 2 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 4 non-excluded files vs 4 claimed) |
| `build-all.sh` | `scripts/build/` | y | docs 1, other 1 ; weak: docs 1, test 3 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 6 non-excluded files vs 6 claimed) |
| `build-elitr-question-set.py` | **DELETE** | y | none | no consumer: see section 4 | confirmed (git grep -lF basename and -wF stem: only scripts/README.md, scripts/CLAUDE.md, guard baselines, dated plans; no CI, hook, compose, manifest, doc or test caller) |
| `build-offline-package.sh` | `scripts/build/` | y | compose 1, docs 1, docs-site 3, script 7, windows 1 ; weak: docs 1, test 8 | C19: 4 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 22 non-excluded files vs 22 claimed) |
| `build-windows-installer.sh` | `scripts/build/` | y | script 1, windows 3 ; weak: test 5 | C19: 7 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 9 non-excluded files vs 9 claimed) |
| `build_probe_question_set.py` | `scripts/bench/` | - | script 1 ; weak: docs 1, test 1 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 3 non-excluded files vs 3 claimed) |
| `bulk-processing-cheatsheet.sh` | `scripts/dev/` | y | compose 1, docs 1, other 1 ; weak: test 2 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 5 non-excluded files vs 5 claimed) |
| `check-architecture-diagram-drift.py` | `scripts/guards/` | y | docs-site 1, hook 1, script 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 4 non-excluded files vs 4 claimed) |
| `check-dependency-parity.sh` | `scripts/guards/` | y | docs 1, other 1, script 1 ; weak: test 3 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 6 non-excluded files vs 6 claimed) |
| `check-docs-live.py` | `scripts/guards/` | y | ci 1, docs 1, docs-site 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 4 non-excluded files vs 4 claimed) |
| `check-image-hygiene.sh` | `scripts/guards/` | y | docs-site 2, other 2, script 2 ; weak: test 4 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 10 non-excluded files vs 10 claimed) |
| `check-licenses.py` | `scripts/security/` | y | ci 1, docs 1, docs-site 1, hook 1, other 1, script 2 ; weak: test 4 | C19: 1 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 11 non-excluded files vs 11 claimed) |
| `check-prometheus-rules.sh` | `scripts/guards/` | y | ci 1, docs-site 1, other 1 ; weak: test 1 | C19: 1 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 4 non-excluded files vs 4 claimed) |
| `check-public-headers.py` | `scripts/security/` | - | script 1 ; weak: test 2 |  | confirmed (D4 prefix check-\* says guards; deviation to security is explained in the placements list) |
| `check-requirements-resolve.py` | `scripts/guards/` | y | ci 2, docs 1, other 2, script 3 ; weak: test 4 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 12 non-excluded files vs 12 claimed) |
| `check-schema-drift.py` | `scripts/guards/` | y | docs 1, hook 1, other 3, script 1 ; weak: test 4 |  | corrected: "hook 1" was a comment at 317e394d8:.pre-commit-config.yaml:53, removed by 87d82af3e; no hook names it now. Other strong consumers remain, move holds |
| `check-venv-drift.py` | `scripts/guards/` | y | script 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `cleanup-test-data.py` | `scripts/dev/` | y | other 1, script 15 ; weak: docs 1, test 23 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 40 non-excluded files vs 40 claimed) |
| `cleanup-test-leftovers.sh` | `scripts/dev/` | y | script 3 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 4 non-excluded files vs 4 claimed) |
| `cleanup-test-users.py` | `scripts/dev/` | y | docs-site 1, script 10 ; weak: test 14 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 25 non-excluded files vs 25 claimed) |
| `collate_benchmark.py` | `scripts/bench/` | y | script 2 ; weak: docs 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 3 non-excluded files vs 3 claimed) |
| `common.sh` | `scripts/lib/` | y | ci 2, docs 1, docs-site 1, manifest 1, other 1, script 27 ; weak: test 44 | shipped (manifest): UPG-2 archives the old path | confirmed (D4 folder, self-paths=y and consumers re-checked: 78 non-excluded files vs 77 claimed) |
| `compare_baseline.py` | `scripts/bench/` | - | script 2 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `compare_probe_arms.py` | `scripts/bench/` | y | none ; weak: test 2 |  | confirmed (only tests or docs/ notes name it: 2 hit(s); D4 placement and self-paths=y re-checked) |
| `comprehensive-database-review.sql` | **DELETE** | - | none | no consumer: see section 4 | confirmed (git grep -lF basename and -wF stem: only scripts/README.md, scripts/CLAUDE.md, guard baselines, dated plans; no CI, hook, compose, manifest, doc or test caller) |
| `dependency-audit.py` | `scripts/security/` | y | ci 4, docs-site 1, other 1, script 3 ; weak: test 5 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 14 non-excluded files vs 14 claimed) |
| `dependency-diff.py` | `scripts/security/` | y | ci 1, script 2 ; weak: test 3 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 6 non-excluded files vs 6 claimed) |
| `dev-test-auth-config.py` | `scripts/test/` | y | script 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 1 non-excluded files vs 1 claimed) |
| `diagnose-file-integrity.sh` | **DELETE** | y | none | no consumer: see section 4 | confirmed (git grep -lF basename and -wF stem: only scripts/README.md, scripts/CLAUDE.md, guard baselines, dated plans; no CI, hook, compose, manifest, doc or test caller) |
| `docker-build-push.sh` | `scripts/build/` | y | ci 2, docs 9, docs-site 6, hook 1, other 5, script 28 ; weak: docs 6, test 24 | C19: 2 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 82 non-excluded files vs 81 claimed) |
| `docs-build.sh` | `scripts/build/` | y | ci 1, hook 1 ; weak: test 2 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 4 non-excluded files vs 4 claimed) |
| `download-models.py` | `scripts/ops/` | y | compose 2, docs 10, docs-site 28, manifest 1, other 23, script 19, windows 1 ; weak: docs 2, test 17 | shipped (manifest): UPG-2 archives the old path | confirmed (D4 folder, self-paths=y and consumers re-checked: 105 non-excluded files vs 103 claimed) |
| `download-models.sh` | `scripts/ops/` | y | compose 2, docs 9, docs-site 22, manifest 1, other 18, script 17, windows 1 ; weak: docs 2, test 10 | shipped (manifest): UPG-2 archives the old path; C19: 48 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 84 non-excluded files vs 82 claimed) |
| `download-password-blocklist.sh` | `scripts/ops/` | y | manifest 1, script 1 | shipped (manifest): UPG-2 archives the old path | confirmed (D4 folder, self-paths=y and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `engine-asr-runs.py` | `scripts/bench/` | y | none ; weak: test 1 |  | confirmed (only backend/tests/unit/test\_engine\_asr\_runs.py; D4 engine-\* says engine, bench deviation explained by bare-name imports) |
| `engine-cargo-hook.sh` | `scripts/engine/` | y | ci 1, docs 1, docs-site 2, hook 1, other 4, script 3 ; weak: test 3 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 16 non-excluded files vs 15 claimed) |
| `engine-image-build.sh` | `scripts/engine/` | y | compose 1, docs 2, other 1, script 6 ; weak: test 4 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 14 non-excluded files vs 14 claimed) |
| `engine-smoke.sh` | `scripts/engine/` | y | docs 1, docs-site 1, script 7 ; weak: test 6 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 16 non-excluded files vs 15 claimed) |
| `engine-spikes-gate.sh` | `scripts/engine/` | y | hook 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 1 non-excluded files vs 1 claimed) |
| `engine-test-ffmpeg.sh` | `scripts/engine/` | y | ci 1, docs 1, other 5, script 4 ; weak: test 3 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 15 non-excluded files vs 14 claimed) |
| `engine_metrics_snapshot.py` | `scripts/bench/` | y | script 1 ; weak: test 2 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 3 non-excluded files vs 3 claimed) |
| `engine_probe_rss.py` | `scripts/engine/` | - | script 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `engine_probes.py` | `scripts/engine/` | y | script 1 ; weak: docs 1, test 2 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 4 non-excluded files vs 4 claimed) |
| `export_hypotheses.py` | `scripts/bench/` | y | script 7 ; weak: test 3 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 10 non-excluded files vs 10 claimed) |
| `feature_inventory.py` | `scripts/dev/` | y | script 2 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 3 non-excluded files vs 3 claimed) |
| `feature_inventory_backend.py` | `scripts/dev/` | - | script 1 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 1 non-excluded files vs 1 claimed) |
| `feature_inventory_diff.py` | `scripts/dev/` | - | script 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `fetch-rag-eval-data.sh` | `scripts/bench/` | y | docs-site 1, hook 1, other 2, script 3 ; weak: docs 1, test 3 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 11 non-excluded files vs 11 claimed) |
| `fix-database-issues.sql` | **DELETE** | - | none | no consumer: see section 4 | confirmed (git grep -lF basename and -wF stem: only scripts/README.md, scripts/CLAUDE.md, guard baselines, dated plans; no CI, hook, compose, manifest, doc or test caller) |
| `fix-false-error-files.sql` | **DELETE** | - | none | no consumer: see section 4 | confirmed (git grep -lF basename and -wF stem: only scripts/README.md, scripts/CLAUDE.md, guard baselines, dated plans; no CI, hook, compose, manifest, doc or test caller) |
| `fix-model-permissions.sh` | `scripts/ops/` | y | compose 1, docs 4, docs-site 7, manifest 1, script 4 ; weak: test 4 | shipped (manifest): UPG-2 archives the old path; C19: 9 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 21 non-excluded files vs 21 claimed) |
| `fix-shared-volume-perms.sh` | `scripts/ops/` | y | docs-site 1, other 1 ; weak: test 3 |  | corrected: D4 prefix fix-\* puts it in scripts/dev/; ops is a deviation not listed under "Placements the D4 prefix rule does not decide" (not in release-manifest.txt) |
| `frontend-check.sh` | `scripts/dev/` | y | ci 1, docs 4, docs-site 2, hook 1, other 1, script 3 ; weak: test 2 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 16 non-excluded files vs 14 claimed) |
| `gate-container-python.sh` | `scripts/test/` | y | script 3 ; weak: test 4 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 8 non-excluded files vs 7 claimed) |
| `gen-engine-proto.sh` | `scripts/build/` | y | docs-site 1, hook 1, other 6, script 3 ; weak: test 4 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 15 non-excluded files vs 15 claimed) |
| `generate-architecture-diagrams.sh` | `scripts/build/` | y | docs-site 4, hook 1, script 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 7 non-excluded files vs 7 claimed) |
| `generate-engine-model-catalog.py` | `scripts/build/` | y | docs 1, hook 1, other 3 ; weak: test 4 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 9 non-excluded files vs 9 claimed) |
| `generate-openapi.py` | `scripts/build/` | y | ci 1, docs 2, docs-site 1, hook 1, script 3 ; weak: test 2 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 10 non-excluded files vs 10 claimed) |
| `generate-pipeline-docs.py` | `scripts/build/` | y | ci 1, docs 1, docs-site 6, other 2, script 1 ; weak: test 2 | C19: 8 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 13 non-excluded files vs 13 claimed) |
| `generate-platform-access-matrix.py` | `scripts/build/` | y | docs 1 ; weak: docs 1, test 3 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 5 non-excluded files vs 5 claimed) |
| `generate-roadmap.py` | `scripts/build/` | y | ci 1, docs 1, docs-site 3, script 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 7 non-excluded files vs 7 claimed) |
| `generate-sbom-report.py` | `scripts/security/` | y | docs 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `generate-ssl-cert.sh` | `scripts/ops/` | y | compose 1, docs-site 4, manifest 1, other 1, script 7 ; weak: test 4 | shipped (manifest): UPG-2 archives the old path; C19: 3 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 18 non-excluded files vs 18 claimed) |
| `generate-transcript-schema.py` | `scripts/build/` | y | docs 1, other 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 3 non-excluded files vs 3 claimed) |
| `gpu-device-order-probe.py` | `scripts/engine/` | - | docs 2 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `gpu-scale-smoke.sh` | `scripts/test/` | y | compose 1, docs 1, docs-site 2, script 2 ; weak: test 7 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 14 non-excluded files vs 13 claimed) |
| `inject-eval-corpus.sh` | `scripts/bench/` | y | docs-site 1, other 2, script 4 ; weak: docs 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 8 non-excluded files vs 8 claimed) |
| `install-cosign.sh` | `scripts/ops/` | y | docs 2, docs-site 2, script 7 ; weak: test 1 | C19: 1 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 12 non-excluded files vs 12 claimed) |
| `install-offline-package.sh` | `scripts/ops/` | y | compose 1, docs-site 2, script 2 ; weak: test 10 | C19: 1 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 15 non-excluded files vs 15 claimed) |
| `judge_chat_answers.py` | `scripts/bench/` | y | none ; weak: test 1 |  | confirmed (only tests or docs/ notes name it: 1 hit(s); D4 placement and self-paths=y re-checked) |
| `kernel-builder.sh` | `scripts/engine/` | y | docs-site 1, other 3, script 1 ; weak: docs 1, test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 7 non-excluded files vs 7 claimed) |
| `lane-check.sh` | `scripts/dev/` | y | docs 1, docs-site 2, other 1, script 2 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 9 non-excluded files vs 7 claimed) |
| `licenses-allowlist.txt` | `scripts/security/` | - | ci 1, docs-site 1, script 1 ; weak: test 1 | C19: 1 user-page refs | confirmed (D4 folder, self-paths=- and consumers re-checked: 4 non-excluded files vs 4 claimed) |
| `link-shared-node-modules.sh` | `scripts/dev/` | y | script 1 ; weak: docs 1, test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 3 non-excluded files vs 3 claimed) |
| `lite-smoke.sh` | `scripts/test/` | y | docs 1, docs-site 1, script 3 ; weak: test 4 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 9 non-excluded files vs 9 claimed) |
| `measure_embedding_window.py` | `scripts/bench/` | - | docs 1, other 1 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `mock-asr-server.py` | `scripts/test/` | y | compose 1, docs 1, docs-site 1, script 1 ; weak: test 4 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 8 non-excluded files vs 8 claimed) |
| `mock-llm-server.py` | `scripts/test/` | - | compose 1, docs 2, docs-site 3, script 5 ; weak: test 9 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 21 non-excluded files vs 20 claimed) |
| `models-backup.py` | `scripts/ops/` | y | none ; weak: test 1 |  | confirmed (only tests or docs/ notes name it: 1 hit(s); D4 placement and self-paths=y re-checked) |
| `mutation-baselines.tsv` | `scripts/test/` | - | docs 1, other 1, script 3 ; weak: test 5 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 11 non-excluded files vs 10 claimed) |
| `mutation-verify-apply.py` | `scripts/test/` | - | script 2 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `mypy-hook-negative-control.sh` | `scripts/guards/` | y | ci 1, docs-site 1, hook 1, script 1 ; weak: docs 1, test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 6 non-excluded files vs 6 claimed) |
| `mypy_negative_control_fixture.py.txt` | `scripts/guards/` | - | script 1 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 1 non-excluded files vs 1 claimed) |
| `nemo-parity-refs.sh` | `scripts/engine/` | y | docs 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `offline-common.sh` | `scripts/lib/` | - | script 2 ; weak: test 2 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 5 non-excluded files vs 4 claimed) |
| `opentr-info.sh` | `scripts/cli/` | - | script 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `opentr-offline.sh` | `scripts/ops/` | - | docs-site 1, script 2 ; weak: test 6 | C19: 1 user-page refs | confirmed (D4 folder, self-paths=- and consumers re-checked: 9 non-excluded files vs 9 claimed) |
| `opentr-targets.sh` | `scripts/cli/` | - | script 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `orphan-check.sh` | `scripts/dev/` | y | docs 1, script 1 ; weak: docs 1, test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 4 non-excluded files vs 4 claimed) |
| `orphan_check.py` | `scripts/dev/` | y | script 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `overview_content_oracle.py` | `scripts/bench/` | y | none ; weak: test 2 |  | confirmed (only tests or docs/ notes name it: 2 hit(s); D4 placement and self-paths=y re-checked) |
| `paper_benchmark.py` | `scripts/bench/` | - | script 11 ; weak: docs 3, test 1 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 16 non-excluded files vs 15 claimed) |
| `parity_gate.py` | `scripts/bench/` | y | docs 1, other 2, script 18 ; weak: docs 6, test 14 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 41 non-excluded files vs 41 claimed) |
| `playback-load-test.py` | `scripts/bench/` | y | script 2 ; weak: docs 2, test 3 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 7 non-excluded files vs 7 claimed) |
| `probe_chat_rag.py` | `scripts/bench/` | - | script 7 ; weak: docs 2, test 11 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 20 non-excluded files vs 20 claimed) |
| `public-smoke.sh` | `scripts/security/` | y | script 2 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 3 non-excluded files vs 3 claimed) |
| `push-security-reports.sh` | `scripts/security/` | y | docs 1, other 1, script 2 ; weak: test 2 |  | corrected: D4 prefix push-\* puts it in scripts/build/; security is a deviation not listed under the placements section |
| `rag_corpus_agreement.py` | `scripts/bench/` | - | none ; weak: docs 1, test 1 |  | confirmed (only tests or docs/ notes name it: 2 hit(s); D4 placement and self-paths=- re-checked) |
| `reindex_eval_corpus.py` | `scripts/bench/` | y | script 1 ; weak: docs 1, test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 3 non-excluded files vs 3 claimed) |
| `release-rehearse-safe.sh` | **DELETE** | y | none | no consumer: see section 4 | confirmed (git grep -lF basename and -wF stem: only scripts/README.md, scripts/CLAUDE.md, guard baselines, dated plans; no CI, hook, compose, manifest, doc or test caller) |
| `release-tidy.sh` | `scripts/release/` | y | docs 2, docs-site 1, script 2 ; weak: test 2 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 8 non-excluded files vs 7 claimed) |
| `release.sh` | `scripts/release/` | y | ci 2, docs 10, docs-site 6, other 2, script 30 ; weak: docs 3, test 21 | C19: 2 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 74 non-excluded files vs 74 claimed) |
| `rerun-failed.sh` | `scripts/test/` | y | other 1, script 1 ; weak: test 3 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 6 non-excluded files vs 5 claimed) |
| `reset-retries.sh` | **DELETE** | y | none | no consumer: see section 4 | confirmed (git grep -lF basename and -wF stem: only scripts/README.md, scripts/CLAUDE.md, guard baselines, dated plans; no CI, hook, compose, manifest, doc or test caller) |
| `rttm_io.py` | `scripts/bench/` | - | script 3 ; weak: test 2 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 5 non-excluded files vs 5 claimed) |
| `run-auth-e2e.sh` | `scripts/test/` | y | docs 1, docs-site 1, script 2 ; weak: test 9 |  | confirmed (consumers exist: 16 non-excluded files vs 13 claimed, category split differs) |
| `run-backend-tests.sh` | `scripts/test/` | y | docs 7, docs-site 2, other 3, script 6 ; weak: test 53 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 73 non-excluded files vs 71 claimed) |
| `run-dev-tests.sh` | `scripts/test/` | y | compose 2, docs 5, docs-site 4, other 3, script 17 ; weak: test 40 | C19: 1 user-page refs | confirmed (consumers exist: 74 non-excluded files vs 71 claimed, category split differs) |
| `run-diarization-gpu-tests.sh` | `scripts/test/` | y | docs 1, docs-site 1, other 2, script 4 ; weak: docs 1, test 3 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 14 non-excluded files vs 12 claimed) |
| `run-integration-tests.sh` | `scripts/test/` | y | ci 1, docs 9, docs-site 4, other 3, script 20 ; weak: docs 2, test 49 | C19: 2 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 90 non-excluded files vs 88 claimed) |
| `run-mutation-tests.sh` | `scripts/test/` | y | docs 2, docs-site 1, hook 1, other 3, script 15 ; weak: test 17 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 40 non-excluded files vs 39 claimed) |
| `run-summary-eval.sh` | `scripts/bench/` | y | docs-site 2, script 1 ; weak: test 3 | C19: 1 user-page refs | corrected: D4 prefix run-\* puts it in scripts/test/; bench is a deviation not listed under the placements section |
| `run_benchmark.py` | `scripts/bench/` | y | other 1, script 9 ; weak: docs 1, test 3 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 14 non-excluded files vs 14 claimed) |
| `run_report.py` | `scripts/bench/` | y | none ; weak: docs 1, test 1 |  | confirmed (only tests or docs/ notes name it: 2 hit(s); D4 placement and self-paths=y re-checked) |
| `safe-precommit-selftest.sh` | `scripts/dev/` | y | docs 1, script 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 3 non-excluded files vs 3 claimed) |
| `safe-precommit.sh` | `scripts/dev/` | y | ci 1, docs 6, docs-site 2, script 3 ; weak: docs 1, test 1 | C19: 1 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 15 non-excluded files vs 14 claimed) |
| `scale-data.sh` | `scripts/bench/` | y | docs 1, other 2, script 2 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 6 non-excluded files vs 6 claimed) |
| `score_asr_parity.py` | `scripts/bench/` | y | docs-site 2, other 5, script 16 ; weak: docs 4, test 10 | C19: 1 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 37 non-excluded files vs 37 claimed) |
| `score_cluster_parity.py` | `scripts/bench/` | y | docs 1, script 4 ; weak: docs 3, test 2 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 10 non-excluded files vs 10 claimed) |
| `score_diar_parity.py` | `scripts/bench/` | y | docs 1, other 4, script 9 ; weak: docs 2, test 5 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 21 non-excluded files vs 21 claimed) |
| `score_live_latency.py` | `scripts/bench/` | - | other 3, script 4 ; weak: docs 1, test 3 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 11 non-excluded files vs 11 claimed) |
| `security-scan.sh` | `scripts/security/` | y | ci 1, docs 4, docs-site 4, other 2, script 22 ; weak: docs 1, test 20 | C19: 2 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 55 non-excluded files vs 54 claimed) |
| `seed-fresh-deployment.sh` | `scripts/dev/` | y | script 2 ; weak: test 5 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 7 non-excluded files vs 7 claimed) |
| `seed-query-review.sh` | `scripts/bench/` | y | docs 2, docs-site 1, other 1, script 3 ; weak: test 1 |  | confirmed (D4 seed-\* says dev; bench deviation explained: exec of sibling scale-data.sh) |
| `session-lifetime-allowlist.txt` | `scripts/guards/allowlists/` | - | docs 2, script 2 ; weak: test 1 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 5 non-excluded files vs 5 claimed) |
| `setup-remote-builder.sh` | `scripts/build/` | y | docs-site 1, script 5 ; weak: docs 1, test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 9 non-excluded files vs 8 claimed) |
| `setup-watch-source-test-data.sh` | `scripts/test/` | y | compose 1, docs 1, docs-site 1, script 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 5 non-excluded files vs 4 claimed) |
| `smoke-container-free.sh` | `scripts/test/` | y | none ; weak: test 1 |  | confirmed (only tests or docs/ notes name it: 1 hit(s); D4 placement and self-paths=y re-checked) |
| `soak_corpus_manifest.py` | `scripts/bench/` | - | script 1 ; weak: test 2 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 4 non-excluded files vs 3 claimed) |
| `soak_seed_audio.py` | `scripts/bench/` | - | none ; weak: test 1 |  | confirmed (only tests or docs/ notes name it: 1 hit(s); D4 placement and self-paths=- re-checked) |
| `speaker-profiles-backup.sh` | `scripts/ops/` | y | script 2 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `stack-app-runs.py` | `scripts/bench/` | y | other 1, script 4 ; weak: docs 1, test 2 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 9 non-excluded files vs 8 claimed) |
| `stack-images.py` | `scripts/test/` | y | docs-site 2, script 3 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 7 non-excluded files vs 6 claimed) |
| `stage_timing_report.py` | `scripts/bench/` | y | docs-site 1 ; weak: test 1 | C19: 1 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `test-all-auth.sh` | `scripts/test/` | y | docs 1 ; weak: docs 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `test-download-recovery.sh` | **DELETE** | y | none | no consumer: see section 4 | confirmed (git grep -lF basename and -wF stem: only scripts/README.md, scripts/CLAUDE.md, guard baselines, dated plans; no CI, hook, compose, manifest, doc or test caller) |
| `test-fedramp.sh` | `scripts/test/` | y | script 1 ; weak: docs 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `test-frontend-dev-nonroot.sh` | **DELETE** | y | none | no consumer: see section 4 | confirmed (git grep -lF basename and -wF stem: only scripts/README.md, scripts/CLAUDE.md, guard baselines, dated plans; no CI, hook, compose, manifest, doc or test caller) |
| `test-lan-install.sh` | `scripts/test/` | y | docs-site 1 ; weak: test 2 | C19: 3 user-page refs | confirmed (D4 folder, self-paths=y and consumers re-checked: 3 non-excluded files vs 3 claimed) |
| `test-ldap-auth.sh` | `scripts/test/` | y | script 1 ; weak: docs 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `test-matrix.sh` | `scripts/test/` | y | docs 3, docs-site 3, other 2, script 11 ; weak: test 12 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 33 non-excluded files vs 31 claimed) |
| `test-playlist-recovery-fix.sh` | **DELETE** | y | none | no consumer: see section 4 | confirmed (git grep -lF basename and -wF stem: only scripts/README.md, scripts/CLAUDE.md, guard baselines, dated plans; no CI, hook, compose, manifest, doc or test caller) |
| `test-search-indexing-recovery.sh` | **DELETE** | y | none | no consumer: see section 4 | confirmed (git grep -lF basename and -wF stem: only scripts/README.md, scripts/CLAUDE.md, guard baselines, dated plans; no CI, hook, compose, manifest, doc or test caller) |
| `test-watch-e2e.sh` | `scripts/test/` | - | docs 2, docs-site 1, script 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 5 non-excluded files vs 5 claimed) |
| `testrun-registry.sh` | `scripts/test/` | y | other 1, script 8 ; weak: test 4 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 13 non-excluded files vs 13 claimed) |
| `triage-mutants.py` | `scripts/test/` | - | hook 1 ; weak: test 1 |  | corrected: no hook runs it (only a comment, removed by 87d82af3e); sole consumer backend/tests/notes/mutation-testing.md:41 (weak), so it belongs on the section 4 weak-evidence list |
| `uninstall-offline-package.sh` | `scripts/ops/` | - | script 1 ; weak: test 3 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 4 non-excluded files vs 4 claimed) |
| `update-a11y-baseline.py` | `scripts/dev/` | y | none ; weak: test 4 |  | confirmed (only tests or docs/ notes name it: 4 hit(s); D4 placement and self-paths=y re-checked) |
| `validate-deployments.sh` | `scripts/guards/` | y | ci 1, docs-site 1, script 4 ; weak: test 3 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 9 non-excluded files vs 9 claimed) |
| `verify-embedding-models.py` | `scripts/guards/` | - | docs 2, docs-site 1, other 2 ; weak: test 1 | C19: 1 user-page refs | confirmed (D4 folder, self-paths=- and consumers re-checked: 6 non-excluded files vs 6 claimed) |
| `verify-eval-corpus-settled.py` | `scripts/bench/` | y | script 1 |  | corrected: D4 prefix verify-\* puts it in scripts/guards/; bench is a deviation (it is called by inject-eval-corpus.sh, a bench file) not listed under the placements section |
| `verify-install-paths.sh` | `scripts/guards/` | y | ci 1, docs 2, docs-site 2, script 4 ; weak: test 4 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 13 non-excluded files vs 13 claimed) |
| `verify_vendored.py` | `scripts/guards/` | - | other 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=- and consumers re-checked: 2 non-excluded files vs 2 claimed) |
| `voiceprint-backup.py` | `scripts/ops/` | - | manifest 1, script 2 ; weak: test 3 | shipped (manifest): UPG-2 archives the old path | confirmed (D4 folder, self-paths=- and consumers re-checked: 6 non-excluded files vs 6 claimed) |
| `voiceprint-short-clip-eval.sh` | `scripts/bench/` | y | other 1 ; weak: docs 1 |  | corrected: D4 prefix voiceprint-\* puts it in scripts/ops/; bench is a deviation not listed under the placements section |
| `voiceprint-upgrade-rehearsal.sh` | `scripts/bench/` | y | script 1 ; weak: test 1 |  | confirmed (D4 voiceprint-\* says ops; bench deviation explained: package imports e2e\_bench) |
| `zap-baseline.sh` | `scripts/security/` | y | other 1, script 1 ; weak: test 1 |  | confirmed (D4 folder, self-paths=y and consumers re-checked: 3 non-excluded files vs 3 claimed) |

### Placements the D4 prefix rule does not decide

- `common.sh`, `offline-common.sh` go to `scripts/lib/`: they are sourced libraries (L3 rule 2; D4 `lib/` "shared sourced libraries"). `common.sh` is in the manifest and sourced by `opentranscribe.sh` by path, so the manifest row changes with it (UPG-2 archives the old path; the 0.7.0 manager re-fetches).
- `opentr-info.sh`, `opentr-targets.sh` go to `scripts/cli/` (D3): sourced by `opentr.sh` only. CLI-1 may add its group modules beside them.
- `seed-query-review.sh` goes to `bench/` with `scale-data.sh` (it is a one-line `exec` of its sibling by `${SCRIPT_DIR}`); the prefix rule would split them across `dev/` and `bench/`.
- `engine-asr-runs.py`, `engine_metrics_snapshot.py` go to `bench/` not `engine/`: they import `export_hypotheses` and `bench_identity` by bare name, and those live with the benchmark modules. `engine_probes.py` and `engine_probe_rss.py` import only each other and stay together in `engine/`.
- `voiceprint-upgrade-rehearsal.sh` and the `voiceprint_upgrade_rehearsal/` package go to `bench/`: the package imports `e2e_bench` by bare name (`ops.py`, `seeding.py`).
- `release.sh`, `release-tidy.sh` go to `scripts/release/` (D4 `release*`). Both are documented by path (CLAUDE.md, `.claude/settings.json` ask rules, 37 developer-guide lines): the path rewrite must reach them (section 8).
- `install-cosign.sh` goes to `ops/` by the `install-*` prefix. It is not in the manifest, but `docs-site/docs/operations/verify-images.md` tells a reader to run it (C19).
- `check-licenses.py`, `licenses-allowlist.txt`, `dependency-audit.py`, `dependency-diff.py`, `check-public-headers.py`, `public-smoke.sh` go to `security/` (they are the licence, advisory and deployed-surface gates; the `check-*` prefix alone would put them in `guards/`). `check-image-hygiene.sh` and `check-prometheus-rules.sh` stay with `guards/`.
- `session-lifetime-allowlist.txt` goes to `guards/allowlists/`, next to the other allowlists; `session_lifetime_audit/allowlist.py` names it by a sibling path (section 8).
- `testrun-registry.sh` goes to `test/` by the `testrun-*` prefix. Two integration tests execute it by path; `scripts/lib/test-data-sweep.sh` sources it by relative path (section 8).
- `gate-container-python.sh` and `stack-images.py` go to `test/` (called by `scripts/lib/gate-container.sh` and `scripts/release/60-test.sh`).
- `mock-asr-server.py`, `mock-llm-server.py` go to `test/`: compose overlays mount them by path, so ROOT-2 owns the volume lines (ledger rows for the paths are in section 8).
- `engine-spikes-gate.sh` moves to `engine/` now and RS-2 deletes it there with `tools/engine-spikes`; leaving it loose would keep `guard-scripts-layout` from ending empty.
- `bench_common.py`, `bench_identity.py`, `rttm_io.py`, `parity_gate.py`, `score_*_parity.py`, `export_hypotheses.py`, `probe_chat_rag.py` are imported by bare name from the benchmark packages, so they must share a `sys.path` root with them: all go to `bench/`, as do the packages. Only two bare-name imports crossed folders in the first draft (both fixed above); a script that finds `scripts/` for `sys.path` must now find `scripts/bench/` (the `self-paths` flag).

## 2. Directories of `scripts/` (moved as a unit; one ledger row per file)

A directory is never split. Every one has consumers outside itself, so none is a whole-directory DELETE. A package keeps its dotted name; the tool rewrites `scripts.<pkg>` and bare `<pkg>` imports, `python -m`, `mock.patch` strings (counts of importers outside the package below).

| Directory | Files | New folder | self-paths files | Importers outside (tests/scripts/other) | Other consumers | verified |
|---|---|---|---|---|---|---|
| `align_oracle/` | 2 | `scripts/bench/align_oracle/` | 1 | 0  | docs 2, other 3, tests 1 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `audit_tests/` | 14 | `scripts/guards/audit_tests/` | 0 | 3 {'tests': 2, 'scripts': 1} | docs 2, hook 1, script 4, tests 7 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `bench_parallel/` | 15 | `scripts/bench/bench_parallel/` | 0 | 17 {'tests': 4, 'scripts': 13} | docs 2, other 2, script 14, tests 12 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `chat_probe/` | 8 | `scripts/bench/chat_probe/` | 1 | 3 {'tests': 2, 'scripts': 1} | script 1, tests 5 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `cleanup_test_data/` | 10 | `scripts/dev/cleanup_test_data/` | 1 | 1 {'tests': 1} | hook 1, other 1, script 2, tests 4 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `demo/` | 9 | `scripts/ops/demo/` | 5 | 0  | docs 32, hook 1, other 90, script 17, tests 60 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `e2e/` | 9 | `scripts/test/e2e/` | 6 | 0  | docs 68, hook 1, other 34, script 46, tests 230 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `e2e_bench/` | 8 | `scripts/bench/e2e_bench/` | 0 | 7 {'tests': 1, 'scripts': 6} | script 8, tests 2 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `encoder_oracle/` | 7 | `scripts/bench/encoder_oracle/` | 6 | 0  | docs 2, other 11, tests 17 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `engine_fixtures/` | 10 | `scripts/engine/fixtures/` | 4 | 0  | docs 2, other 4, tests 31 | confirmed (10 files; not imported as a package, so the rename to fixtures is safe; note 4+ backend/tests/fixtures/engine\_assembly/\*.out.json embed "scripts/engine\_fixtures/..." generator strings) |
| `gender_head/` | 11 | `scripts/bench/gender_head/` | 1 | 7 {'tests': 3, 'scripts': 4} | docs 2, script 4, tests 3 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `guards/` | 100 | stays | 40 | 0  | ci 2, docs 42, hook 1, other 72, script 23, tests 172 | corrected: 100 files at 317e394d8, 105 at HEAD; the 5 added later have no ledger row, so --coverage scripts fails until ROOT-2 adds keep rows |
| `lib/` | 87 | stays | 22 | 0  | ci 2, docs 164, hook 1, other 1443, script 147, tests 311 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `live_goldens/` | 19 | `scripts/bench/live_goldens/` | 12 | 0  | ci 1, other 8, script 1, tests 15 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `model_download/` | 3 | `scripts/ops/model_download/` | 0 | 1 {'scripts': 1} | docs 2, hook 1, other 1, script 6, tests 4 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `model_parity/` | 23 | `scripts/bench/model_parity/` | 18 | 0  | ci 1, docs 7, other 5, script 7, tests 14 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `notes/` | 9 | stays | 0 | 0  | ci 1, docs 176, hook 1, other 185, script 53, tests 132 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `paper_bench/` | 35 | `scripts/bench/paper_bench/` | 2 | 17 {'tests': 15, 'scripts': 2} | docs 6, other 1, script 3, tests 16 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `parity/` | 27 | `scripts/bench/parity/` | 3 | 45 {'tests': 13, 'scripts': 32} | ci 4, docs 132, hook 1, other 159, script 92, tests 151 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `perf/` | 49 | `scripts/bench/perf/` | 8 | 0  | ci 1, docs 18, hook 1, other 13, script 6, tests 26 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `pii_oracle/` | 6 | `scripts/bench/pii_oracle/` | 2 | 0  | other 6, script 6, tests 6 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `pki/` | 7 | `scripts/ops/pki/` | 5 | 0  | docs 45, other 96, script 16, tests 81 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `rag-eval-manifests/` | 20 | `scripts/bench/rag-eval-manifests/` | 0 | 0  | script 2, tests 1 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `rag_bench/` | 14 | `scripts/bench/rag_bench/` | 1 | 7 {'tests': 6, 'scripts': 1} | docs 1, script 1, tests 6 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `release/` | 30 | stays | 19 | 0  | ci 14, docs 223, hook 1, other 388, script 144, tests 365 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `release-tests/` | 46 | stays | 21 | 0  | ci 1, docs 34, hook 1, other 5, script 20, tests 88 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `session_lifetime_audit/` | 8 | `scripts/guards/session_lifetime_audit/` | 1 | 3 {'tests': 2, 'scripts': 1} | docs 1, hook 1, script 1, tests 2 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `spacy_oracle/` | 5 | `scripts/bench/spacy_oracle/` | 2 | 0  | other 12, tests 7 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `speaker_bank/` | 37 | `scripts/bench/speaker_bank/` | 9 | 34 {'tests': 21, 'scripts': 13} | docs 4, other 5, script 19, tests 28 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `speaker_stitch/` | 28 | `scripts/bench/speaker_stitch/` | 1 | 2 {'tests': 2} | tests 2 | corrected: only backend/tests/unit/test\_speaker\_stitch.py and test\_speaker\_stitch\_score.py consume it (weak evidence); not on the section 4 weak-evidence list |
| `stack_app/` | 13 | `scripts/bench/stack_app/` | 2 | 3 {'tests': 2, 'scripts': 1} | script 1, tests 2 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `summary_bench/` | 15 | `scripts/bench/summary_bench/` | 1 | 2 {'tests': 1, 'scripts': 1} | script 1, tests 2 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `tests/` | 4 | `scripts/test/selftests/` | 3 | 0  | ci 7, docs 249, hook 1, other 977, script 271, tests 2225 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `vad_source/` | 10 | `scripts/bench/vad_source/` | 2 | 2 {'tests': 2} | docs 4, other 1, script 1, tests 2 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `vendor_sim/` | 17 | `scripts/bench/vendor_sim/` | 2 | 6 {'tests': 5, 'scripts': 1} | docs 3, script 5, tests 5 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `voiceprint_upgrade_rehearsal/` | 9 | `scripts/bench/voiceprint_upgrade_rehearsal/` | 1 | 2 {'tests': 1, 'scripts': 1} | script 1, tests 1 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
| `wn_oracle/` | 23 | `scripts/bench/wn_oracle/` | 7 | 0  | docs 9, other 10, script 8, tests 14 | confirmed (file count, ledger new folder, self-paths count and outside importer count re-counted; scripts/sec2.py + git grep import forms) |
## 3. `backend/scripts/` (22 files)

D4: keep only what the image runs; benchmark files move to `scripts/bench/` or go.

| File | Verdict | Evidence | verified |
|---|---|---|---|
| `README.md` | keep | keep: the folder guide (AUD-2 shortens it) | confirmed |
| `api-start.sh` | keep | keep: `backend/Dockerfile.prod`, `.lite`, `backend/.dockerignore`, 4 `backend/app` references, `test_api_entrypoint.py` | confirmed (Dockerfile.prod:334, Dockerfile.lite:259, backend/.dockerignore:97, 4 backend/app files, test\_api\_entrypoint.py) |
| `benchmark_boundary.py` | move | move to `scripts/bench/diarization_boundary/`: docs-site developer guide, `test_boundary_regression.py`, `scripts/engine_fixtures/assembly_cases.py`. It runs in the backend container (reads `/app/benchmark`, `/app/docs`); see problem P6 | confirmed (consumers as stated; placement is P6, coordinator decides) |
| `benchmark_queries.py` | **DELETE** | no consumer outside the excluded set (section 4) | confirmed (git grep -w: only backend/scripts/README.md, a dated plan, docstrings baseline) |
| `boundary_replay.py` | move | move (same folder): imported by `benchmark_boundary.py` by bare name | corrected: imported as scripts.boundary\_replay (backend-rooted), not bare name, by benchmark\_boundary.py:194 and integration/test\_boundary\_regression.py:167; move breaks it (P6) |
| `celery_pool_healthcheck.py` | keep | keep: every worker healthcheck in `docker-compose.yml`, both Dockerfiles, `test_celery_pool_healthcheck.py` | corrected: no Dockerfile names it; consumers are docker-compose.yml, docker-compose.gpu-scale.yml, backend/.dockerignore:95 whitelist, test\_celery\_pool\_healthcheck.py. Keep holds |
| `compare_benchmarks.py` | **DELETE** | no consumer outside the excluded set (section 4) | confirmed (git grep -w: only backend/scripts/README.md, docstrings baseline) |
| `create_minio_bucket.py` | **DELETE** | no consumer outside the excluded set (section 4) | confirmed (no caller; startup creates the bucket). Note: D4 text keeps "bucket and index creation" in backend/scripts, but backend/.dockerignore:90-101 keeps it out of the image |
| `create_opensearch_indexes.py` | keep | keep (weak): its only consumer is `test_opensearch_no_default_credentials.py`; backend startup creates the indexes itself, XL-3 may delete it with that test | confirmed (sole consumer backend/tests/unit/test\_opensearch\_no\_default\_credentials.py) |
| `db_inspect.py` | **DELETE** | no consumer outside the excluded set (section 4) | struck: 4 docs give a run command (backend/README.md:304, backend/app/db/README.md:196, docs/BACKEND\_DOCUMENTATION.md:221, database/README.md:75); own rule keeps it |
| `der_metric.py` | move | move (same folder): imported by `benchmark_boundary.py`; `backend/tests/diarization_scoring.py` reads it | corrected: also imported as scripts.der\_metric by backend/tests/integration/test\_boundary\_regression.py:86 and backend/tests/unit/test\_diarization\_scoring.py:143; the move breaks them (P6) |
| `diagnose_boundaries.py` | **DELETE** | no consumer outside the excluded set (section 4) | confirmed (git grep -w: only backend/scripts/README.md, docstrings baseline) |
| `e2e_watch_sources.py` | keep | keep: runs inside the container for `scripts/test-watch-e2e.sh`; `docs-site/.../watch-sources.md` | confirmed (scripts/test-watch-e2e.sh, docs-site/docs/developer-guide/watch-sources.md, scripts/lib/test\_artifact\_sweep.py) |
| `fix_error_status.py` | keep | keep (weak): operator tool, `test_operator_scripts_exit_codes.py` is its only consumer; XL-3 or the owner may move it to `backend/app/scripts/` (`python -m`) | confirmed (sole consumer test\_operator\_scripts\_exit\_codes.py); note it is not in the prod image (backend/.dockerignore whitelists 3 files), so it runs only on the dev bind mount |
| `http_probe.py` | keep | keep: every healthcheck in `docker-compose.yml`, both Dockerfiles, `test_http_probe.py` | confirmed (compose healthchecks, Dockerfile.prod:317, Dockerfile.lite:243, test\_http\_probe.py) |
| `make_seam_labels.py` | move | move (same folder): `test_reference_converters.py`, `benchmark/diarization-boundary/README.md` | confirmed (test\_reference\_converters.py, benchmark/diarization-boundary/README.md) |
| `nlp_to_rttm.py` | move | move (same folder): `test_reference_converters.py`, the corpus README | confirmed (test\_reference\_converters.py, benchmark/diarization-boundary/README.md) |
| `oracle_to_rttm.py` | **DELETE** | no consumer outside the excluded set (section 4) | confirmed (git grep -w: only backend/scripts/README.md:75) |
| `query_tags.py` | **DELETE** | no consumer outside the excluded set (section 4) | corrected: backend/app/db/README.md:286 lists it (outside the excluded set), so it is not "no consumer"; the hit is a list line, not a run command, so DELETE holds only with that line edited |
| `retry_youtube_auth_errors_staggered.py` | keep | keep (weak): same as `fix_error_status.py` | confirmed (sole consumer test\_operator\_scripts\_exit\_codes.py; not in the prod image either) |
| `score_earnings21_cpwer.py` | move | move (same folder): `scripts/parity/_reuse.py` and `normalize.py`, `test_earnings21_cpwer.py` | confirmed (note scripts/parity/\_reuse.py:50 loads it by path join \_BACKEND / scripts / name, which a literal prefix rewrite misses) |
| `test_cloud_asr.py` | **DELETE** | no consumer outside the excluded set (section 4) | struck: benchmark/diarization-boundary/README.md:81 tells the reader to run python -m scripts.test\_cloud\_asr; tiers.toml:57 documents it (the test\_\* hit is another file) |

## 4. DELETE rows and their evidence

Search used: `git grep -lwF -- <file name>` and, for `.py`, `<module name>`, over all tracked files. "Excluded hits" are the files the rule does not count (plan, index, baselines, CHANGELOG, dated design plans, `.gitleaksignore`, test-duration data). Anything outside them would keep the file.

| Path | Counted hits | Excluded hits | Edits that go with the deletion | verified |
|---|---|---|---|---|
| `backend/scripts/benchmark_queries.py` | backend/scripts/README.md | 2: docs/design/multi-user-scale-test_plan.md, scripts/guards/baselines/docstrings.txt |  | confirmed (same hits re-found with git grep -lF/-lwF) |
| `backend/scripts/compare_benchmarks.py` | backend/scripts/README.md | 1: scripts/guards/baselines/docstrings.txt |  | confirmed (same hits re-found) |
| `backend/scripts/create_minio_bucket.py` | backend/scripts/README.md | 1: scripts/guards/baselines/docstrings.txt |  | confirmed (same hits re-found) |
| `backend/scripts/db_inspect.py` | backend/README.md, backend/app/db/README.md, backend/scripts/README.md, database/README.md | 1: scripts/guards/baselines/docstrings.txt | its line in `backend/README.md`, `backend/app/db/README.md`, `docs/BACKEND_DOCUMENTATION.md` (AUD-2, DOC-2) | struck: the counted hits are run instructions (backend/README.md:304, backend/app/db/README.md:196, database/README.md:75, also docs/BACKEND\_DOCUMENTATION.md:221,339); by the stated rule it is kept |
| `backend/scripts/diagnose_boundaries.py` | backend/scripts/README.md | 1: scripts/guards/baselines/docstrings.txt |  | confirmed (same hits re-found) |
| `backend/scripts/oracle_to_rttm.py` | backend/scripts/README.md | 0 |  | confirmed (only backend/scripts/README.md:75) |
| `backend/scripts/query_tags.py` | backend/app/db/README.md, backend/scripts/README.md | 2: scripts/guards/baselines/docstrings.txt, scripts/guards/baselines/ruff_families.txt | its line in `backend/app/db/README.md` | corrected: counted hit backend/app/db/README.md:286 is outside the excluded set; DELETE is an exception to the stated rule, acceptable only because it is a list line |
| `backend/scripts/test_cloud_asr.py` | backend/scripts/README.md, backend/tests/unit/test_diarization_provenance_not_fabricated.py, benchmark/diarization-boundary/README.md, scripts/guards/tiers.toml | 3: backend/.test_durations, scripts/guards/baselines/docstrings.txt, scripts/guards/baselines/layout_tests.txt | `scripts/guards/tiers.toml:57-59` comment and row, `backend/.test_durations` rows; the file is named like a test, so TST-7 parity ledger row | struck: benchmark/diarization-boundary/README.md:81 is a run instruction; the test\_diarization\_provenance hit imports tests.unit.test\_cloud\_asr, a different file |
| `scripts/benchmark_transcription.sh` | 0 | 5: .gitleaksignore, docs/design/v060_test_hygiene_audit.md, scripts/README.md | `.gitleaksignore:39` entry for this file goes (fingerprint of a false positive in the file) | confirmed (5 excluded: .gitleaksignore:39, v060 audit plan, scripts/README.md, layout\_scripts, shell\_dead\_code baselines; the shell\_dead\_code.txt:2 row also goes) |
| `scripts/benchmark_upload_matrix.py` | 0 | 6: docs/design/multi-user-scale-test_plan.md, scripts/README.md, scripts/guards/baselines/complexity.txt |  | confirmed (git grep -lF basename and stem re-run: only the listed index and baseline files) |
| `scripts/build-elitr-question-set.py` | 0 | 3: scripts/README.md, scripts/guards/baselines/docstrings.txt, scripts/guards/baselines/layout_scripts.txt |  | confirmed (git grep -lF basename and stem re-run: only the listed index and baseline files) |
| `scripts/comprehensive-database-review.sql` | 0 | 4: scripts/CLAUDE.md, scripts/README.md, scripts/guards/baselines/layout_scripts.txt |  | confirmed (git grep -lF basename and stem re-run: only the listed index and baseline files) |
| `scripts/diagnose-file-integrity.sh` | 0 | 2: scripts/README.md, scripts/guards/baselines/layout_scripts.txt |  | confirmed (git grep -lF basename and stem re-run: only the listed index and baseline files) |
| `scripts/fix-database-issues.sql` | 0 | 4: scripts/CLAUDE.md, scripts/README.md, scripts/guards/baselines/layout_scripts.txt |  | confirmed (git grep -lF basename and stem re-run: only the listed index and baseline files) |
| `scripts/fix-false-error-files.sql` | 0 | 4: scripts/CLAUDE.md, scripts/README.md, scripts/guards/baselines/layout_scripts.txt |  | confirmed (git grep -lF basename and stem re-run: only the listed index and baseline files) |
| `scripts/release-rehearse-safe.sh` | 0 | 2: scripts/README.md, scripts/guards/baselines/layout_scripts.txt |  | confirmed (only README index and baseline; no .claude/settings.json rule names it, so its no-prompt purpose is unused) |
| `scripts/reset-retries.sh` | 0 | 3: scripts/CLAUDE.md, scripts/README.md, scripts/guards/baselines/layout_scripts.txt |  | confirmed (git grep -lF basename and stem re-run: only the listed index and baseline files) |
| `scripts/test-download-recovery.sh` | 0 | 2: scripts/README.md, scripts/guards/baselines/layout_scripts.txt |  | confirmed (git grep -lF basename and stem re-run: only the listed index and baseline files) |
| `scripts/test-frontend-dev-nonroot.sh` | 0 | 1: scripts/guards/baselines/layout_scripts.txt | one-off proof of #1372; `backend/tests/unit/test_frontend_dev_dockerfile_non_root.py` is the standing test | confirmed (only layout\_scripts baseline; backend/tests/unit/test\_frontend\_dev\_dockerfile\_non\_root.py exists as the standing test) |
| `scripts/test-playlist-recovery-fix.sh` | 0 | 2: scripts/README.md, scripts/guards/baselines/layout_scripts.txt |  | confirmed (git grep -lF basename and stem re-run: only the listed index and baseline files) |
| `scripts/test-search-indexing-recovery.sh` | 0 | 2: scripts/README.md, scripts/guards/baselines/layout_scripts.txt |  | confirmed (git grep -lF basename and stem re-run: only the listed index and baseline files) |

The 13 loose-file deletions and the 8 `backend/scripts` deletions are the ones with no consumer. The root deletions are in section 5.


### Kept on weak evidence (not DELETE; for XL-3 or the owner)

Only tests or `docs/` engineering notes mention these. The tool or its record stays reproducible, so they move; if the owner wants them gone the test (parity-ledger row, TST-7) goes with them.

- `scripts/benchmark_concurrency_sweep.sh`: weak: backend/tests/unit/test_benchmark_concurrency_sweep_fresh_only.py
- `scripts/benchmark_projection.py`: weak: docs/BENCHMARK_GUIDE.md
- `scripts/benchmark_router.py`: weak: docs/rag-results/rag-evaluation-record.md
- `scripts/compare_probe_arms.py`: weak: backend/tests/eval/baselines/README.md, backend/tests/eval/test_eval_arm_compare.py
- `scripts/engine-asr-runs.py`: weak: backend/tests/unit/test_engine_asr_runs.py
- `scripts/judge_chat_answers.py`: weak: backend/tests/eval/test_acceptance_query_shapes.py
- `scripts/models-backup.py`: weak: backend/tests/unit/test_models_backup.py
- `scripts/overview_content_oracle.py`: weak: backend/tests/eval/test_overview_content_oracle.py, backend/tests/eval/baselines/README.md
- `scripts/rag_corpus_agreement.py`: weak: backend/tests/eval/test_corpus_agreement.py, docs/rag-results/rag-evaluation-record.md
- `scripts/run_report.py`: weak: backend/tests/unit/test_run_report.py, docs/whitepaper/RUNBOOK.md
- `scripts/smoke-container-free.sh`: weak: backend/tests/unit/test_smoke_container_free_script.py
- `scripts/soak_seed_audio.py`: weak: backend/tests/unit/test_scripts_outage_visibility.py
- `scripts/update-a11y-baseline.py`: weak: backend/tests/unit/test_a11y_allowlist_format.py, backend/tests/e2e/test_a11y.py, backend/tests/e2e/a11y-allowlist.txt

## 5. Root entries (82), compose files (37) and Dockerfiles

### Root entries outside the D1 allowlist

| Entry | Rows | Verdict | Consumers and notes | verified |
|---|---|---|---|---|
| `.claude/v0.5.0-release-plan.md` | 1 | DELETE | no file references it (searched by name) | confirmed (only scripts/guards/baselines/markdown\_lint.txt names it) |
| `.env.test.example` | 1 | move to `backend/tests/.env.test.example` | one reference: `.env.example:15` (a comment naming the path); ENV-2 owns `.env.example`, so ROOT-3 hands that line over | confirmed (.env.example:15 plus the layout\_root baseline) |
| `.zap/` | 1 | move to `security/zap/rules.tsv` | `scripts/zap-baseline.sh:77` (`$SCRIPT_DIR/../.zap/rules.tsv`, a self-path line), `scripts/lib/target_guard.py` | corrected: also backend/tests/unit/test\_target\_guard.py:223 reads ROOT / ".zap" / "rules.tsv", a path join a prefix rewrite misses |
| `README-OFFLINE.md` | 1 | DELETE (AUD-2, phase 5) | `docs-site/docs/installation/offline-installation.md:26`, `README.md:133`, `backend/tests/unit/test_no_stale_gated_model_docs.py:69` (reads it), `scripts/build-offline-package.sh` renders its copy; the `layout_root.txt` entry outlasts ROOT-3 | corrected: the builder copies the tracked file (build-offline-package.sh:384 cp), it does not render it; install-offline-package.sh:699 and docs/BUILD\_PIPELINE.md:403 also name it |
| `TELEMETRY.md` | 1 | DELETE (AUD-2) | `backend/tests/unit/test_telemetry_deployment_modes.py:156` reads it, `docs-site/docs/operations/telemetry.md:150` links it, `backend/app/legal/documents/data-flows-annex.md:57` names it; the test must be re-pointed first | confirmed (test\_telemetry\_deployment\_modes.py:156, telemetry.md:150, data-flows-annex.md:57) |
| `assets/` | 1 | move `logo-banner.png` to `.github/assets/` | 22 tracked files embed it by RELATIVE path (`README.md` and 21 nested READMEs, e.g. `../../assets/logo-banner.png`): a prefix rewrite does not reach them (section 7) | corrected: 14 markdown files embed it, not 22; the other 8 hits are Svelte imports of frontend/src/assets/logo-banner.png. docs/BACKEND\_DOCUMENTATION.md:2 is already broken |
| `benchmark/` | 6 | move to `backend/tests/eval/diarization_boundary_corpus/` (D1) | Consumers of the 6 tracked files: `backend/tests/fixtures/boundary/README.md`, `docs/benchmark-corpus/model_parity_sets.json` (6 path strings), `docs/diarization-openblas-der/README.md`, `backend/scripts/make_seam_labels.py` and `nlp_to_rttm.py` (docstrings). See problem P5: `benchmark/` is also the git-IGNORED data root of the main checkout (`.gitignore:8`), used by 40+ tests, compose bench and scripts; only the six force-added files move | corrected: 7 scripts also read data beside the tracked files: model\_parity/build\_sets.py:60, wn\_oracle run-baseline3\*.sh, run-pipeline-leg.sh:123, speaker\_bank/run-bank.sh:133 +2 |
| `database/` | 1 | DELETE (AUD-2) | `database/README.md`: no file references it (searched); the three `db_inspect`/`query_tags` mentions are in other files | confirmed (no tracked file names database/README.md; package builders mkdir an empty database/ dir, unrelated) |
| `demo/` | 2 | move to `deploy/demo/` | `scripts/demo/generate_demo_conversations.py:152` (default `Path("demo/conversation-prompts.json")`, a repo-root-relative string), `docs-site/docs/operations/public-demo.md:277,301,333`, `backend/app/scripts/demo_seed/bundle.py:54` (comment) | corrected: also backend/tests/unit/test\_demo\_generate\_conversations.py:92 and test\_demo\_seed\_bundle.py:24 build REPO\_ROOT / "demo" / ..., path joins a prefix rewrite misses |
| `docker/` | 1 | move `keycloak/Dockerfile` to `deploy/compose/dev/keycloak/Dockerfile` | `docker-compose.keycloak.yml:25` (`context: ./docker/keycloak`), `.hadolint.yaml:17`, `.github/dependabot.yml:453`, `backend/tests/unit/test_keycloak_image_tag_tracks_dockerfile.py` | confirmed (docker-compose.keycloak.yml:25, .hadolint.yaml:17, dependabot.yml:453, test) |
| `docker-compose.*.yml` | 36 | see the compose table | base `docker-compose.yml` stays (C4) | confirmed (36 overlays + base = 37) |
| `monitoring/` | 10 | move to `deploy/monitoring/` | `docker-compose.monitoring.yml` bind paths, `scripts/check-prometheus-rules.sh`, tests; bind paths move in the same commit | confirmed (10 files; tests test\_grafana\_dashboards.py:10 and test\_monitoring\_alerting\_wiring.py:18,91 use path joins) |
| `package.json`, `package-lock.json` | 2 | DELETE | section 5, "Root package.json" | corrected: also scripts/dependency-audit.py:56 NPM\_DIRS has "."; test\_dependency\_audit.py:153-155 and test\_dependency\_diff.py:652 assert the root lockfile; they go red unless edited |
| `security-reports/` | 56 | move to `security/reports/` | `.gitignore:345,412-414`, `.gitleaksignore:6,9-10`, `.pre-commit-config.yaml` excludes (lines 27, 29, 33, 41, 296), `scripts/push-security-reports.sh`, `.claude/settings.json:78`, `.claude/skills/release/SKILL.md:135` | corrected: also path joins to security-reports in scripts/check-licenses.py:52, generate-sbom-report.py:28 and 4 tests (test\_license\_policy.py:12, test\_license\_report\_covers\_pins.py:22, +2) |
| `tools/` | 179 (one row) | keep, held | `tools/engine-spikes`: RS-2 deletes it after the paper benchmark; one entry of the root baseline with that reason; `.pre-commit-config.yaml` has 11 hooks on it, `.github/dependabot.yml:403,419` | confirmed (git ls-files tools = 179; dependabot.yml:403,419) |
| `windows-installer/` | 10 | move to `deploy/windows-installer/` | names stay (C16); callers below | confirmed (10 files; test\_windows\_installer\_license.py:41,43 use path joins) |

### Compose files (ledger rows; ROOT-2 applies)

| File | New path | Contracts | Notes | verified |
|---|---|---|---|---|
| `docker-compose.authentik.yml` | `deploy/compose/dev/docker-compose.authentik.yml` | C7 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.backup.yml` | `deploy/compose/docker-compose.backup.yml` | C5,C6 | shipped;  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.bench-gpu.yml` | `deploy/compose/dev/docker-compose.bench-gpu.yml` | C7 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.bench.yml` | `deploy/compose/dev/docker-compose.bench.yml` | C7 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.db-roles.yml` | `deploy/compose/docker-compose.db-roles.yml` | C5,C6 | shipped;  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.demo-cloudflare.yml` | `deploy/compose/docker-compose.demo-cloudflare.yml` | C5,C6 | shipped;  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.demo.yml` | `deploy/compose/docker-compose.demo.yml` | C5,C6 | shipped;  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.embeddings-gpu-a.yml` | `deploy/compose/services/docker-compose.embeddings-gpu.yml` | - | becomes `docker-compose.embeddings-gpu.yml` with three profiled services; see D2 item 7 below | corrected: scripts/lib/embeddings-overlay.sh:34-36,178 (builds the per-slot file name) and test\_compose\_gpu\_reservations.py also name the slot files; the merge must change that logic |
| `docker-compose.embeddings-gpu-b.yml` | DELETE | - | DELETE: merged into the one GPU embeddings file (row for `-a`) | corrected (diff ok): scripts/lib/embeddings-overlay.sh:34-36,178 (builds the per-slot file name) and test\_compose\_gpu\_reservations.py also name the slot files; the merge must change that logic |
| `docker-compose.embeddings-gpu-c.yml` | DELETE | - | DELETE: merged (the three files differ only in slot letter, checked with `diff`) | corrected: scripts/lib/embeddings-overlay.sh:34-36,178 (builds the per-slot file name) and test\_compose\_gpu\_reservations.py also name the slot files; the merge must change that logic |
| `docker-compose.embeddings.yml` | `deploy/compose/services/docker-compose.embeddings.yml` | C6 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.engine-fast-diarization.yml` | DELETE | C7 | DELETE: merged into `docker-compose.engine-operator.yml` (row for `engine-sweep`) | confirmed (diff: only header, command file name and one volume line); scripts/notes/model-ladder.md:46 also names it, not in the D2 item 7 list |
| `docker-compose.engine-gpu.yml` | `deploy/compose/docker-compose.engine-gpu.yml` | C5,C6 | shipped;  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.engine-scale.yml` | `deploy/compose/docker-compose.engine-scale.yml` | - |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.engine-sweep.yml` | `deploy/compose/dev/docker-compose.engine-operator.yml` | C7 | becomes the single operator-file overlay; see D2 item 7 below | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.gpu-scale.yml` | `deploy/compose/docker-compose.gpu-scale.yml` | C5,C6 | shipped;  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.gpu.yml` | `deploy/compose/docker-compose.gpu.yml` | C5,C6 | shipped;  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.keycloak.yml` | `deploy/compose/dev/docker-compose.keycloak.yml` | C7 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.ldap-test-trust.yml` | `deploy/compose/dev/docker-compose.ldap-test-trust.yml` | C7 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.ldap-test.yml` | `deploy/compose/dev/docker-compose.ldap-test.yml` | C7 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.lite.yml` | `deploy/compose/docker-compose.lite.yml` | C5,C6 | shipped;  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.llm-test.yml` | `deploy/compose/dev/docker-compose.llm-test.yml` | C6,C7 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.local.yml` | `deploy/compose/docker-compose.local.yml` | C6 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.mock-asr.yml` | `deploy/compose/dev/docker-compose.mock-asr.yml` | C7 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.mock-llm.yml` | `deploy/compose/dev/docker-compose.mock-llm.yml` | C7 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.monitoring.yml` | `deploy/compose/services/docker-compose.monitoring.yml` | C6 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.nas.yml` | `deploy/compose/docker-compose.nas.yml` | C6 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.nginx.yml` | `deploy/compose/docker-compose.nginx.yml` | C5,C6 | shipped;  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.offline.yml` | `deploy/compose/docker-compose.offline.yml` | C5,C6 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.override.yml` | `deploy/compose/dev/docker-compose.dev.yml` | C6,C7 | D2 item 6: becomes the dev file, passed by `opentr.sh` | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.pki-dev.yml` | `deploy/compose/dev/docker-compose.pki-dev.yml` | C6,C7 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.pki.yml` | `deploy/compose/docker-compose.pki.yml` | C6 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.prod.yml` | `deploy/compose/docker-compose.prod.yml` | C5,C6 | shipped;  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.scratch-tmpfs.yml` | `deploy/compose/docker-compose.scratch-tmpfs.yml` | C5 | shipped;  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.smb-test.yml` | `deploy/compose/dev/docker-compose.smb-test.yml` | C7 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.watch.yml` | `deploy/compose/docker-compose.watch.yml` | C6 |  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |
| `docker-compose.yml` | keep | C4 | shipped;  | confirmed (new path equals ledger; contract and shipped flag match release-manifest.txt) |

**D2 item 7 confirmed, with one correction.** `docker-compose.engine-sweep.yml` and `docker-compose.engine-fast-diarization.yml` differ in nothing but the operator file name (`command: ["serve","--operator-file",...]` and one read-only volume line). One overlay with `OT_ENGINE_OPERATOR_FILE`-style variable replaces both; `opentr.sh` already refuses the pair, which the variable makes impossible by construction. Consumers to update: `opentr.sh:1860,1992,1995`, `scripts/lib/engine-overlay.sh`, `scripts/lib/dev-test-overlays.sh:184`, `engine/config/operator.*.toml` header comments, `docs-site/docs/operations/engine-preview.md:171`, `test_opentr_engine_overlay.py`, `test_opentr_engine_fast_diarization.py`, `test_engine_in_every_default_chain.py`. The three `embeddings-gpu-{a,b,c}.yml` files are byte-identical but for the slot letter (`diff` shows 2 lines), BUT they must not be merged into `docker-compose.embeddings.yml` itself: their header (issue #660) says a GPU device reservation in the CPU file would be demanded of CPU-only hosts. The ledger therefore merges them into one `services/docker-compose.embeddings-gpu.yml` holding three profiled services. Stale name found: `docker-compose.embeddings.yml:24` and `test_embeddings_overlay.py:3` already call it `docker-compose.embeddings-gpu.yml`.

### Dockerfile outliers (D8)

| Today | Target | Consumers to re-point | verified |
|---|---|---|---|
| `engine/docker/Dockerfile` + `.dockerignore` | `engine/Dockerfile.prod` + `Dockerfile.prod.dockerignore` | 35 files name `engine/docker`: `docker-compose.yml` build, `.github/dependabot.yml:437`, `release` scripts, `scripts/engine-image-build.sh`, `backend/Dockerfile.prod:4`, `backend/docker/ffmpeg.sh:3`, `test_image_security_patching.py:53`, `test_engine_image_target_cache.py` | confirmed (35 files name engine/docker incl. the 2 files inside it; backend/Dockerfile.prod:4, ffmpeg.sh:3, test\_image\_security\_patching.py:53) |
| `engine/docker/Dockerfile.kernel-builder` + `.dockerignore` | `engine/Dockerfile.kernel-builder` + `.dockerignore` | `scripts/kernel-builder.sh`, `cargo xtask`, kernel docs | confirmed (engine/xtask/src/kernels/projects.rs:7, scripts/kernel-builder.sh) |
| `docs-site/Dockerfile` | `docs-site/Dockerfile.prod` | 20 files: `test_image_security_patching.py:57`, `test_node_version_consistency.py`, `test_first_party_license_declarations.py`, `.github/dependabot.yml:254`, release build script `dockerfile:` lines | confirmed (git grep -lF docs-site/Dockerfile = 20; test\_image\_security\_patching.py:57) |
| `docker/keycloak/Dockerfile` | `deploy/compose/dev/keycloak/Dockerfile` | `docker-compose.keycloak.yml:25`, `.hadolint.yaml:17`, `.github/dependabot.yml:453`, `test_keycloak_image_tag_tracks_dockerfile.py` | confirmed |

Stay: `backend/Dockerfile.{prod,lite,test}`, `frontend/Dockerfile.{dev,prod}`, `frontend/ffmpeg-wasm-build/Dockerfile` (D8). Keep rows are in the ledger.

### Root `package.json`: no consumer

`package.json` holds one dependency, `imohash`, and `package-lock.json` its tree. Searched: no `.js/.mjs/.cjs/.ts` file outside `frontend/`, `docs-site/` and `engine/` is tracked, so nothing can `require` it; `frontend/package.json` does not list `imohash` (the browser fingerprint is hand-written in `frontend/src/lib/services/fileFingerprint.ts`); `scripts/release/20-bump.sh` and `check-version-consistency.py` bump and check `frontend/package.json` only. Remaining mentions are bookkeeping: `.github/dependabot.yml:302-304` ("the one runtime dependency of the release tooling", untrue), `scripts/check-licenses.py:55`, `check_layout.py:156-157`, `.claude/skills/release/SKILL.md:22`. Verdict: DELETE both, and edit those four (ROOT-3 owns the first three).

### Every `.sql` file and every Windows script: caller or evidence

- `scripts/comprehensive-database-review.sql`, `fix-database-issues.sql`, `fix-false-error-files.sql`: no caller (no hit for the name anywhere counted). The second says it is kept for emergency use "when recovery is not running"; `backend/app/tasks/recovery.py` is the maintained path. **DELETE.**
- `scripts/perf/query-review/queries/*.sql` (20 files incl. `setup/`): loaded by glob `"${SCRIPT_DIR}"/queries/*.sql` in `explain.sh:35,43,50` and by `drive.py`. Keep, move with `perf/`.
- Windows: `check-prerequisites.ps1` (`installer.iss`, `build-windows-installer.sh`, `build-offline-package.sh`), `generate-secrets.ps1` (`installer.iss`, `run_opentranscribe.bat`, `test_opentr_minio_kms_first_run.py`), `installer.iss` (`build-windows-installer.sh`, `test_windows_installer_license.py`), `run_opentranscribe.bat` and `uninstall_opentranscribe.bat` (`installer.iss`, `build-windows-installer.sh`, `test_launchers_engine_secret_and_no_sidecar.py`). Every one has a caller; all move with the directory, names unchanged (C16).

## 6. References a prefix rewrite cannot match (step 4)

The tool rewrites literal old paths. These need a hand edit or a rule of their own. Line numbers are at 317e394d8.

### Windows installer: backslash compose paths (ROOT-2 owns the compose names, ROOT-3 the directory)

`windows-installer/run_opentranscribe.bat` lines 175, 186, 203-205, 232-233, 278, 281, 284, 287 and `uninstall_opentranscribe.bat` lines 98, 111-112, 142, 149 name `config\docker-compose.yml`, `config\docker-compose.offline.yml` and `config\docker-compose.engine-gpu.yml` with backslashes, relative to the offline package layout (`config\`), not the repo. The package layout is set by `scripts/build-windows-installer.sh` and `scripts/build-offline-package.sh`; ROOT-2 decides the overlay folder inside the package and rewrites these 17 lines to match.

### The installer's overlay list (9 references) and the manager's name list

`setup-opentranscribe.sh` lines 723 (`docker-compose.backup.yml`), 1166, 1167, 1182, 2200, 2218, 2263, 2268 (`docker-compose.prod.yml`), 2633 (`docker-compose.lite.yml`). `opentranscribe.sh` lines 558-562 hold the fixed list UPG-2 uses to archive old overlays: it names `blackwell`, `diar-native`, `diar-native-gpu` and `gpu-split`, none of which exists in the tree (the four removed ones); the list must stay literal, so the rewrite must skip it. `opentranscribe.sh` 684-862 build chains from literal names (`get_compose_files`).

### `.pre-commit-config.yaml`: patterns that name moved paths in regex form

Hit only when the escapes are removed, or inside an alternation. Lines: 341 (`generate-engine-model-catalog`), 498 (`check-licenses`, `licenses-allowlist` in `scripts/(...)`), 566 (`scripts/(guards|lib|audit_tests|model_download|cleanup_test_data)/`), 723, 729 (`audit-tests`, `audit_tests`), 749, 755 (`audit-session-lifetime`, `session_lifetime_audit`, `session-lifetime-allowlist`), 770, 776 (`audit-error-disclosure`), 788, 794 (`check-architecture-diagram-drift`, `generate-architecture-diagrams`), 832, 841 (`engine-spikes-gate`), 857 (`gen-engine-proto`), 899 (`buf-breaking`), 922 (a nine-path `exclude:` list with `\-` escapes: `docker-build-push`, `run-integration-tests`, `run-mutation-tests`, `fetch-rag-eval-data`, `e2e/update-visual-baselines`, `perf/load/run`, and others), 970 and 990 (alternations of `docker-build-push`, `security-scan`, `engine-image-build`). Also line 436: `docker-compose[^/]*\.yml$` in one `files:` pattern (ROOT-2), and lines 69-71 (`^(backend|scripts|\.claude/skills|tools/engine-spikes)/`, still true after the move).

### Other tool configuration

- `.github/dependabot.yml`: `directory:` at 403 and 419 (`/tools/engine-spikes`, held), 437 (`/engine/docker` becomes `/engine`, now that the Dockerfiles sit at the top), 453 (`/docker/keycloak` becomes `/deploy/compose/dev/keycloak`), 487 (`/scripts/live_goldens`), 503 (`/scripts/model_parity`), 519 (`/scripts/perf/load`): the last three gain `/bench/`. 303-304 root `npm` entry goes with `package.json`. 209 (`docker-compose`, directory `/`) gains the four `deploy/compose` folders (ROOT-2).
- `scripts/guards/check_scripts_mypy.py:31`: `PACKAGES = (guards, lib, audit_tests, model_download, cleanup_test_data)`, and `_mypy_env` (line 44) builds `MYPYPATH` from `scripts`, `scripts/guards`, `scripts/lib`: after the move the roots must also include `scripts/guards` (for `audit_tests`), `scripts/ops` (`model_download`) and `scripts/dev` (`cleanup_test_data`), and `PACKAGES` becomes `guards/audit_tests`, `ops/model_download`, `dev/cleanup_test_data`.
- `.github/workflows/release-validate.yml:45` path filter `scripts/common.sh`, `:258`, `.github/workflows/security-scan.yml:36` (`scripts/tests/`), and the other workflow `paths:` lists: literal, so the tool reaches them, but ROOT-3 must read each as a trigger list.
- `.claude/settings.json`: allow and ask rules such as `Bash(./scripts/push-security-reports.sh:*)` (line 78) and the `release.sh` rules carry a leading `./` and a `:*` suffix; the rewrite must handle `./scripts/...` and the `Bash(...)` wrapper. `.claude/skills/*/SKILL.md` and `.claude/commands/*.md` name scripts in prose (plain rewrite).
- `.gitignore`: 8 (`benchmark/`), 345, 368 (`scripts/testrun-registry.sh` comment), 399, 412-414 (`security-reports/*-trivy.json` and two more: patterns, rewrite to `security/reports/`), 421. `.gitleaksignore:6,9,10,39`. `.hadolint.yaml:17`. `.dockleignore`: check for `engine/docker`.
- `assets/logo-banner.png`: 22 tracked README files embed it by relative path (`../../assets/logo-banner.png`, `../../../assets/...`). AUD-2 shortens or rewrites those READMEs; whichever lane moves the picture owns the 22 `<img src>` lines.
- `scripts/zap-baseline.sh:77`, `scripts/perf/**`, `scripts/demo/generate_demo_conversations.py:152`: strings relative to the repo root or to the script; covered by the `self-paths` column and section 7.
- `docs/benchmark-corpus/model_parity_sets.json` (six `benchmark/diarization-boundary/...` strings, JSON data read by `scripts/model_parity`): JSON path strings; the tool must rewrite `.json` too.

## 7. Relative sibling references that cross folders (fix in the move commit)

A script that names another loose script by a path relative to itself breaks when the two end in different folders. Found by scanning every moved `.sh`/`.py` for a loose base name next to a `SCRIPT_DIR`, `dirname`, `__file__` or `./` form (heuristic: it misses nothing the `self-paths` flag already marks, but it names the target). 18 pairs:

```text
scripts/build-offline-package.sh:15	offline-common.sh	scripts/build -> scripts/lib
scripts/build-offline-package.sh:371	opentr-offline.sh	scripts/build -> scripts/ops
scripts/build-windows-installer.sh:17	offline-common.sh	scripts/build -> scripts/lib
scripts/check-image-hygiene.sh:61	security-scan.sh	scripts/guards -> scripts/security
scripts/docker-build-push.sh:1149	push-security-reports.sh	scripts/build -> scripts/security
scripts/download-models.sh:98	common.sh	scripts/ops -> scripts/lib
scripts/download-password-blocklist.sh:24	common.sh	scripts/ops -> scripts/lib
scripts/fix-model-permissions.sh:54	common.sh	scripts/ops -> scripts/lib
scripts/lib/gate-tail-phases.sh:13	audit-session-lifetime.py	scripts/lib -> scripts/guards
scripts/lib/gate-tail-phases.sh:48	run-mutation-tests.sh	scripts/lib -> scripts/test
scripts/lib/scan-reuse.sh:16	security-scan.sh	scripts/lib -> scripts/security
scripts/lib/test-data-sweep.sh:31	testrun-registry.sh	scripts/lib -> scripts/test
scripts/release-tests/lib/model-cache.sh:220	release.sh	scripts/release-tests/lib -> scripts/release
scripts/run-integration-tests.sh:228	engine-test-ffmpeg.sh	scripts/test -> scripts/engine
scripts/security-scan.sh:74	docker-build-push.sh	scripts/security -> scripts/build
scripts/session_lifetime_audit/allowlist.py:9	session-lifetime-allowlist.txt	scripts/guards/session_lifetime_audit -> scripts/guards/allowlists
scripts/stack_app/t15.py:62	score_live_latency.py	scripts/bench/stack_app -> scripts/bench
scripts/wn_oracle/baseline3.py:15	score_asr_parity.py	scripts/bench/wn_oracle -> scripts/bench
18
```

The 345 `self-paths = y` rows are the full list of files whose own location matters; `apply-move-map.py --self-paths` lists the lines.

## 8. C6 and C19

### C6: docs pages that name or pass a compose file

Every docs page and README that names a compose overlay (`git grep` for `docker-compose[.name].yml`, and `-f` forms). `-f` marks pages that tell the reader to pass a file. After ROOT-2 rewrites the prefix, read each page: the sentence "run with `-f docker-compose.X.yml`" becomes `-f deploy/compose/docker-compose.X.yml` and the chain printed by `./opentranscribe.sh compose-files` is the supported way (C6).

| Page | Files named | `-f` lines | verified |
|---|---|---|---|
| `README-OFFLINE.md` | ['offline', 'yml'] | 2 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/blog/2025-12-15-v0.3.0-release.md` (history, leave) | ['gpu', 'nginx'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/authentication/overview.md` | ['override'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/configuration/environment-variables.md` | ['embeddings', 'lite', 'llm-test'] | 0 | confirmed (overlay names match; the page also names the base docker-compose.yml, which stays at the root) |
| `docs-site/docs/configuration/nginx-setup.md` | ['nginx', 'pki'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/configuration/password-policy.md` | ['override'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/developer-guide/architecture.md` | ['engine-gpu', 'lite', 'yml'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/developer-guide/full-test-matrix.md` | ['demo', 'engine-gpu', 'gpu-scale', 'lite', 'llm-test'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/developer-guide/pki-testing.md` | ['pki-dev', 'pki'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/developer-guide/releasing.md` | ['demo'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/developer-guide/watch-sources.md` | ['smb-test', 'watch'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/faq.md` | ['embeddings', 'llm-test'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/features/speaker-diarization.md` | ['engine-gpu'] | 0 | confirmed (overlay names match; the page also names the base docker-compose.yml, which stays at the root) |
| `docs-site/docs/installation/deployment-variants.md` | ['lite'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/installation/docker-compose.md` | ['backup', 'engine-gpu', 'gpu-scale', 'gpu', 'lite', 'monitoring', 'nginx', 'offline', 'override', 'prod', 'watch', 'yml'] | 1 | corrected: its one "-f" line (253) is generic advice "docker compose -f ...", no compose file passed; 0 -f file lines |
| `docs-site/docs/installation/gpu-setup.md` | ['gpu'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/installation/hardware-requirements.md` | ['nas'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/installation/offline-installation.md` | ['offline', 'yml'] | 1 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/installation/troubleshooting.md` | ['gpu'] | 0 | confirmed (overlay names match; the page also names the base docker-compose.yml, which stays at the root) |
| `docs-site/docs/legal/third-party-licenses.md` | ['monitoring'] | 0 | confirmed (overlay names match; the page also names the base docker-compose.yml, which stays at the root) |
| `docs-site/docs/operations/audit-integrity.md` | ['db-roles'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/operations/backup-restore.md` | ['backup', 'gpu-scale', 'local'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/operations/deployment-configuration.md` | ['nas', 'override', 'pki-dev'] | 0 | confirmed (overlay names match; the page also names the base docker-compose.yml, which stays at the root) |
| `docs-site/docs/operations/embeddings-server.md` | ['embeddings'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/operations/engine-preview.md` | ['engine-gpu'] | 0 | confirmed (overlay names match; the page also names the base docker-compose.yml, which stays at the root) |
| `docs-site/docs/operations/fresh-deployments.md` | ['prod'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/operations/monitoring.md` | ['monitoring'] | 1 | corrected: the only "-f" line (520) is "docker compose logs -f" (follow); 0 -f file lines; the page also names base docker-compose.yml |
| `docs-site/docs/operations/performance-tuning.md` | ['llm-test'] | 0 | confirmed (overlay names match; the page also names the base docker-compose.yml, which stays at the root) |
| `docs-site/docs/operations/production-deployment.md` | ['limits', 'nginx', 'prod', 'yml'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/operations/public-demo.md` | ['demo-cloudflare', 'demo'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/docs/operations/upgrading-to-0-7-0.md` | ['demo-cloudflare', 'gpu-split', 'offline'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `docs-site/src/data/roadmap.json` (history, leave) | ['backup', 'blackwell', 'lite', 'llm-test', 'nginx'] | 0 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `windows-installer/INSTALL-WINDOWS.md` | ['engine-gpu', 'offline', 'yml'] | 9 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |
| `windows-installer/README-WINDOWS.md` | ['offline', 'yml'] | 1 | confirmed (compose names and -f line count re-extracted; scripts/c6.py) |

Stale names found while listing: `docs-site/docs/operations/production-deployment.md:780` shows `# docker-compose.limits.yml`, a file that does not exist; `upgrading-to-0-7-0.md` names `gpu-split` on purpose (the removed overlays).

### C19: shipped scripts a user is told to run by path

From user pages (`docs-site/docs/**` outside the developer guide, READMEs, `windows-installer`) and from messages printed or written by shipped code (`opentranscribe.sh`, `setup-opentranscribe.sh`, `scripts/common.sh`, the shipped `scripts/lib/*`, `scripts/model_download`, `scripts/demo`, `backend/app`, `frontend/src`, `.env.example`). Only scripts that move are listed. "Shipped" = a row of `release-manifest.txt`. Handling per C19: where the manager has a subcommand (`download-models`), docs name the subcommand; otherwise the file moves and the release notes list the new path; the 0.7.0 manager archives the old copy.

| Old path | New path | Shipped | User-page refs | Printed/shipped-code refs | First refs | verified |
|---|---|---|---|---|---|---|
| `scripts/benchmark_rag.py` | `scripts/bench/benchmark_rag.py` | no | 2 | 2 | docs-site/docs/configuration/environment-variables.md:988, docs-site/docs/configuration/environment-variables.md:1011 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/build-offline-package.sh` | `scripts/build/build-offline-package.sh` | no | 4 | 1 | README-OFFLINE.md:76, docs-site/docs/configuration/neural-search-setup.md:377 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/build-windows-installer.sh` | `scripts/build/build-windows-installer.sh` | no | 7 | 0 | windows-installer/INSTALL-WINDOWS.md:72, windows-installer/INSTALL-WINDOWS.md:113 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/check-licenses.py` | `scripts/security/check-licenses.py` | no | 1 | 0 | docs-site/docs/legal/third-party-licenses.md:16 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/check-prometheus-rules.sh` | `scripts/guards/check-prometheus-rules.sh` | no | 1 | 0 | docs-site/docs/operations/monitoring.md:659 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/common.sh` | `scripts/lib/common.sh` | yes | 0 | 24 | opentranscribe.sh:14, opentranscribe.sh:17 | confirmed (0 user-page refs; shipped per release-manifest.txt; printed refs exist in shipped code) |
| `scripts/demo/demo-reset.sh` | `scripts/ops/demo/demo-reset.sh` | yes | 4 | 2 | docs-site/docs/operations/public-demo.md:139, docs-site/docs/operations/public-demo.md:227 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/demo/demo-target.sh` | `scripts/ops/demo/demo-target.sh` | yes | 0 | 3 | opentranscribe.sh:877, scripts/demo/demo-reset.sh:73 | confirmed (0 user-page refs; shipped per release-manifest.txt; printed refs exist in shipped code) |
| `scripts/demo/demo-upgrade.sh` | `scripts/ops/demo/demo-upgrade.sh` | yes | 2 | 1 | docs-site/docs/operations/public-demo.md:243, docs-site/docs/operations/public-demo.md:415 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/demo/generate_demo_conversations.py` | `scripts/ops/demo/generate_demo_conversations.py` | no | 1 | 1 | docs-site/docs/operations/public-demo.md:339, backend/app/scripts/demo_seed/conversations.py:5 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/demo/refresh-cloudflare-ips.sh` | `scripts/ops/demo/refresh-cloudflare-ips.sh` | yes | 3 | 0 | docs-site/docs/operations/public-demo.md:194, docs-site/docs/operations/public-demo.md:195 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/demo/systemd/opentranscribe-demo-reset.timer` | `scripts/ops/demo/systemd/opentranscribe-demo-reset.timer` | yes | 0 | 2 | backend/app/core/demo_info.py:4, scripts/demo/demo-reset.sh:4 | confirmed (0 user-page refs; shipped per release-manifest.txt; printed refs exist in shipped code) |
| `scripts/demo/systemd/opentranscribe-demo-upgrade.timer` | `scripts/ops/demo/systemd/opentranscribe-demo-upgrade.timer` | yes | 0 | 1 | scripts/demo/demo-upgrade.sh:5 | confirmed (0 user-page refs; shipped per release-manifest.txt; printed refs exist in shipped code) |
| `scripts/docker-build-push.sh` | `scripts/build/docker-build-push.sh` | no | 2 | 1 | docs-site/docs/installation/deployment-variants.md:105, docs-site/docs/operations/public-demo.md:85 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/download-models.py` | `scripts/ops/download-models.py` | yes | 0 | 1 | scripts/model_download/__init__.py:1 | confirmed (0 user-page refs; shipped per release-manifest.txt; printed refs exist in shipped code) |
| `scripts/download-models.sh` | `scripts/ops/download-models.sh` | yes | 48 | 17 | README-OFFLINE.md:82, README.md:40 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/download-password-blocklist.sh` | `scripts/ops/download-password-blocklist.sh` | yes | 0 | 3 | opentranscribe.sh:1548, opentranscribe.sh:1549 | confirmed (0 user-page refs; shipped per release-manifest.txt; printed refs exist in shipped code) |
| `scripts/e2e/run-e2e.sh` | `scripts/test/e2e/run-e2e.sh` | no | 1 | 0 | README.md:208 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/fix-model-permissions.sh` | `scripts/ops/fix-model-permissions.sh` | yes | 9 | 4 | README.md:217, docs-site/docs/faq.md:317 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/generate-pipeline-docs.py` | `scripts/build/generate-pipeline-docs.py` | no | 8 | 2 | docs-site/docs/installation/_generated/images.md:1, docs-site/docs/installation/_generated/images.md:2 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/generate-ssl-cert.sh` | `scripts/ops/generate-ssl-cert.sh` | yes | 3 | 11 | docs-site/docs/configuration/nginx-setup.md:119, docs-site/docs/installation/small-business-lan.md:58 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/install-cosign.sh` | `scripts/ops/install-cosign.sh` | no | 1 | 0 | docs-site/docs/operations/verify-images.md:36 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/install-offline-package.sh` | `scripts/ops/install-offline-package.sh` | no | 1 | 0 | docs-site/docs/operations/deployment-configuration.md:47 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/licenses-allowlist.txt` | `scripts/security/licenses-allowlist.txt` | no | 1 | 0 | docs-site/docs/legal/third-party-licenses.md:40 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/opentr-offline.sh` | `scripts/ops/opentr-offline.sh` | no | 1 | 0 | docs-site/docs/installation/offline-installation.md:26 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/pki/generate-test-env.sh` | `scripts/ops/pki/generate-test-env.sh` | no | 1 | 0 | docs-site/docs/authentication/pki.md:55 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/release.sh` | `scripts/release/release.sh` | no | 2 | 0 | README.md:210, docs-site/docs/operations/public-demo.md:254 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/run-dev-tests.sh` | `scripts/test/run-dev-tests.sh` | no | 1 | 0 | README.md:208 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/run-integration-tests.sh` | `scripts/test/run-integration-tests.sh` | no | 2 | 0 | README.md:208, docs-site/docs/operations/fips-mode.md:145 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/run-summary-eval.sh` | `scripts/bench/run-summary-eval.sh` | no | 1 | 0 | docs-site/docs/operations/performance-tuning.md:322 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/safe-precommit.sh` | `scripts/dev/safe-precommit.sh` | no | 1 | 0 | README.md:207 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/score_asr_parity.py` | `scripts/bench/score_asr_parity.py` | no | 1 | 1 | docs-site/docs/features/local-transcription-models.md:174, backend/app/core/local_asr_catalog.py:625 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/security-scan.sh` | `scripts/security/security-scan.sh` | no | 2 | 0 | docs-site/docs/installation/deployment-variants.md:106, docs-site/docs/operations/security-hardening.md:354 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/stage_timing_report.py` | `scripts/bench/stage_timing_report.py` | no | 1 | 0 | docs-site/docs/operations/monitoring.md:234 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/test-lan-install.sh` | `scripts/test/test-lan-install.sh` | no | 3 | 0 | docs-site/docs/installation/small-business-lan.md:156, docs-site/docs/installation/small-business-lan.md:164 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/verify-embedding-models.py` | `scripts/guards/verify-embedding-models.py` | no | 1 | 3 | docs-site/docs/operations/performance-tuning.md:203, backend/app/core/embedding_models.py:103 | confirmed (user-page refs re-counted equal over docs-site/docs minus developer guide, root README\*.md, windows-installer; printed-ref column not re-derived exactly) |
| `scripts/voiceprint-backup.py` | `scripts/ops/voiceprint-backup.py` | yes | 0 | 2 | scripts/common.sh:949, scripts/common.sh:999 | confirmed (0 user-page refs; shipped per release-manifest.txt; printed refs exist in shipped code) |

The full per-reference list (including developer-guide pages, which tell developers, not users) is reproducible with the command in "How the lists were made".

## 9. Problems found and the lane that fixes each

| # | Problem | Evidence | Fixed by | verified |
|---|---|---|---|---|
| P1 | Doc names a compose file that does not exist | `docs-site/docs/operations/production-deployment.md:780` (`docker-compose.limits.yml`); no such file tracked | DOC-1a | confirmed (production-deployment.md:780; no docker-compose.limits.yml tracked); also docs/diarization-vram-profile/README.md:9 names nonexistent docker-compose.benchmark.yml |
| P2 | Release skill says `release.sh bump` edits root `package.json`/`package-lock.json`; it edits `frontend/` only | `.claude/skills/release/SKILL.md:22`; `scripts/release/20-bump.sh:94-108` | DOC-3a (skill text); ROOT-3 deletes the files | confirmed (SKILL.md:22; 20-bump.sh edits frontend/package.json only) |
| P3 | Root `package.json` has no consumer; Dependabot comment calls it "the one runtime dependency of the release tooling" | section 5 | ROOT-3 (deletes both files, `dependabot.yml`, `check-licenses.py`, `check_layout.py`) | corrected: the edit list must also cover scripts/dependency-audit.py:56 (NPM\_DIRS ".") and tests test\_dependency\_audit.py:153-155, test\_dependency\_diff.py:652 |
| P4 | D2 item 7 would merge the GPU embeddings files into the CPU file, which their own header (#660) forbids; the CPU file and a test already use the singular name `docker-compose.embeddings-gpu.yml` for a file that does not exist | `docker-compose.embeddings-gpu-a.yml:3-4`, `docker-compose.embeddings.yml:24`, `test_embeddings_overlay.py:3` | ROOT-2 (one `services/docker-compose.embeddings-gpu.yml`; fix the two stale names) | confirmed (diff a/b/c = 2 lines; embeddings.yml:24 and test\_embeddings\_overlay.py:3 name the nonexistent singular file) |
| P5 | `benchmark/` is git-ignored (`.gitignore:8`) yet six files are tracked in it (force-added). Moving them separates the tracked `reference.rttm` from the ignored `audio.wav` that `download.sh` writes beside it, and `docs/benchmark-corpus/model_parity_sets.json` names the pair together | `git check-ignore benchmark/diarization-boundary/README.md`; `karpathy/.../download.sh` writes next to itself | ROOT-3: move the six files, give the new folder `.gitignore` lines for `*.wav` and `*.words.json`, rewrite the six JSON strings, re-point `download.sh` | corrected: the six already include benchmark/diarization-boundary/.gitignore (\*.wav); 7 bench scripts read $main/benchmark/diarization-boundary/karpathy/... and must be re-pointed too |
| P6 | `backend/scripts/benchmark_boundary.py` runs inside the backend container; D4 moves it out of `backend/scripts`, which the dev override mounts as `./backend:/app`. `scripts/` is not mounted, and `backend/tests` import `der_metric`, `score_earnings21_cpwer` by path | `benchmark_boundary.py:142,535` (`/app/benchmark`, `/app/docs`); `test_earnings21_cpwer.py`, `test_reference_converters.py`, `diarization_scoring.py:12` | ROOT-3 with ROOT-2: either keep the three container-run files in `backend/scripts` (a stated D4 exception) or bind-mount `scripts/bench/diarization_boundary` in the dev override. Decision needed from XL-3; the ledger moves them per D4 | corrected (XL-3 decision): keep the six boundary-benchmark files in `backend/scripts` as a stated D4 exception, no bind-mount. Each imports `app.*` or is imported by `backend/tests` as `scripts.<name>` (`test_boundary_regression.py:86,167`, `test_earnings21_cpwer.py:14`, `test_reference_converters.py:19`), which a root `scripts/` path cannot satisfy in the container or in CI. Ledger rows 13, 15, 21, 26, 27, 31 become keep (ROOT-3) |
| P7 | `backend/scripts/create_minio_bucket.py` has no caller and no test; it duplicates backend startup, as its docstring says | section 3 | ROOT-3 (DELETE row) | confirmed (no caller; docstring says app.main creates the bucket); D4 text lists bucket creation as a keep, reconcile |
| P8 | `.gitleaksignore:39` keeps an entry for a script that will be deleted; `scripts/guards/tiers.toml:57-59` documents `backend/scripts/test_cloud_asr.py` as a collected-but-excluded test; `backend/.test_durations` has rows for deleted tests | section 4 | ROOT-3 (the first two); TST-7 (parity-ledger row for the test-shaped file) | corrected: .gitleaksignore:39 holds, but the tiers.toml:57-59 part rests on deleting test\_cloud\_asr.py, which is struck (benchmark README:81 runs it); shell\_dead\_code.txt:2 row also goes |
| P9 | `scripts/guards/check_scripts_mypy.py` builds `MYPYPATH` from three fixed roots; three packages move to subfolders | section 6 | ROOT-3 | confirmed (check\_scripts\_mypy.py:30 PACKAGES, :44 roots) |
| P10 | `scripts/build-offline-package.sh:336` and `write_layout_migration` generate `scripts/layout-migration.sh` at build time from `opentranscribe.sh`; no tracked file of that name. Correct, but any file listing the offline package contents must say "generated" | `build-offline-package.sh:335-340` | UPG-2 (already in its owns) | confirmed (build-offline-package.sh:335-336 write\_layout\_migration) |
| P11 | Shell scripts under `scripts/` that were broken by earlier moves cannot be told from this read-only pass; the 18 cross-folder sibling references and 345 self-path files are the exposure | section 7 | ROOT-3 (red-then-green per moved shell script) | confirmed (345 self-paths=y rows in the ledger; plan statement) |

## 10. Pending and not done

- Everything here is read-only; no guard was changed and no file outside `inventory/` was written. Nothing needed a database, a stack or a build.
- `apply-move-map.py --coverage scripts` does not exist yet (ROOT-2); the coverage and uniqueness checks above were run by a throwaway script over `git ls-files`, and ROOT-2 must re-run them with the tool.
- XL-3: verify sections 1 to 5 (every DELETE re-searched by someone who has not read this note), the placement choices in section 1, and P5/P6.

## How the lists were made

Throwaway scripts in `.claude/tmp/root1/` (deleted after the commit): `git ls-files` for the rows; `git grep -lwF` for consumers; for C19, a token scan `(\./)?(backend/)?scripts/[\w./-]+` over the user pages and the shipped-code files, kept when the token is an old path of a moving row; for the sibling list, a scan for a loose base name beside a `SCRIPT_DIR`/`dirname`/`__file__`/`./` form.
