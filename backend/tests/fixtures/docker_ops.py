"""One budget for starting a throwaway container, in one place.

``backend/tests/CLAUDE.md`` states the rule this module exists to make enforceable:

    Rules that follow: give the constant a **name**, put the **measurement** beside it,
    and never copy a budget into a fifth file.

It was being broken. ``docker run alpine`` at 60 s had already been raised to
``_DOCKER_OP_TIMEOUT = 120`` **plus one retry** in
``tests/unit/tooling/test_opentr_stop_container_scoping.py`` — but that constant was private to
that module, so the two throwaway-Redis fixtures each carried their own hardcoded
``timeout=30``, less than half the value the same host had already been measured to need.

Measured 2026-09-08, on a full ``run-dev-tests.sh --full``: ``docker run -d --rm -p
127.0.0.1:<port>:6379 redis:7-alpine`` **timed out at 30 s**, failing **19 tests** — all 18
of ``test_migration_progress_service`` (one ``xdist_group``, so every one of them died in
fixture setup) plus ``test_backup_tasks``'s real-Redis lock test. The identical command
takes a couple of seconds on an idle host. Nothing was wrong with the code under test; the
gate was the load, exactly as that document warns.

⚠️ **The retry is not belt-and-braces, it is the point.** The failure mode is a daemon that
is momentarily saturated (the gate runs 48 pytest workers, 3 Playwright workers and image
builds against one dockerd). A single long timeout still fails if the daemon is busy at the
one moment you ask; asking again a moment later is what actually recovers. And a timeout
here is a **fixture** failure, which reports as an ERROR against every test in the group —
so one contended second costs an entire module.
"""

from __future__ import annotations

import contextlib
import importlib.util
import subprocess
import time
from pathlib import Path

_COMPOSE_LABELS_PATH = Path(__file__).resolve().parents[3] / "scripts" / "lib" / "compose_labels.py"

#: Label every throwaway container/network a test creates must carry, so a run killed before
#: its teardown leaves something the test-artifact sweep can find and nothing else matches.
TEST_ARTIFACT_LABEL = "ot-test-artifact=1"

#: Budget for a single docker CLI operation that starts or stops a container.
#:
#: 120 s, not because a container takes that long — it takes seconds — but because the
#: gate itself contends the daemon. Same value, and the same reasoning, as the one proven
#: by ``test_opentr_stop_container_scoping.py``; it lives here so there is one of it.
DOCKER_OP_TIMEOUT = 120

#: How many times to attempt the run in total (so: one retry).
DOCKER_RUN_ATTEMPTS = 2

#: Pause between attempts, to let a momentary daemon spike pass.
DOCKER_RETRY_PAUSE_S = 3.0


class DockerOpError(RuntimeError):
    """A docker operation failed or timed out on every attempt.

    Deliberately a distinct type: callers must be able to tell "docker is not available
    here, skip" (checked separately, before calling) from "docker IS here and could not
    do this", which is a real environment problem and must fail loudly rather than skip.
    """


def run_container(
    args: list[str],
    *,
    timeout: int = DOCKER_OP_TIMEOUT,
    attempts: int = DOCKER_RUN_ATTEMPTS,
) -> subprocess.CompletedProcess[str]:
    """Run ``docker <args>``, retrying once on timeout or failure.

    Returns the completed process on success; raises :class:`DockerOpError` with every
    attempt's diagnosis when all attempts fail. The message names the elapsed time and the
    stderr of the last attempt, because "it timed out" without the budget is unactionable.

    A ``run`` is always given :data:`TEST_ARTIFACT_LABEL`: every caller is a test, and the
    label is what lets the test-artifact sweep find a container whose teardown never ran.
    """
    if args and args[0] == "run":
        args = ["run", "--label", TEST_ARTIFACT_LABEL, *args[1:]]
    problems: list[str] = []
    for attempt in range(1, attempts + 1):
        started = time.monotonic()
        try:
            return subprocess.run(
                ["docker", *args],
                check=True,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            problems.append(f"attempt {attempt}: timed out after {timeout}s")
            # The daemon may still be creating the container: free its name for the retry.
            if attempt < attempts and "--name" in args:
                remove_container(args[args.index("--name") + 1], timeout=timeout)
        except subprocess.CalledProcessError as exc:
            elapsed = time.monotonic() - started
            problems.append(
                f"attempt {attempt}: exit {exc.returncode} after {elapsed:.1f}s: "
                f"{(exc.stderr or '').strip()[:300]}"
            )
        if attempt < attempts:
            time.sleep(DOCKER_RETRY_PAUSE_S)

    raise DockerOpError(
        "docker " + " ".join(args[:3]) + " ... failed on every attempt:\n  " + "\n  ".join(problems)
    )


def remove_container(name: str, *, timeout: int = DOCKER_OP_TIMEOUT) -> None:
    """Best-effort ``docker rm -f`` by name, tolerant of the container not existing.

    For teardown that must also cover a ``run_container`` that raised: a client-side timeout
    can still leave the daemon starting the container, and the retry can then fail on the
    name conflict, so only removal by NAME is guaranteed to find it. ``rm -f`` rather than
    ``stop``: a container that was created but never started is not removed by ``--rm``.

    Never raises: this runs in fixture teardown, where masking the test's own failure with
    a cleanup error loses the finding.
    """
    with contextlib.suppress(subprocess.TimeoutExpired):
        subprocess.run(
            ["docker", "rm", "-f", name], capture_output=True, timeout=timeout, check=False
        )


def no_compose_identity(image: str) -> list[str]:
    """``docker run`` flags that stop a container of ``image`` claiming a compose project.

    ``docker compose build`` stamps ``com.docker.compose.project`` and ``service`` on the image,
    and every container started from it inherits them, so a throwaway container running a locally
    built stack image would count as that stack's service for ``verify_isolation`` and
    ``compose-project.sh``, and the artifact sweep would refuse it as "not a test namespace".
    Put the result before the image name. Shared implementation: ``scripts/lib/compose_labels.py``
    (the reason in full: ``scripts/lib/gate-container.sh``, ``gc_build``).

    Raises:
        subprocess.CalledProcessError: the image cannot be inspected; the caller must not run it.
    """
    spec = importlib.util.spec_from_file_location("compose_labels", _COMPOSE_LABELS_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    blanks: list[str] = module.blank_label_args(image)
    return blanks
