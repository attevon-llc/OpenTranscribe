# scripts/guards/audit_tests: test-suite quality tooling (issue #431)

Entry point: `scripts/guards/audit-tests.py` (the detectors, allowlist, selftest cases and CLI live in this package). Siblings: `scripts/test/analyze-test-timing.py`, `scripts/test/run-mutation-tests.sh`, `scripts/guards/audit-session-lifetime.py` and `scripts/guards/audit-error-disclosure.py`. The gate's own contract is in `backend/tests/CLAUDE.md`. Every detector, what it caught and the measured numbers: `scripts/notes/audit-tests-detectors.md`.

### Four tools that keep the suite honest (issue #431)

A test that cannot fail is worse than no test: it buys false confidence and hides the defect it
was written to catch. These exist because this repo had shipped all four failure modes — an
assertion that passed against an empty index, a `gpu` marker that selected nothing, 240 security
tests gated off behind stale env vars, and a progress endpoint returning a hardcoded value that
no test referenced.

```bash
python3 scripts/guards/audit-tests.py backend/tests        # 23 detectors (21 AST + tree-wide orphan-fixture / orphan-helper in `orphans.py`), exits 1 on new offenders
cd frontend && npm run test:audit                   # the vitest sibling, 10 detectors
npm run test:audit:selftest                         #   ...and ITS self-test (prints its case count; 32 when last counted)
python3 scripts/test/analyze-test-timing.py <junit.xml> [--baseline baseline.xml]
./scripts/test/run-mutation-tests.sh --module spans      # opt-in, never in the gate or CI
```

- **The auditors are allowlist-gated**, keyed `<file>::<test>::<category>` with a mandatory
  written reason. The category is part of the key on purpose: an entry keyed by test alone once
  exempted a test from all six detectors at once.
- **`--selftest` is not optional ceremony.** It caught two detectors in each auditor that matched
  *nothing* — silently reporting 0 findings, which is indistinguishable from a clean suite. Any
  new detector needs a must-fire case and a must-stay-clean case.
- **`scripts/test/analyze-test-timing.py` finds barriers, not just slow tests.** Unrelated tests from many
  files sharing a sub-second duration band is a released lock queue, not a coincidence; that is
  how one worker was found owning 81% of the wall clock.
- **Coverage says a line RAN; mutation testing says the suite would NOTICE if it were wrong.**
  Scoped to six security-critical modules. A surviving mutant is a finding — add the missing
  assertion, or conclude the line is dead and delete it. Never loosen a test to kill one.
- **Profile before theorising about test speed.** Two plausible hypotheses cost two full
  measurement cycles on the Redis-retry bug; `python -m cProfile -o out.prof -m pytest <test>`
  found it in one.

Current (measured 2026-09-12 via `./scripts/test/run-integration-tests.sh`'s unit/API phase, under
load — quote the command, not the number, if you are unsure): backend
**14,746 passed / 79 skipped** in that phase. A prior entry here read 12,882/148 (2026-09-05);
that is not this run under-reporting, it is the same rot this section warns about — re-derive,
don't diff against a remembered number. (Re-checked 2026-10-27: `cd backend && pytest tests --collect-only -q -n0`
lists ~20,200 test ids across all markers, so the 14,746 above predates ~6 weeks of growth; the passed

Test counts and timing figures rot: re-derive with `scripts/test/run-backend-tests.sh --summary`; the root `baseline.xml` for `--baseline` is untracked, so regenerate it from a current junit run. Profile before theorising about test speed (`python -m cProfile -o out.prof -m pytest <test>`), and note that collection, not a lock barrier, dominates the unit-suite wall clock (`scripts/notes/audit-tests-detectors.md`).
