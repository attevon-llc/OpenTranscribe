"""Live-stack smoke check for `--gpu-scale` dev deployments (issue #590).

Converts ``scripts/test/gpu-scale-smoke.sh`` (full-test-matrix.md Stage 2 Cycle 2B) into a
real pytest test with falsifiable assertions -- the bash version had zero test
coverage of its own logic, and three real bugs (inline-.env-comment corruption,
an ARG_MAX crash, and a stale worker-hostname assumption) sat undetected in it for a
long time (see the script's own git history / issue #590's body for the full account).

WHAT THIS CHECKS AND WHY IT IS NOT "N WORKERS REGISTERED"
-----------------------------------------------------------
``deploy/compose/docker-compose.gpu-scale.yml`` runs exactly ONE celery process, ``gpu-scaled@%h``,
with ``--pool=threads --concurrency=$GPU_SCALE_WORKERS``. Flower's ``/api/workers``
never shows N processes -- it shows one worker whose pool max-concurrency equals
``GPU_SCALE_WORKERS``. This checks the concurrency value on that one process, plus the
optional default worker (``gpu-transcription@%h``, NOT ``celery@%h`` -- that stale
assumption made the bash version's dual-GPU check fail unconditionally, even against a
correctly running deployment) when ``GPU_SCALE_DEFAULT_WORKER=1``.

Flower's ``/api/workers`` is a one-shot startup snapshot (issue #609), not a live
roster, so every read here passes ``?refresh=1`` and retries -- see
``backend/tests/unit/tooling/test_flower_worker_discovery.py`` for the mechanism.

The operator-facing CLI (``scripts/test/gpu-scale-smoke.sh``, still wired into
``scripts/test/test-matrix.sh`` Stage 2b) is UNCHANGED by this file. This test exists so the
same live-stack checks also run under pytest with real assertions.

Marked ``slow`` in addition to ``gpu``/``integration``: the concurrent-upload leg drives
a real transcription pipeline and can take several minutes.

Run:
    cd backend && PYTHONPATH=. pytest -m gpu tests/integration/test_gpu_scale_smoke_live.py -v
"""

from __future__ import annotations

import os
import time

import pytest
import requests
from dotenv import dotenv_values

from tests.fixtures.compose_project import compose_service_containers
from tests.fixtures.compose_project import default_worker_running

# ⚠️ `multi_gpu` goes on the TESTS THAT NEED THE TOPOLOGY, not on the module.
#
# Two of the three tests here need a running celery-worker-gpu-scaled (`--gpu-scale`), and
# without it they SKIP — a skip being the one outcome that looks like a pass, and 2 of the
# integration phase's 15. The gate deselects the marker when that topology is absent and
# selects it back in when it is present, so nothing is hidden.
#
# But `test_default_worker_is_registered_in_dual_gpu_mode` asserts the DEFAULT worker
# (`gpu-transcription@%h`, plain docker-compose.yml) is registered — it runs and PASSES on an
# ordinary single-GPU deployment. A module-level mark deselected it too, which measured as a
# 165s -> 14s "speedup" that was really one passing test being dropped. Marking per-test keeps
# it, and the marker means what it says.
pytestmark = [pytest.mark.integration, pytest.mark.gpu, pytest.mark.slow]

_REPO_ROOT = os.path.join(os.path.dirname(__file__), "..", "..", "..")
_REPO_ROOT_ENV = os.path.join(_REPO_ROOT, ".env")


def _repo_env_value(key: str, default: str) -> str:
    """Read a value out of the repo-root .env via python-dotenv (issue #590) --
    never a hand-rolled grep/cut."""
    if os.environ.get(key):
        return os.environ[key]
    if os.path.isfile(_REPO_ROOT_ENV):
        value = dotenv_values(_REPO_ROOT_ENV).get(key)
        if value:
            return str(value)
    return default


