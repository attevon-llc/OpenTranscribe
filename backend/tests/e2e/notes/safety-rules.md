# E2E safety rules (full text)

Safety rules (non-negotiable) — enforced by `unit/tooling/test_e2e_data_hygiene.py`

These three rules used to be prose only, and had already been broken: a registration test
with a hard-coded `test@example.com` created a real account on the live stack that had to be
deleted by hand. `unit/tooling/test_e2e_data_hygiene.py` now enforces all three by AST over
`tests/e2e/*.py`, in the **fast unit suite** — before any browser touches the stack. Each
check has an allow-list requiring a **written reason** (the `test_ddl_marker_discipline.py`
pattern), and six "guard the guard" tests so a scanner that silently matches nothing cannot
pass everything — one of which caught exactly that: the UI-creation half matched by string
equality against selectors that embed the label (`"button:has-text('Create Account')"`), so it
was finding nothing at all.

- **A test that executes real infrastructure tooling must be scoped to a namespace no real
  object can occupy — and the scoping must be asserted, not intended** (issue #693).
  `unit/tooling/test_opentr_stop_container_scoping.py` extracts `opentr.sh`'s straggler-cleanup loop
  and *runs* it, which is the whole value of the test — and, unscoped, ran
  `docker stop && docker rm` over the live dev stack: **17 containers destroyed by a routine
  `pytest tests/`**, from a file in `tests/unit/` with no marker. It now drives the loop through
  `OPENTR_STOP_PROJECT_LABEL`/`_ALT` (defaulting, in `opentr.sh`, to the real project names) at a
  per-test `*-pytest-<uuid4>` compose project, with three guards: a fixture that **refuses** to
  hand the loop to a real-docker test unless every project-label filter is an overridable
  `${...}`; a fake-`docker`-on-`PATH` test asserting the filters it actually issued name only
  that namespace; and a test pinning the unset default to the two real names. Skipping the
  scoping is not a smaller version of this test — it is the incident.
- **E2E must never persist changes to dev data.** Upload tests delete what they create (API
  delete, falling back to `/force`); transcript-edit tests use the **cancel path only**.
  Cleanup must be in a `finally`, a fixture teardown that deletes, or an `addfinalizer` — **a
  delete on the happy path does not count**, because the assertion most likely to fail is the
  one *after* the object was created. A fixture's `page.close()`/`context.close()` teardown is
  explicitly not accepted as data cleanup.
- **Never name a persistent object with a fixed identity.** Emails, created-object
  `name`/`title` payloads, and values typed into a name field all need a `uuid4`/random
  suffix. `admin@example.com` / `password`, `nonexistent@example.com`,
  `nosuchuser-e2e@example.com` and the `ldap-*`/`kc-*` IdP fixtures are the allow-listed
  shared identities. `scripts/dev/cleanup-test-users.py`'s `ORPHAN_PATTERNS` is the backstop for
  runs that die mid-flight — **add your prefix there in the same commit** (`mfa-e2e-` was
  missing for as long as `test_mfa.py` leaked one account per run). For everything that is
  NOT a user email — uploaded media filenames, collection/tag/watch-source/speaker-profile
  names, chat conversation titles — the equivalent backstop is
  `scripts/dev/cleanup-test-data.py` (issue #629), registered in
  `backend/tests/unit/tooling/test_cleanup_test_data_safety.py`'s prefix-registration gate: a new
  `..._PREFIX = "foo-"` constant anywhere under `backend/tests` that isn't in that script's
  `MEDIA_FILENAME_SPECS`/`NAME_PREFIXES` fails the fast unit suite, not silently leaked
  forever. Chat conversation titles use `e2e/conftest.py`'s `unique_conversation_title()`
  helper (prefix `E2E_CONVERSATION_PREFIX = "e2e-chat-"`) — deliberately its own helper, not
  a reuse of `test_chat.py`'s `_unique()`, which also names LLM provider configs and would be
  wrong to prefix the same way. Both scripts are unconditionally invoked (Tier A only, via
  `cleanup-test-data.py --execute-unambiguous`) at the start AND, from an EXIT trap, at the
  end of `scripts/test/run-integration-tests.sh` and `scripts/test/e2e/run-e2e.sh` (and once, after all
  phases, by `scripts/test/run-dev-tests.sh`), degrading rather than blocking the run on failure
  and never changing its exit code; `OT_SKIP_TEST_DATA_SWEEP=1` is the escape hatch. See
  "Cleaning up after tests" below for the rest of the rule.
- **Negative-login tests must use a nonexistent account** (`nonexistent@example.com`,
  `nosuchuser-e2e@example.com`, `ldap-nosuchuser-e2e`), never a wrong password for
  `admin@example.com` — lockout is keyed on the **resolved account** (`canonical_identifier`
  collapses an `ldap_uid` onto the account's email) and escalates, so one such test poisons
  every later test that logs in as that account. Where the real-user branch genuinely differs
  — an LDAP bind rejection — use an account that never authenticates successfully anywhere in
  the suite (`test_ldap_oidc.py`'s `LDAP_NEGATIVE_USER`), so no local `User` is ever
  provisioned and its lockout bucket belongs to nothing. Registration forms are exempt from
  this check: they have `#email`/`#password` fields but submitting one is not a login.
- Dev relaxes auth limits (`deploy/compose/dev/docker-compose.dev.yml`: `RATE_LIMIT_AUTH_PER_MINUTE=120`,
  `ACCOUNT_LOCKOUT_THRESHOLD=100`, and — since issue #632 — `MAX_CONCURRENT_SESSIONS=1000`, all
  `DEV_*`-tunable). **Prod never loads that overlay** — don't write a test that only passes
  under the relaxed values. `shared_auth_state`/`gallery_page` exist to log in **once per
  session** for the same reason. `MAX_CONCURRENT_SESSIONS` sits on the `x-dev-environment`
  ANCHOR rather than on `backend` alone, unlike the other two: the nightly `session.cap_sweep`
  runs on `celery-cpu-worker`, and if that process disagreed with `backend` about the cap it
  would evict the dev stack's sessions back to 5 every night. Don't add a session-cap e2e test
  either — it would exercise the relaxation, not the cap; that control is covered at unit/API
  level only (`backend/tests/unit/auth/test_session_ceiling.py`,
  `backend/tests/unit/auth/test_session_cap_sweep.py`).

## Failure traces for custom contexts

pytest-playwright's `--tracing retain-on-failure` only covers its own `context`/`page` fixtures,
but most fixtures here call `browser.new_context(...)` directly. `trace_capture.py` (installed by
the `browser` fixture override in `conftest.py`) wraps `browser.new_context`, so every such
context records a trace. It is kept only if the test's setup, call or teardown failed, at
`<--output>/<slugified node id>/custom-trace-<N>.zip` (the per-phase `--output` dir from
`run-e2e.sh`); `--tracing off|on` is honoured. Open one with `playwright show-trace <zip>`.
Pinned by `unit/tooling/test_e2e_trace_capture.py`. Don't launch your own browser in a test: contexts
from it would bypass the wrapper.
