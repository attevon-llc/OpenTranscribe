"""Fixtures for the mock LLM provider (``scripts/test/mock-llm-server.py``).

Why a real server rather than patching ``LLMService``: a monkeypatched client
proves the test's own mock behaves, not that the app does. Pointing the real
``custom`` provider at a real HTTP server exercises the genuine path — payload
construction, SSE parsing, citation assembly, redaction masking, usage
recording and error frames — while only token generation is canned, which is
the one part that needs a GPU or an API key.

Two ways to get a server, tried in order:

1. The ``mock-llm`` container from ``deploy/compose/dev/docker-compose.mock-llm.yml``
   (``./opentr.sh start dev --with-mock-llm``). Preferred, because the BACKEND
   can reach it too — required for anything that drives the app over HTTP.
2. A subprocess on a free port, started per session. Enough for tests that call
   the server directly, and keeps the suite runnable with no stack at all.

Tests needing the backend to reach it must use :func:`mock_llm_base_url_for_backend`,
which skips when only the subprocess is available: ``localhost`` inside the
backend container is the container, not the host.

Scenario models (see the server for details):

======================  =======================================================
``mock-gpt``            normal reply with ``[1]``/``[2]`` citations and markdown
``mock-echo``           echoes the prompt it received — assert what the app SENT
``mock-empty``          completes with no content
``mock-error``          HTTP 500 before any token
``mock-slow``           stalls past the first-token watchdog
``mock-reasoning``      streams ``delta.reasoning_content`` before the answer
``mock-summary-json``   constant, schema-valid BLUF summary (summarization task)
``mock-topics-json``    constant tag/collection suggestion (topic extraction)
``mock-speakers-json``  constant speaker predictions (speaker identification)
======================  =======================================================

The three ``*-json`` scenarios echo the SHA-256 of the request's system message in
``mock_system_sha256``, and every request is recorded at ``GET <server root>/_mock/requests``
(``POST .../_mock/requests/clear`` empties it), so a test can count calls and read each prompt without patching code.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
import requests
from filelock import FileLock

from tests.fixtures.net import free_port
from tests.fixtures.net import tcp_reachable

# HOST port the container is published on (the test process probes this). A --fresh stack
# offsets it; the harness reports the resolved value as OT_RESOLVED_MOCK_LLM_PORT.
HOST_PORT = int(
    os.environ.get("OT_RESOLVED_MOCK_LLM_PORT") or os.environ.get("MOCK_LLM_PORT", "5199")
)
# Port the server listens on INSIDE the compose network. The backend container reaches the mock
# at <hostname>:<this>, whatever the host mapping is, so it must NOT follow the host offset.
CONTAINER_PORT = 5199
CONTAINER_HOSTNAME = "mock-llm"
SERVER = Path(__file__).resolve().parents[3] / "scripts" / "test" / "mock-llm-server.py"


def _serving_http(port: int, timeout: float = 1.0) -> bool:
    """A real HTTP round-trip, not just an open socket.

    ⚠️ TCP-reachable is NOT serving, and for a CONTAINER the difference is the whole bug.
    Docker publishes (binds) the port the instant the container is created, so
    ``_reachable`` succeeds while the Python server inside is still importing. Requests in
    that window get ``ConnectionResetError(104, 'Connection reset by peer')`` or a truncated
    stream — which surfaces as "expected token-by-token streaming, not one dump: assert 5 >
    10" and "assert '<channel|>' in ''", i.e. three failures that read like real LLM-parsing
    defects and are nothing of the kind. Observed exactly that in a full gate run whose
    overlay step had just created the mock-llm container; the same three tests pass in
    isolation and in any run where the container has been up a while.

    ``/v1/models`` is the mock's own model-discovery endpoint (mock-llm-server.py's do_GET),
    so a 200 with a JSON body proves the handler is actually running.
    """
    import json as _json
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(  # fixed loopback URL
            f"http://127.0.0.1:{port}/v1/models", timeout=timeout
        ) as resp:
            if resp.status != 200:
                return False
            return isinstance(_json.loads(resp.read() or b"{}"), dict)
    except (urllib.error.URLError, OSError, ValueError):
        return False


def mock_llm_serving() -> bool:
    """True when the mock LLM container answers on its published host port."""
    return _serving_http(HOST_PORT)


def _wait_until_serving(port: int, deadline_s: float = 30.0) -> bool:
    """Poll until the server ANSWERS, not merely until the port is bound.

    30 s rather than 10 s: the 10 s budget was sized for a subprocess (which binds when it is
    already importable), not for a container start.
    """
    end = time.monotonic() + deadline_s
    while time.monotonic() < end:
        if _serving_http(port):
            return True
        time.sleep(0.2)
    return False


@pytest.fixture(scope="session")
def mock_llm_url() -> Iterator[str]:
    """Base URL of a running mock LLM, reachable from the TEST process.

    Starts a subprocess this session OWNS. Never skips, never depends on a container.

    ⚠️ THIS USED TO REUSE THE COMPOSE CONTAINER AND THAT IS WHY IT IS NOT DOING SO ANY MORE.

    The container is a shared, externally-managed process whose lifetime this session does
    not control, and a session-scoped fixture resolves its URL ONCE. Anything that recreates
    or stops ``opentranscribe-mock-llm`` mid-session — an overlay bring-up, a stack recreate,
    another run's teardown — leaves every later request hitting a dead port, and the failures
    surface inside the tests as ``ConnectionRefused``/``ConnectionReset`` or truncated
    streams. Those read exactly like real LLM-parsing defects: "expected token-by-token
    streaming, not one dump: assert 5 > 10", "assert '<channel|>' in ''".

    Measured across three full gate runs on an unchanged tree: 3 such failures, then 8, then
    a different set — while the very same tests passed in isolation and in a 13,019-test run
    of the identical command. The gate's own log showed the container up from setup to
    teardown, so "it was down" was never the whole story and chasing the exact window was
    costing more than owning the process.

    A stdlib ``http.server`` on a free port costs milliseconds, is immune to every one of
    those interactions, and satisfies this fixture's actual contract — *a mock LLM the TEST
    process can reach*. Set ``OT_MOCK_LLM_USE_CONTAINER=1`` to opt back into the shared
    container (it must still answer ``/v1/models`` before it is accepted).

    ``mock_llm_base_url_for_backend`` is unaffected and still requires the container: the
    BACKEND cannot reach a host subprocess, which is the whole reason these are two fixtures.
    """
    if os.environ.get("OT_MOCK_LLM_USE_CONTAINER") == "1":
        if not _wait_until_serving(HOST_PORT, deadline_s=30.0):
            pytest.fail(
                f"OT_MOCK_LLM_USE_CONTAINER=1 but nothing is answering GET /v1/models on "
                f"127.0.0.1:{HOST_PORT}. Start it with "
                f"'./opentr.sh start dev --with-mock-llm', or unset the variable to use the "
                f"session-owned subprocess."
            )
        yield f"http://127.0.0.1:{HOST_PORT}/v1"
        return

    port = free_port()
    proc = subprocess.Popen(  # fixed argv, no shell
        [sys.executable, str(SERVER), "--port", str(port), "--exit-with-parent", str(os.getpid())],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        if not _wait_until_serving(port):
            proc.kill()
            pytest.fail(f"mock LLM did not start on port {port}")
        yield f"http://127.0.0.1:{port}/v1"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture(scope="session")
def mock_llm_base_url_for_backend() -> str:
    """Base URL the BACKEND CONTAINER can reach, or skip.

    Deliberately not derived from :func:`mock_llm_url`: a subprocess on the host
    is invisible to the backend container, and a test that configured the app
    with a host ``localhost`` URL would fail confusingly rather than skip.
    """
    if not tcp_reachable("127.0.0.1", HOST_PORT):
        pytest.skip(
            "mock LLM container not running — start with './opentr.sh start dev --with-mock-llm'"
        )
    return f"http://{CONTAINER_HOSTNAME}:{CONTAINER_PORT}/v1"


@pytest.fixture
def mock_llm_completion(mock_llm_url: str):
    """Call the mock directly. Returns the parsed JSON response.

    Handy for asserting scenario behaviour without going through the app.
    """

    def _call(prompt: str, model: str = "mock-gpt", stream: bool = False) -> dict:
        response = requests.post(
            f"{mock_llm_url}/chat/completions",
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": stream,
            },
            timeout=60,
        )
        return {"status_code": response.status_code, "body": response.json()}

    return _call


#: Cross-process lock around the account's ACTIVE LLM configuration. That pointer is one global
#: per user, so two xdist workers that each activate a mock scenario overwrite each other: the
#: later one captures the earlier one's mock as its "prior" active config and restores to it
#: (or to a config the other worker has already deleted), and every upload's automatic
#: summary/topic task in the meantime runs against a scenario meant for another test.
ACTIVE_LLM_CONFIG_LOCK = Path(tempfile.gettempdir()) / "ot-e2e-active-llm-config.lock"

#: Longest a test waits for another worker's activation to be undone. A mock-backed
#: summary/speaker test holds it for up to its own result timeout (180 s).
ACTIVE_LLM_CONFIG_LOCK_TIMEOUT_S = 1800


@pytest.fixture
def register_mock_llm_provider(mock_llm_base_url_for_backend: str):
    """Pytest wrapper around :func:`mock_llm_registrar` (a fixture cannot be called directly)."""
    yield from mock_llm_registrar(mock_llm_base_url_for_backend)


def mock_llm_registrar(mock_llm_base_url_for_backend: str) -> Iterator:
    """Point the app's ``custom`` provider at the mock and make it the ACTIVE configuration.

    Takes an authenticated ``requests.Session`` (a cookie session or one carrying a bearer
    header) so a test can drive the real API surface. Activation is part of registering: the
    summarization, topic and speaker tasks all resolve the user's ACTIVE configuration, so a
    registered-but-inactive provider would leave them on whatever was active before.

    Everything is undone afterwards, pass or fail: the configurations are deleted and the one
    that was active before the first registration is made active again. The suite must never
    persist changes to dev data, and the active pointer is dev data.

    The first registration takes ``ACTIVE_LLM_CONFIG_LOCK`` and teardown releases it after the
    restore, so tests that flip the shared pointer run one at a time across xdist workers.
    """
    created: list[tuple] = []
    prior_active: list[str | None] = []
    lock = FileLock(str(ACTIVE_LLM_CONFIG_LOCK), timeout=ACTIVE_LLM_CONFIG_LOCK_TIMEOUT_S)

    def _register(session, api_base: str, model: str = "mock-gpt", name: str = "Mock LLM (test)"):
        if not lock.is_locked:
            lock.acquire()
        headers = {"X-CSRF-Token": session.cookies.get("csrf_token")}
        if not prior_active:
            status = session.get(f"{api_base}/llm-settings/status", headers=headers, timeout=30)
            status.raise_for_status()
            active = status.json().get("active_configuration")
            prior_active.append(active["uuid"] if active else None)
        response = session.post(
            f"{api_base}/llm-settings",
            json={
                # Names are unique per user, so a fixed one would 409 against the leftovers of
                # any run that died before its teardown.
                "name": f"{name} {uuid.uuid4().hex[:8]}",
                "provider": "custom",
                "model_name": model,
                "base_url": mock_llm_base_url_for_backend,
                "api_key": "mock-key-not-secret",
            },
            headers=headers,
            timeout=30,
        )
        response.raise_for_status()
        config = response.json()
        created.append((session, api_base, config["uuid"], headers))
        activate = session.post(
            f"{api_base}/llm-settings/set-active",
            json={"configuration_id": config["uuid"]},
            headers=headers,
            timeout=30,
        )
        activate.raise_for_status()
        return config

    try:
        yield _register
    finally:
        # Cleanup must never fail an otherwise-passing test.
        for session, api_base, config_uuid, headers in created:
            with contextlib.suppress(Exception):
                session.delete(
                    f"{api_base}/llm-settings/config/{config_uuid}", headers=headers, timeout=30
                )
        if created and prior_active and prior_active[0]:
            session, api_base, _uuid, headers = created[0]
            with contextlib.suppress(Exception):
                session.post(
                    f"{api_base}/llm-settings/set-active",
                    json={"configuration_id": prior_active[0]},
                    headers=headers,
                    timeout=30,
                )
        if lock.is_locked:
            lock.release()