GPU_SCALE_WORKERS = int(_repo_env_value("GPU_SCALE_WORKERS", "4"))
# Ports come from the environment the gate exports (run-integration-tests.sh -> st_target: the
# OBSERVED ports of the resolved stack). Unresolved reads as port 0, which nothing listens on, so
# the Flower/backend probes below skip with their "not reachable" reason instead of silently
# targeting the stock stack's 5175/5174.
FLOWER_PORT = _repo_env_value("FLOWER_PORT", "0")
FLOWER_URL_PREFIX = _repo_env_value("FLOWER_URL_PREFIX", "flower")
FLOWER_USER = _repo_env_value("FLOWER_USER", "admin")
FLOWER_PASSWORD = _repo_env_value("FLOWER_PASSWORD", "flower")
FLOWER_BASE = f"http://127.0.0.1:{FLOWER_PORT}/{FLOWER_URL_PREFIX}"
FLOWER_MAX_ENTRY_AGE = float(os.environ.get("FLOWER_MAX_ENTRY_AGE", "120"))
FLOWER_REFRESH_ATTEMPTS = int(os.environ.get("FLOWER_REFRESH_ATTEMPTS", "6"))
FLOWER_REFRESH_INTERVAL = float(os.environ.get("FLOWER_REFRESH_INTERVAL", "10"))

BACKEND_PORT = _repo_env_value("BACKEND_PORT", "0")
BASE_URL = f"http://localhost:{BACKEND_PORT}/api"


def _flower_workers_refreshed(wanted_prefixes: tuple[str, ...] = ("gpu-scaled@",)) -> dict | None:
    """Fetch /api/workers?refresh=1, retrying because a refresh landing while the
    boot-time inspect is still in flight de-duplicates onto that stale task, and a
    threads-pool GPU worker mid preload/mid-transcription can hold the GIL long
    enough to miss even a widened reply deadline.

    Returns as soon as EVERY prefix in ``wanted_prefixes`` has a registered worker,
    so a stack that cannot have a ``gpu-scaled@`` worker does not wait for one
    (an empty tuple accepts the first OK reply)."""
    for _ in range(FLOWER_REFRESH_ATTEMPTS):
        try:
            resp = requests.get(
                f"{FLOWER_BASE}/api/workers",
                params={"refresh": 1},
                auth=(FLOWER_USER, FLOWER_PASSWORD),
                timeout=40,
            )
            if resp.ok:
                data: dict = resp.json()
                if all(any(name.startswith(p) for name in data) for p in wanted_prefixes):
                    return data
        except requests.RequestException:
            pass
        time.sleep(FLOWER_REFRESH_INTERVAL)
    # One last attempt's data (possibly without a gpu-scaled@ entry) beats none,
    # so the failing assertion can name what WAS registered.
    try:
        resp = requests.get(
            f"{FLOWER_BASE}/api/workers",
            params={"refresh": 1},
            auth=(FLOWER_USER, FLOWER_PASSWORD),
            timeout=40,
        )
        last_data: dict | None = resp.json() if resp.ok else None
        return last_data
    except requests.RequestException:
        return None


def _worker_pool_concurrency_and_freshness(
    data: dict, prefix: str
) -> tuple[int | None, bool | None]:
    """Mirrors gpu-scale-smoke.sh's IFS='|' parser (also unit-tested in isolation by
    test_gpu_scale_smoke_worker_parsing.py against the SHELL script's own snippet) --
    this is the equivalent real assertion, exercised via a real HTTP call instead."""
    now = time.time()
    for name, info in data.items():
        if not name.startswith(prefix):
            continue
        stats = info.get("stats", {}) if isinstance(info, dict) else {}
        pool = stats.get("pool", {}) if isinstance(stats, dict) else {}
        age = now - float(info.get("timestamp", 0) or 0)
        fresh = age <= FLOWER_MAX_ENTRY_AGE
        concurrency = pool.get("max-concurrency")
        if concurrency in (None, ""):
            return None, fresh
        # `data` is untyped JSON (dict[Any, Any]); the `in (None, "")` check above already
        # rules out both non-int-convertible cases at runtime, so int() here is safe --
        # mypy just can't narrow a dict[Any, Any].get() result through a tuple-membership test.
        return int(concurrency), fresh
    return None, None


