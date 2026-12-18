#!/bin/bash
#
# scripts/lib/dev-test-quiesce.sh — the bounded wait that sits between run-dev-tests.sh's backend
# phase and its browser phase. Sourced, not an entry point. Expects the caller's VENV_PY, REPO_ROOT,
# CPU_WORKER_CONTAINER (optional), overlay_container_name (dev-test-overlays.sh) and the
# YELLOW/GREEN/NC colour variables.

# --------------------------------------------------------------------------- quiesce
# Wait, bounded, for the stack to go quiet before handing it to the browser suite.
#
# ⚠️ This is the single largest cause of e2e failures in a chained run, and it is not a
# property of the e2e tests. Natural experiment, same tree, same day:
#
#   run-e2e.sh standalone (19:58)            323 passed,  0 failed,               551 s
#   the same suite as phase 2 here (20:50)   333 passed,  7 failed,               611 s
#   the same suite as phase 2 here (01:31)   314 passed, 13 failed + 13 errors,   919 s
#
# The backend phase is a ~25-minute 48-worker suite; when it returns, the reindex /
# search_index_maintenance work it dispatched is still running. Direct evidence from the
# 01:31 log, before this existed:
#   AssertionError: the chunk index stayed unavailable across 4 attempts
#                   (TransportError(503, 'search_phase_execution_exception'))
#
# Four legs, one shared budget, and NON-FATAL: a stack that will not settle is reported and
# the suite runs anyway. Turning "still busy" into a gate failure would replace a diagnosable
# pile of timeouts with an undiagnosable red phase, and the e2e suite's own session preflight
# (backend/tests/e2e/conftest.py::_stack_preflight_problem) still refuses a genuinely broken stack.
#
# The budget is SOFT: each leg finishes the probe it is in (a Celery `inspect` broadcast has
# its own 3 s timeout), so a 60 s budget was measured taking 68 s. It bounds the wait, it is
# not a deadline the function meets to the second — do not write a test that asserts it is.
QUIESCE_BUDGET_S="${QUIESCE_BUDGET_S:-180}"

