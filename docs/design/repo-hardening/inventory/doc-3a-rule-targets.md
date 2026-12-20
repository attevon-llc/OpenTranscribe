# DOC-3a: rule-by-rule targets for the ten non-backend, non-frontend `CLAUDE.md` files

Red list (lines today, cap goal 200): `CLAUDE.md` 361, `scripts/CLAUDE.md` 397,
`scripts/guards/audit_tests/CLAUDE.md` 312, `scripts/release/CLAUDE.md` 286,
`scripts/bench/speaker_bank/CLAUDE.md` 177 (ok), `scripts/release-tests/CLAUDE.md` 155 (ok),
`engine/CLAUDE.md` 105 (ok), `docs-site/CLAUDE.md` 43, `.github/CLAUDE.md` 41,
`scripts/ops/pki/CLAUDE.md` 37, `scripts/test/e2e/CLAUDE.md` 27. Four files are over 200.

Targets: STAYS (kept in the file), MOVES-TO-DOC (long detail to a page the file points at),
MOVES-TO-RULES (path-scoped `.claude/rules/`), CODE (a guard or test enforces it, so the prose goes).

| File | Section | Target |
|---|---|---|
| `CLAUDE.md` | opentr.sh rule, never-kill rule, GPU 0/1/2 text, local-vs-Hub images | STAYS (owner rules) |
| `CLAUDE.md` | Pre-commit tiering, stash/concurrency box, incident wording | MOVES-TO-DOC `docs/agent-workflow/commit-gates.md`; the one-line rules and the table stay |
| `CLAUDE.md` | Fix the finding, never silence it (table, worked example) | MOVES-TO-DOC `docs/agent-workflow/commit-gates.md`; the test sentence stays |
| `CLAUDE.md` | Cosine, chat-masking, ranking traps | MOVES-TO-DOC `docs/agent-workflow/repo-wide-traps.md`; one line each stays |
| `CLAUDE.md` | Testing detail (gate flags, coverage, four tools) | MOVES-TO-DOC `docs/agent-workflow/testing-entry-points.md`; entry commands stay |
| `CLAUDE.md` | Shell and script conventions | STAYS in `scripts/CLAUDE.md` (Gotchas: header, `--help`, shared helpers in `scripts/lib/`); the shell language rules are the global `rules/shell.md`, so no second copy is made here |
| `CLAUDE.md` | Subsystem table | STAYS (pointers) |
| `scripts/CLAUDE.md` | Per-script catalogue ("Which script to reach for", scale testing, destructive list, gotchas) | MOVES-TO-DOC `scripts/notes/scripts-reference.md` with every name as a full path; the map, the destructive-op warning and the traps stay |
| `scripts/guards/audit_tests/CLAUDE.md` | Detector-by-detector detail | MOVES-TO-DOC `scripts/notes/audit-tests-detectors.md`; purpose, commands, allowlist rule stay |
| `scripts/release/CLAUDE.md` | Signing, publish, manifest gate detail | MOVES-TO-DOC `scripts/notes/release-pipeline-detail.md`; stage contract and exit codes stay |
| `scripts/ops/pki/CLAUDE.md`, `docs-site/CLAUDE.md`, `.github/CLAUDE.md`, `engine/CLAUDE.md`, `scripts/test/e2e/CLAUDE.md`, `scripts/release-tests/CLAUDE.md`, `scripts/bench/speaker_bank/CLAUDE.md` | all | STAYS; only stale paths fixed |