def _flower_port_open() -> bool:
    """TCP probe, same shape as root conftest's `_service_reachable` -- a plain
    connect/close, no HTTP round trip and no broad except to mask a real failure."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(3)
        return sock.connect_ex(("127.0.0.1", int(FLOWER_PORT))) == 0


def _gpu_scaled_container_running() -> bool:
    """Whether this deployment was actually started with `--gpu-scale` -- Flower
    itself is part of the base stack and stays reachable regardless, so a
    Flower-reachability check alone cannot tell a single-GPU dev deployment (this
    project's usual host config, one GPU reserved for it) from a dual-GPU one.
    Without this, the gpu-scaled-worker assertions below fail unconditionally on
    any single-GPU host instead of skipping -- exactly the "auto-skip the
    multi-GPU portion" case the dev test runner already handles for --gpu-scale
    the overlay itself.

    Scoped to the project under test -- a bare `--filter name=` would also match a
    concurrently-running `--fresh` deployment's scaled worker, so this would report
    "--gpu-scale is up" about somebody else's stack. See `tests/fixtures/compose_project.py`."""
    return bool(compose_service_containers("celery-worker-gpu-scaled"))


@pytest.fixture(scope="module")
def flower_workers() -> dict:
    if not _flower_port_open():
        pytest.skip(f"Flower not reachable at {FLOWER_BASE} -- is --gpu-scale up?")

    wanted = (
        ("gpu-scaled@", "gpu-transcription@")
        if _gpu_scaled_container_running()
        else ("gpu-transcription@",)
    )
    data = _flower_workers_refreshed(wanted)
    if not data:
        pytest.skip(f"Flower returned no worker data at {FLOWER_BASE}")
        raise AssertionError("unreachable")  # pytest.skip is NoReturn at runtime
    return data


@pytest.mark.multi_gpu  # needs a running celery-worker-gpu-scaled
def test_gpu_scaled_worker_is_registered_with_expected_concurrency(flower_workers: dict) -> None:
    if not _gpu_scaled_container_running():
        pytest.skip(
            "no running celery-worker-gpu-scaled container -- this deployment is not --gpu-scale"
        )
    concurrency, fresh = _worker_pool_concurrency_and_freshness(flower_workers, "gpu-scaled@")

    assert concurrency is not None or fresh is not None, (
        f"no gpu-scaled@* worker registered in Flower. Known workers: "
        f"{sorted(flower_workers) or '(none)'}. Cross-check with "
        "`./opentr.sh shell celery-worker -> celery -A app.core.celery inspect ping`."
    )
    assert fresh, (
        "gpu-scaled@* worker's Flower entry is stale "
        f"(older than {FLOWER_MAX_ENTRY_AGE}s) -- not proof the worker is alive now (issue #609)"
    )
    assert concurrency is not None, (
        "gpu-scaled@* is registered but reported no stats -- its inspect broadcast timed out"
    )
    assert concurrency == GPU_SCALE_WORKERS, (
        f"gpu-scaled worker pool concurrency is {concurrency}, "
        f"expected GPU_SCALE_WORKERS={GPU_SCALE_WORKERS}"
    )


def test_default_worker_is_registered_in_dual_gpu_mode(flower_workers: dict) -> None:
    """The default single-GPU worker's real Celery hostname is `gpu-transcription@%h`
    (docker-compose.yml's celery-worker service) -- it has never been `celery@%h`;
    that stale assumption made the bash script's version of this check fail
    unconditionally, even against a correctly running deployment.

    Dual-GPU mode is read from the deployment (a running ``celery-worker`` container in
    the project under test), not from this process's env: the stack's
    ``--gpu-scale-default-worker`` flag overrides ``.env``."""
    if not default_worker_running():
        pytest.skip("no default celery-worker container in this deployment (single-GPU mode)")
    concurrency, fresh = _worker_pool_concurrency_and_freshness(
        flower_workers, "gpu-transcription@"
    )

    assert concurrency is not None or fresh is not None, (
        "default celery-worker container is running (dual-GPU mode) but no gpu-transcription@* "
        "default worker is registered"
    )
    assert fresh, (
        "default celery-worker container is running (dual-GPU mode) but the gpu-transcription@* entry "
        f"in Flower is stale (older than {FLOWER_MAX_ENTRY_AGE}s, issue #609)"
    )


@pytest.fixture
def admin_token() -> str:
    resp = requests.post(
        f"{BASE_URL}/auth/login",
        data={"username": "admin@example.com", "password": "password"},
        timeout=15,
    )
    if not resp.ok:
        pytest.skip(f"could not authenticate against {BASE_URL} -- is the dev stack up?")
    token: str = resp.json()["access_token"]
    return token


@pytest.mark.multi_gpu  # needs a running celery-worker-gpu-scaled
def test_concurrent_uploads_reach_completed_with_no_gpu_oom(admin_token: str) -> None:
    """Drives real concurrency: N uploads dispatched together must all reach
    `completed`, and the GPU worker's logs must show no CUDA OOM during the run.

    Not `e2e/fixtures/sample_audio.wav` -- that fixture is a deliberately silent
    440 Hz sine tone built for UI/upload-flow tests that never touch ASR; fed through
    the real pipeline it produces zero segments and lands in status=error, never
    completed.
    """
    import shutil
    import subprocess

    if shutil.which("docker") is None:
        pytest.skip("docker not available -- cannot inspect the GPU worker container")

    gpu_container_names = compose_service_containers("celery-worker-gpu-scaled")
    if not gpu_container_names:
        pytest.skip("no running celery-worker-gpu-scaled container")
    gpu_container: str = gpu_container_names[0]

    sample_audio = os.path.join(
        os.path.dirname(__file__), "..", "fixtures", "media", "sample_short.wav"
    )
    if not os.path.isfile(sample_audio):
        pytest.skip(f"no sample audio fixture at {sample_audio}")

    n_uploads = max(GPU_SCALE_WORKERS, 3)
    headers = {"Authorization": f"Bearer {admin_token}"}
    # Trailing "Z" is load-bearing (issue #711): `docker logs --since` parses a
    # timestamp with no offset as the DAEMON's LOCAL time, not UTC. On a host west of
    # UTC (e.g. America/New_York) that silently shifts the cutoff INTO THE FUTURE,
    # so every subsequent `docker logs --since <this>` returns nothing and the OOM
    # grep below always reports 0 hits -- passing on a host it never actually
    # checked. Measured live: an unmarked UTC string here produced an empty log
    # window even though the container had just written matching lines.
    start_time = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    file_uuids: list[str] = []
    try:
        for i in range(n_uploads):
            with open(sample_audio, "rb") as fh:
                resp = requests.post(
                    f"{BASE_URL}/files",
                    headers=headers,
                    files={"file": (f"gpu-scale-smoke-{i}-{os.getpid()}.wav", fh, "audio/wav")},
                    data={"title": f"gpu-scale-smoke-{i}-{os.getpid()}"},
                    timeout=60,
                )
            assert resp.ok, f"upload {i} was rejected: {resp.status_code} {resp.text[:200]}"
            file_uuids.append(resp.json()["uuid"])

        assert len(file_uuids) == n_uploads, (
            f"only {len(file_uuids)} of {n_uploads} uploads were accepted"
        )

        deadline = time.time() + 900
        completed: set[str] = set()
        while time.time() < deadline:
            for uuid in file_uuids:
                if uuid in completed:
                    continue
                resp = requests.get(f"{BASE_URL}/files/{uuid}", headers=headers, timeout=15)
                if resp.ok and resp.json().get("status") == "completed":
                    completed.add(uuid)
            if len(completed) == len(file_uuids):
                break
            time.sleep(10)

        assert len(completed) == len(file_uuids), (
            f"{len(completed)} of {len(file_uuids)} concurrent uploads reached "
            "completed within 15 min"
        )

        logs = subprocess.run(
            ["docker", "logs", gpu_container, "--since", start_time],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        ).stdout.lower()
        oom_hits = logs.count("cuda out of memory") + logs.count("cuda error: out of memory")
        assert oom_hits == 0, (
            f"{oom_hits} CUDA OOM occurrence(s) in {gpu_container} logs during the "
            "concurrent-upload run"
        )
    finally:
        for uuid in file_uuids:
            requests.delete(f"{BASE_URL}/files/{uuid}", headers=headers, timeout=15)
