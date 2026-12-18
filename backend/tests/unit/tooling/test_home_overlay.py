"""The home layout keeps every queue staffed and loses nothing its merged workers had (FP-2).

``deploy/compose/docker-compose.home.yml`` is the mode overlay of the ``tiny`` and ``small``
footprints (plan 05, "Design"). It keeps four of the seven worker services and beat under their
own names, gives two of them the queues of the services it turns off (``deploy.replicas: 0``)
and adds no service. ``celery-embedding-worker`` is NOT merged: its one process is what
serialises index writes per file (inventory/footprints.md, "Embedding").

Each check reads ``docker compose config`` of a home chain of ``test_compose_config_golden``,
the configuration Compose would run, so the merge rules are Compose's own: ``command`` is
replaced, ``environment`` merges by name, ``volumes`` and ``secrets`` merge by ``target``
(https://docs.docker.com/reference/compose-file/merge/), and ``deploy.replicas`` is the number
of containers a service runs (https://docs.docker.com/reference/compose-file/deploy/). No
``--profile`` is passed, so a profile-gated service is absent as it is on ``up``.

- **Queue coverage:** the ``-Q`` lists of the worker services that run, together, are
  ``CeleryQueues.ALL`` with each queue once (lite: ``gpu`` is unstaffed, as in the queue map).
- **Union:** each kept service has every mount, secret and environment name of each service it
  absorbs, as that service resolves in the same chain without the overlay.
- **Shape:** a kept service's command differs from today's only in ``-Q`` and ``--concurrency``.

The plants copy the compose tree, break the overlay and prove each check reports it.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.core.queues import CeleryQueues
from tests.fixtures.compose_tree import copy_compose_files
from tests.unit.tooling.test_compose_config_golden import _REQUIRED_VARIABLE
from tests.unit.tooling.test_compose_config_golden import CHAINS
from tests.unit.tooling.test_compose_config_golden import compose_files

REPO_ROOT = Path(__file__).resolve().parents[4]
OVERLAY = "deploy/compose/docker-compose.home.yml"
HOME = "home"
HOME_CHAINS = {name: chain for name, chain in CHAINS.items() if chain[-1] == HOME}
PROMETHEUS = REPO_ROOT / "deploy" / "monitoring" / "prometheus" / "prometheus.yml"

#: The layout of inventory/footprints.md, "The home table": four workers, each absorbed
#: service under the worker that takes its queues.
KEPT_WORKERS = {
    "celery-worker",
    "celery-cpu-worker",
    "celery-download-worker",
    "celery-embedding-worker",
}
ABSORBED = {
    "celery-nlp-worker": "celery-cpu-worker",
    "celery-redaction": "celery-cpu-worker",
    "celery-cloud-asr-worker": "celery-download-worker",
}

# The Docker CLI is not in the gate's test image; the host venv and CI run this.
pytestmark = pytest.mark.host_venv_only


def _queue_map():
    path = REPO_ROOT / "scripts" / "build" / "generate-queue-map.py"
    spec = importlib.util.spec_from_file_location("_queue_map_for_home", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


#: Queues a layout may leave unconsumed, with the queue map's reason (lite runs no GPU worker).
UNSTAFFED = {queue for layout, queue in _queue_map().UNSTAFFED if layout == "lite"}


def config(root: Path, chain: tuple[str, ...]) -> dict[str, Any]:
    """The resolved ``docker compose config`` of ``chain`` in the tree at ``root``."""
    files = compose_files(root)
    command = ["docker", "compose", "-p", "golden", "--env-file", os.devnull]
    for name in chain:
        command += ["-f", files[name]]
    command += ["config", "--no-env-resolution", "--format", "json"]
    environment = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/")}
    for relative in files.values():
        for variable in _REQUIRED_VARIABLE.findall((root / relative).read_text(encoding="utf-8")):
            environment[variable] = f"golden-{variable}"
    done = subprocess.run(
        command, cwd=root, env=environment, capture_output=True, text=True, timeout=120, check=False
    )
    assert done.returncode == 0, f"{' '.join(command)}\n{done.stderr}"
    resolved: dict[str, Any] = json.loads(done.stdout)
    return resolved


def replicas(service: dict[str, Any]) -> int:
    deploy = (service.get("deploy") or {}).get("replicas")
    if deploy is not None:
        return int(deploy)
    return int(service["scale"]) if service.get("scale") is not None else 1


def _argv(service: dict[str, Any]) -> list[str]:
    command = service.get("command") or []
    return list(command) if isinstance(command, list) else shlex.split(str(command))


def queues(service: dict[str, Any]) -> list[str]:
    """The ``-Q`` list of a Celery worker command, or ``[]``."""
    argv = _argv(service)
    if "worker" not in argv or "-Q" not in argv:
        return []
    return argv[argv.index("-Q") + 1].split(",")


def running_workers(resolved: dict[str, Any]) -> dict[str, list[str]]:
    """``service -> queues`` for every worker service that starts at least one container."""
    return {
        name: queues(service)
        for name, service in resolved["services"].items()
        if queues(service) and replicas(service) > 0
    }


def queue_problems(resolved: dict[str, Any], declared: list[str], lite: bool) -> list[str]:
    """Queues consumed by no running service or by more than one, and queues nobody declared."""
    consumers: dict[str, list[str]] = {}
    for name, names in running_workers(resolved).items():
        for queue in names:
            consumers.setdefault(queue, []).append(name)
    problems = [
        f"queue {queue!r}: consumed by {consumers.get(queue, [])}"
        for queue in declared
        if len(consumers.get(queue, [])) != 1
        and not (lite and queue in UNSTAFFED and not consumers.get(queue))
    ]
    problems += [
        f"queue {queue!r} is not in CeleryQueues.ALL" for queue in consumers.keys() - set(declared)
    ]
    return problems


def absorbed(before: dict[str, Any], after: dict[str, Any]) -> dict[str, str]:
    """``absorbed service -> kept service``: a worker the overlay turned off, and the running
    worker whose queues now include all of its queues."""
    running_before = running_workers(before)
    running_after = running_workers(after)
    found: dict[str, str] = {}
    for name, names in running_before.items():
        if name in running_after:
            continue
        takers = [kept for kept, have in running_after.items() if set(names) <= set(have)]
        found[name] = takers[0] if len(takers) == 1 else f"<{len(takers)} takers>"
    return found


def _mounts(service: dict[str, Any]) -> set[str]:
    return {
        f"{volume.get('source', '')}:{volume['target']}" for volume in service.get("volumes", [])
    }


def _secrets(service: dict[str, Any]) -> set[str]:
    return {secret["source"] for secret in service.get("secrets", [])}


def _environment(service: dict[str, Any]) -> set[str]:
    return set(service.get("environment") or {})


def union_problems(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """What an absorbed service had (without the overlay) that its kept service lacks (with it)."""
    problems = []
    for gone, kept in sorted(absorbed(before, after).items()):
        if kept not in after["services"]:
            problems.append(f"{gone}: no single running worker takes its queues ({kept})")
            continue
        had, has = before["services"][gone], after["services"][kept]
        for kind, read in (("mount", _mounts), ("secret", _secrets), ("environment", _environment)):
            problems += [
                f"{kept} lacks {kind} {item!r} of {gone}" for item in sorted(read(had) - read(has))
            ]
    return problems


def _without_overlay(chain: tuple[str, ...]) -> tuple[str, ...]:
    return chain[:-1]


@pytest.fixture(scope="module")
def resolved_chains() -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    """``home chain -> (config without the overlay, config with it)``."""
    return {
        name: (config(REPO_ROOT, _without_overlay(chain)), config(REPO_ROOT, chain))
        for name, chain in HOME_CHAINS.items()
    }


def test_the_matrix_has_the_five_home_chains_of_the_plan() -> None:
    assert sorted(HOME_CHAINS) == [
        "dev-home",
        "prod-backup-home",
        "prod-gpu-home",
        "prod-home",
        "prod-lite-home",
    ]


@pytest.mark.parametrize("name", sorted(HOME_CHAINS))
def test_every_queue_has_exactly_one_running_consumer(name: str, resolved_chains) -> None:
    _, after = resolved_chains[name]
    assert queue_problems(after, list(CeleryQueues.ALL), "lite" in HOME_CHAINS[name]) == []


@pytest.mark.parametrize("name", sorted(HOME_CHAINS))
def test_four_workers_run_and_three_are_absorbed(name: str, resolved_chains) -> None:
    before, after = resolved_chains[name]
    expected = KEPT_WORKERS - ({"celery-worker"} if "lite" in HOME_CHAINS[name] else set())
    assert set(running_workers(after)) == expected
    assert absorbed(before, after) == ABSORBED


@pytest.mark.parametrize("name", sorted(HOME_CHAINS))
def test_each_kept_worker_has_what_its_absorbed_services_had(name: str, resolved_chains) -> None:
    before, after = resolved_chains[name]
    assert union_problems(before, after) == []


@pytest.mark.parametrize("name", sorted(HOME_CHAINS))
def test_a_kept_command_changes_only_its_queues_and_concurrency(name: str, resolved_chains) -> None:
    before, after = resolved_chains[name]

    def shape(service: dict[str, Any]) -> list[str]:
        argv = _argv(service)
        argv[argv.index("-Q") + 1] = "<queues>"
        return [re.sub(r"^--concurrency=.*", "--concurrency=<n>", arg) for arg in argv]

    for kept in sorted(set(ABSORBED.values())):
        assert shape(after["services"][kept]) == shape(before["services"][kept]), kept
    assert _argv(after["services"]["celery-embedding-worker"]) == _argv(
        before["services"]["celery-embedding-worker"]
    )


def test_the_overlay_adds_no_service_and_scales_no_kept_worker() -> None:
    overlay = yaml.safe_load((REPO_ROOT / OVERLAY).read_text(encoding="utf-8"))["services"]
    base = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert set(overlay) <= set(base["services"])
    scaled = {
        name for name, service in overlay.items() if "replicas" in (service.get("deploy") or {})
    }
    assert scaled == set(ABSORBED) | {"flower", "docs"}


def test_the_worker_scrape_job_names_no_service_the_home_layout_turns_off() -> None:
    """A static target for an absorbed service would be ``up == 0`` forever and fire
    ``WorkerMetricsTargetDown``; DNS discovery finds only the containers that run."""
    jobs = {
        job["job_name"]: job for job in yaml.safe_load(PROMETHEUS.read_text())["scrape_configs"]
    }
    workers = jobs["opentranscribe-workers"]
    assert "static_configs" not in workers
    (discovery,) = workers["dns_sd_configs"]
    assert (discovery["type"], discovery["port"]) == ("A", 9808)
    base = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    every_worker = {
        name
        for name, service in base["services"].items()
        if queues(service) and not service.get("profiles")
    }
    assert set(discovery["names"]) == every_worker


def _planted(tmp_path: Path, old: str, new: str) -> tuple[dict[str, Any], dict[str, Any]]:
    copy_compose_files(REPO_ROOT, tmp_path)
    overlay = tmp_path / OVERLAY
    text = overlay.read_text(encoding="utf-8")
    assert old in text, f"the plant needs {old!r} in the overlay"
    overlay.write_text(text.replace(old, new, 1), encoding="utf-8")
    chain = HOME_CHAINS["prod-home"]
    return config(tmp_path, _without_overlay(chain)), config(tmp_path, chain)


def test_a_queue_dropped_from_the_overlay_is_reported(tmp_path: Path) -> None:
    _, after = _planted(tmp_path, ",nlp,", ",")
    assert queue_problems(after, list(CeleryQueues.ALL), lite=False) == [
        "queue 'nlp': consumed by []"
    ]


def test_a_mount_dropped_from_the_overlay_is_reported(tmp_path: Path) -> None:
    before, after = _planted(tmp_path, "- pipeline_scratch:/scratch/opentranscribe", "[]")
    assert union_problems(before, after) == [
        "celery-download-worker lacks mount 'pipeline_scratch:/scratch/opentranscribe' "
        "of celery-cloud-asr-worker"
    ]