await_stack_quiesce() {
    # Budget comes from the environment (QUIESCE_BUDGET_S), not a parameter: there is one
    # call site and a test needs to shorten it without this growing an argument contract.
    local budget="$QUIESCE_BUDGET_S"
    local started
    started=$(date +%s)
    echo -e "${YELLOW}==>${NC} quiesce: waiting for the stack to settle before the browser suite" \
        "(budget ${budget}s)"

    # Legs 1 and 2: backend /health steady, then OpenSearch settled.
    #
    # Leg 1 REUSES backend/tests/e2e/conftest.py::_await_stable_backend rather than
    # re-implementing "N consecutive 200s" here — that helper is the one the e2e suite's own
    # preflight uses, and a second copy in bash would be free to drift from it. It is loaded by
    # path (the e2e tree is its own pytest rootdir, so there is no importable package name).
    # If it cannot be loaded, this leg is SKIPPED with a loud message rather than silently
    # replaced by a lookalike: the suite's preflight still runs the real thing.
    local py_out py_rc=0
    py_out=$("$VENV_PY" - "$budget" "${REPO_ROOT:-$PWD}" 2>&1 <<'PYEOF'
import contextlib
import importlib.util
import io
import os
import pathlib
import re
import sys
import time

import requests

budget = float(sys.argv[1])
repo_root = pathlib.Path(sys.argv[2])
deadline = time.monotonic() + budget
backend_url = os.environ.get("E2E_BACKEND_URL") or "http://localhost:" + os.environ.get("BACKEND_PORT", "0")
# st_target exports the OBSERVED ports; port 0 (unreachable) makes a stack that publishes none
# read as "NOT SETTLED" below instead of silently probing the live stack's stock port.
opensearch = "http://localhost:" + os.environ.get("OPENSEARCH_PORT", "0")
failed = False

conftest = (repo_root / "backend/tests/e2e/conftest.py").resolve()
await_stable = None
noise = io.StringIO()
try:
    sys.path.insert(0, str(conftest.parent))
    spec = importlib.util.spec_from_file_location("_ot_e2e_conftest", conftest)
    module = importlib.util.module_from_spec(spec)
    with contextlib.redirect_stderr(noise), contextlib.redirect_stdout(noise):
        spec.loader.exec_module(module)
    await_stable = module._await_stable_backend
except Exception as exc:
    print(f"  backend : SKIPPED — could not load {conftest}::_await_stable_backend ({exc})")

if await_stable is not None:
    t0 = time.monotonic()
    # Capped at 60% of the budget, deliberately. A backend that is flapping (see the
    # --reload-dir note in deploy/compose/dev/docker-compose.dev.yml) never produces 3 consecutive 200s,
    # and an uncapped leg 1 would eat the whole budget and leave OpenSearch reported as
    # "NOT SETTLED after 0s" having never been probed — measured, on the first live run.
    problem = await_stable(backend_url, required=3, budget=max(5.0, budget * 0.6))
    if problem:
        print(f"  backend : NOT STEADY after {time.monotonic() - t0:.0f}s — {problem}")
        failed = True
    else:
        print(f"  backend : steady (3 consecutive /health 200s) in {time.monotonic() - t0:.0f}s")

# Leg 2: OpenSearch. `status != red` alone is not settled — a cluster relocating or
# initialising shards, or with queued cluster tasks, answers a search with the
# search_phase_execution_exception above.
t0 = time.monotonic()
last = "no probe completed"
settled = False
first = True
# At least one probe, always: an earlier leg overrunning the shared deadline must not turn
# this one into a verdict it never measured.
while first or time.monotonic() < deadline:
    first = False
    try:
        health = requests.get(f"{opensearch}/_cluster/health", timeout=5).json()
        busy = (
            int(health.get("initializing_shards", 0))
            + int(health.get("relocating_shards", 0))
            + int(health.get("number_of_pending_tasks", 0))
        )
        last = f"status={health.get('status')} busy={busy}"
        if health.get("status") in ("green", "yellow") and busy == 0:
            settled = True
            break
    except Exception as exc:
        last = f"unreachable ({type(exc).__name__})"
    time.sleep(2.0)
if settled:
    print(f"  opensearch: settled ({last}) in {time.monotonic() - t0:.0f}s")
else:
    print(f"  opensearch: NOT SETTLED after {time.monotonic() - t0:.0f}s — {last}")
    failed = True

# Leg 3: the FRONTEND is warm enough to serve an app shell.
#
# ⚠️ A 200 on `/` proves nothing here, which is why this leg is not a port check. The dev
# frontend is Vite, which answers `/` immediately with a nearly-empty index.html and then
# transforms the module graph ON DEMAND, per request. So the first navigation after a
# container recreate pays for compiling the whole SPA — and that cost lands on whichever
# test happens to go first, as a fixture timeout rather than a failure anyone can read.
#
# Measured 2026-09-09: a `--e2e-only` run whose overlay batch had just rebuilt and recreated
# the containers reported `341 passed, 23 skipped, 1 error`, the error being
# `gallery_page` timing out on `.gallery-action-buttons` at APP_SHELL_READY_MS (30 s) —
# while the other three legs all reported settled. The backend was fine; nothing waited for
# the frontend. That is the whole of the "e2e collapses on the FIRST run against a freshly
# started stack" shape: every earlier leg watches a service the browser is not blocked on.
#
# The probe fetches `/` and then fetches the entry module the HTML actually references, so
# Vite is made to do the transform HERE, on the quiesce's budget, instead of inside a test's
# 30 s fixture. Requiring two consecutive FAST responses distinguishes "compiled and cached"
# from "answered once, slowly, while still compiling".
frontend = "http://localhost:" + os.environ.get("FRONTEND_PORT", "0")
# Shared with conftest.py's session preflight -- ONE detector, deliberately. `sys.path`
# already carries backend/tests/e2e from the `_await_stable_backend` load above; import it
# defensively anyway, because that load is in a try/except and may not have run. A failure
# here degrades this one probe instead of aborting the whole quiesce.
try:
    from frontend_warm import find_entry_modules
except ImportError as exc:
    find_entry_modules = None
    _warm_import_error = f"{type(exc).__name__}: {exc}"
t0 = time.monotonic()
last = "no probe completed"
warm = False
streak = 0
first = True
while first or time.monotonic() < deadline:
    first = False
    try:
        shell = requests.get(frontend, timeout=30)
        # The entry is whatever the shell declares; never hardcode /src/main.ts, which is a
        # SvelteKit layout detail that has moved before.
        #
        # ⚠️ Detection is IMPORTED, not re-implemented here. This block used to carry its own
        # regex matching `<script src="..." type="module">`, which SvelteKit never emits (it
        # references the client entry from an INLINE script). That draft had already been
        # written, rejected and documented over in conftest.py -- and then shipped here
        # anyway. It matched nothing on a perfectly healthy dev server, so this step burned
        # 170s of its 180s budget, printed "frontend: NOT WARM", and let the browser suite
        # start against an uncompiled module graph. Vite's on-demand transform then landed on
        # whichever test ran first: 3 failed + 3 errors on 2026-09-12, every one a
        # wait_for_selector timeout on `.gallery-action-buttons`, every one passing in
        # isolation seconds later.
        if find_entry_modules is None:
            last = f"detector unavailable ({_warm_import_error})"
            break
        entries = find_entry_modules(shell.text)
        if shell.status_code != 200:
            last = f"shell HTTP {shell.status_code}"
        elif not entries:
            # No module refs is a served-but-not-a-SPA answer (an nginx error page) OR the
            # prod overlay, whose hashed bundles need no warming at all. Report it rather
            # than calling it warm; it is not necessarily a fault.
            last = "shell references no Vite modules — prod overlay, or not the dev server?"
        else:
            url = entries[0]
            if url.startswith("/"):
                url = frontend + url
            probe_started = time.monotonic()
            mod = requests.get(url, timeout=60)
            took = time.monotonic() - probe_started
            last = f"entry {mod.status_code} in {took:.1f}s"
            if mod.status_code == 200 and took < 2.0:
                streak += 1
                if streak >= 2:
                    warm = True
                    break
            else:
                streak = 0
    except Exception as exc:
        streak = 0
        last = f"unreachable ({type(exc).__name__})"
    time.sleep(2.0)
if warm:
    print(f"  frontend: warm ({last}) in {time.monotonic() - t0:.0f}s")
else:
    # Non-fatal, like every other leg: a cold frontend makes the suite slow and flaky, it
    # does not make the stack broken, and the e2e suite's own preflight still refuses a
    # genuinely dead one.
    print(f"  frontend: NOT WARM after {time.monotonic() - t0:.0f}s — {last}")
    failed = True

sys.exit(1 if failed else 0)
PYEOF
    ) || py_rc=$?
    echo "$py_out"

    # Leg 3: Celery idle. One `docker exec` holding a poll loop, not a probe per sample —
    # measured 15 s for a single cold exec, which would dominate the budget.
    #
    # active + reserved only. `scheduled` holds ETA/countdown tasks (retries, beat work due
    # later) and is NOT zero on an idle stack — measured 5 sitting on cpu-processor with
    # nothing running — so requiring it to drain would burn the whole budget every run.
    local worker="${CPU_WORKER_CONTAINER:-}"
    [[ -z "$worker" ]] && worker="$(overlay_container_name celery-cpu-worker)"
    local celery_rc=0
    if [[ -z "$worker" ]]; then
        echo "  celery  : SKIPPED — no celery-cpu-worker container found"
    else
        local remaining=$((budget - ($(date +%s) - started)))
        [[ "$remaining" -lt 5 ]] && remaining=5
        local celery_out
        # ⚠️ `-i` is load-bearing. Without it docker exec does not forward stdin, so
        # `python -` reads EOF, runs an EMPTY program and exits 0 — measured while writing
        # this: a green leg that had inspected nothing. The empty-output guard below is the
        # second half of that fix, so a future regression is reported rather than silent.
        # `timeout` outlasts the program's own deadline (`remaining`) plus its inspect timeouts, so a
        # hung exec (daemon stall, wedged container) ends the leg instead of blocking the gate.
        celery_out=$(timeout "$((remaining + 60))" docker exec -i "$worker" python - "$remaining" 2>&1 <<'PYEOF'
import sys
import time

from app.core.celery import celery_app

deadline = time.monotonic() + float(sys.argv[1])
inspector = celery_app.control.inspect(timeout=3.0)
streak = 0
busy: dict[str, int] = {}
t0 = time.monotonic()
while time.monotonic() < deadline:
    busy = {}
    for kind in ("active", "reserved"):
        replies = getattr(inspector, kind)()
        # None is "no worker replied" (broker down, workers gone), which says nothing about
        # whether work is running: unknown must not read as idle.
        if replies is None:
            busy[f"no reply to {kind}"] = 1
            continue
        for worker, tasks in replies.items():
            if tasks:
                busy[worker] = busy.get(worker, 0) + len(tasks)
    if busy:
        streak = 0
    else:
        streak += 1
        if streak >= 2:
            print(f"  celery  : idle (active+reserved == 0, twice) in {time.monotonic() - t0:.0f}s")
            sys.exit(0)
    time.sleep(2.0)
detail = ", ".join(f"{w}:{n}" for w, n in sorted(busy.items())) or "unknown"
print(f"  celery  : STILL BUSY after {time.monotonic() - t0:.0f}s — {detail}")
sys.exit(1)
PYEOF
        ) || celery_rc=$?
        if [[ -z "${celery_out// /}" ]]; then
            echo "  celery  : NOT MEASURED — the inspect probe produced no output"
            celery_rc=1
        else
            echo "$celery_out"
        fi
    fi

    local elapsed=$(($(date +%s) - started))
    if [[ "$py_rc" -eq 0 && "$celery_rc" -eq 0 ]]; then
        echo -e "${GREEN}<==${NC} quiesce: stack settled in ${elapsed}s (budget ${budget}s)"
    else
        echo -e "${YELLOW}<==${NC} quiesce: NOT fully settled within ${elapsed}s of a ${budget}s" \
            "budget — running the e2e suite anyway. The lines above name what was still busy;" \
            "treat e2e failures in this run as suspect until it is."
    fi
}
