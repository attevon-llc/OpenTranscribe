# Commit gates: pre-commit tiers, concurrent writers, fix the finding

Moved intact from the root `CLAUDE.md`. The one-line rules stay there.

## Pre-commit / lint hooks

**Every commit must pass pre-commit — no exceptions, and never `--no-verify`.** The hooks are installed locally and are the *same* checks CI runs in its "Run Pre-commit Hooks" job, so anything you skip locally fails the PR instead. Running `ruff` (or any single hook) by hand is **not** a substitute: mypy and prettier catch a different class of problem and have both blocked a PR that was otherwise green locally.

Run the full suite before committing — not just the staged subset, and through the
concurrency-guarded wrapper, not bare `pre-commit` (issue #434):

```bash
scripts/dev/safe-precommit.sh run --all-files                      # commit-stage tier
scripts/dev/safe-precommit.sh run --all-files --hook-stage pre-push # push-stage tier
```

**The gate is TIERED (issue #688), and CI runs BOTH tiers.** The commit stage is the fast
edit loop (eslint + svelte-check, bandit over the staged files); the push stage carries the
two whole-tree jobs that dominated it — the frontend production `vite build` and
`bandit -r backend/`. ⚠️ `pre-commit run --all-files` with no `--hook-stage` runs
**default-stage hooks only** (`default_stages: [pre-commit]`), so "I ran pre-commit" no
longer means "I ran everything CI runs" — run the second line too before pushing.
`.github/workflows/pre-commit.yml` has a step per stage and
`backend/tests/unit/tooling/test_precommit_stage_ci_parity.py` fails if a hook ever sits in a stage
CI does not invoke.

**One-time local setup, per checkout:** `pre-commit install --install-hooks` — the config's
`default_install_hook_types` now wires `pre-commit`, `commit-msg` and `pre-push`, but it
only affects a *future* install; an already-installed checkout has just the `pre-commit`
script and neither the push tier nor conventional-commit message linting fires until you
re-run it. ⚠️ **Never run it from a git worktree**: `.git/hooks` there resolves to the
shared common git dir, so you would rewrite the hooks of the main checkout and every other
worktree at once.

The wrapper (`scripts/dev/safe-precommit.sh`, self-test: `scripts/dev/safe-precommit-selftest.sh`)
refuses to start — rather than racing silently — when either of the two *known* unsafe
overlaps below is already in flight: another `safe-precommit.sh` run, or a
`run-mutation-tests.sh --verify` run holding one of its per-module locks. **It does not make
an arbitrary unstaged edit elsewhere in the tree safe** — only those two specific hazards.

> ⚠️ **NEVER run `git commit` (or a bare `pre-commit run`) while anything else is writing to
> this checkout.** Both stash every unstaged change in the entire repo — including another
> agent's in-flight work in files you are not touching — and restore it when the run ends. What
> you staged is irrelevant: the stash happens *before any hook runs* and covers the whole tree.
>
> **Correction (pinned pre-commit 4.7.0, `pre_commit/commands/run.py:344`):**
> `stash = not args.all_files and not args.files`. So `pre-commit run --all-files` and
> `pre-commit run --files <paths>` do **not** stash. An earlier version of this note said all
> three forms stash; that was wrong for those two. `safe-precommit.sh` still guards its two other
> hazards, and a hook that rewrites files still changes the tree. The commit-hook path (plain
> `git commit`) and a bare `pre-commit run` do stash, so the rest of this section stands.
>
> CI's commit-stage leg `SKIP`s `frontend-check`, `bandit`, `guard-stylelint-staged`, `guard-suppressions` (their pre-push supersets run in the same workflow) and `gitleaks`, `check-parity-ledger` (vacuous under `--all-files`; the real check is `gitleaks-tree` and the merge-base step); both legs skip `guard-naming-leaks` (seam-guard.yml runs it). Proof: `test_superseded_hook_skips.py`. `guard-suppressions` and `guard-naming-leaks` read only the staged files at commit and the whole tree at push (`-tree` aliases).
>
> **The hazard is CONCURRENCY, not who is committing.** Read this as a rule about how many
> writers share the checkout, and do not over-apply it into "a subagent may never commit" —
> that costs a pointless round trip on solo work and gets ignored as obviously too strict:
>
> | Shape | Commit? | Why |
> |---|---|---|
> | A **lone** writer — one agent, sole occupant of the checkout | ✅ yes | Nothing else in flight to stash |
> | An agent in **its own worktree** | ✅ yes | Separate index and stash; no cross-lane exposure |
> | The orchestrator, after **every** dispatched writer has reported | ✅ yes | Tree is quiet |
> | **Two or more writers on one branch**, each committing | ⛔ **never** | Each run stashes the other N−1 mid-edit |
>
> Only the last row is forbidden — but it is the one that keeps happening, because each writer
> individually looks safe to itself.

The incident write-ups (background subagents you just dispatched count as writers, a test run is a writer's victim, the three observed failure modes, the staged-snapshot trap) and the multi-writer conventions are in `docs/agent-workflow/pre-commit-and-concurrent-writers.md`. **Read it before dispatching more than one writer into a checkout.**

## What a commit costs, and run the fixers first

`git commit` runs the commit-stage hooks one after another. Measured 2026-12-21 on staged one-line
changes in a lane worktree, on a host at load 20 to 50 (48 cores), so a quiet host is faster. "Cache
off" is `OT_GUARD_CACHE=0` in the same session:

| One changed file | Cache off | Warm cache |
|---|---|---|
| Docs `.md` | 22 to 26 s | 3.5 s |
| `backend/app` `.py` | 36 to 48 s | 17 to 21 s |
| `scripts` `.py` | 29 to 35 s | 13 s |
| `.svelte` component | 66 to 73 s | the same (svelte-check) |
| Shell script | 6 to 9 s | the same |
| Engine `.rs` | 14 to 26 s | the same (cargo's own cache) |

**The guard cache** (`scripts/guards/_verdict_cache.py`): inside a commit hook `guard-vulture`,
`guard-markdown`, `check-test-skips` and seven AST guards (session lifetime, error disclosure, SQL
layer, query bounds, API boundary, raw env, status writes) keep what each unchanged file yielded, under
`.cache/ot-guards/`, keyed by content. Baselines are compared on every run. Any change under
`scripts/guards/`, to the tool or to its config empties it, so that commit pays the full price. CI,
`scripts/dev/safe-precommit.sh run --all-files`, `release.sh`, every `ot-pipeline` mode,
`scripts/dev/lane-check.sh` and a guard run by hand never use it. A bare
`pre-commit run --all-files` still does: use the wrapper. `OT_GUARD_CACHE=0` turns it off. If a
commit passed here and the same guard fails in CI, run it with that variable and report the
difference as a cache defect.

- **Run the fixers before `git commit`.** A hook that rewrites a file fails the commit, and the whole
  set then runs a second time. `pre-commit run` takes one hook id at a time:

  ```bash
  scripts/dev/safe-precommit.sh run ruff-format --files <paths>   # Python
  scripts/dev/safe-precommit.sh run prettier --files <paths>      # frontend and docs-site
  scripts/dev/safe-precommit.sh run shfmt --files <paths>         # shell
  ```

- **Check the commit message before committing** (`type(scope): summary`, one scope). The
  commit-msg hook runs after the whole hook set, so a rejected message costs a full run.

## Fix the finding, never silence it

**A hook failure is information, not an obstacle.** The lint gate has already caught real defects in
this repo that review missed — an `Any` used but never imported, a `!=` status assertion that
passes on a 500, a test whose every assertion sat inside a loop over an empty list. Silencing any
of those would have shipped the bug with a clean gate.

The test to apply: **would this change still be an improvement if the linter were deleted
tomorrow?** A fix makes the code better; a suppression only makes the tool quieter.

| Legitimate | Not legitimate |
|---|---|
| Re-staging after `prettier` / `ruff format` **rewrote** the file — they mutate, then report failure. That is the documented workflow, not a bypass. | Adding `# noqa`, `# type: ignore`, `# fmt: off`, or an eslint-disable to make a real finding go away |
| A **type annotation** that tells the checker what an untyped third-party call returns (`response: dict[str, Any] = client.search(...)`). Every downstream use is still checked. | **Widening to `Any`** to stop mypy complaining about a genuine mismatch. That deletes the check. |
| `# noqa: <RULE>` **with a written reason**, where the rule is genuinely inapplicable and no restructuring removes it | Moving an existing `noqa` so the tool finally honours it, without asking whether the suppression was ever right |
| Fixing a test so the auditor's finding disappears | Adding an `audit-allowlist.txt` entry to clear a finding you could fix |
| `--no-verify` | **Never.** Not once, not "just this commit". |

**Worked example, because the wrong version looked reasonable.** `scripts/bench/benchmark_rag.py` raised
`E402` on an import that must follow a `sys.path.insert`. The first attempt relocated a stale
`noqa` so ruff would honour it — quieter tool, unchanged code. The actual fix was to move the
import **into the function that uses it**, which the same file already did eleven lines further
down for the identical reason. Zero suppressions, ruff clean, and the file got *simpler*. Reaching
for `noqa` also nearly buried the `F821` beside it: `Any` was used and never imported.

**When a hook fails, read the finding before deciding it is spurious.** Roughly half the failures
blamed on the stash window (above) were real.

Manual frontend check: `./scripts/dev/frontend-check.sh [--no-claude] [--check-only]`. Inside Claude Code: `/fix-frontend`.
