"""A namespaced rehearsal scenario owns its project, names and ports; nothing guesses a stock name.

Plan 7.2 (fast pipeline, 2026-12-19): A-tiny, A-small, the older B hops and C run beside the stock
chain, each in its own namespace (`OT_SCENARIO_NS=ot-reltest-<name>`). That is only safe if no
scenario code reaches a container by the literal stock name `opentranscribe-<svc>`: under a
namespace that name is the STOCK chain's container, so a literal would read or change the wrong
stack. `lib/scenario-names.sh` is the one place that knows the stock prefix; containers are found
by compose label (`sc_container`).
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
RELEASE_TESTS = REPO_ROOT / "scripts" / "release-tests"
NAMES = RELEASE_TESTS / "lib" / "scenario-names.sh"
COMPOSE_PATCH = RELEASE_TESTS / "lib" / "compose-patch.sh"
REHEARSE = REPO_ROOT / "scripts" / "release" / "65-rehearse.sh"
#: Every compose file a scenario installs and starts (the stock names and ports come from these).
SCENARIO_COMPOSE = [
    REPO_ROOT / "docker-compose.yml",
    REPO_ROOT / "deploy" / "compose" / "docker-compose.prod.yml",
    REPO_ROOT / "deploy" / "compose" / "docker-compose.lite.yml",
    REPO_ROOT / "deploy" / "compose" / "dev" / "docker-compose.mock-asr.yml",
    REPO_ROOT / "deploy" / "compose" / "dev" / "docker-compose.mock-llm.yml",
]
#: Files allowed to spell a stock container name: the namespace library itself.
ALLOWED = {NAMES}


def _stock_services() -> set[str]:
    """The `<svc>` of every stock `opentranscribe-<svc>` container name the compose files declare."""
    services: set[str] = set()
    for path in SCENARIO_COMPOSE:
        for match in re.finditer(
            r"container_name:\s*(?:\$\{[A-Z_]+:-)?opentranscribe-([a-z0-9-]+)", path.read_text()
        ):
            services.add(match.group(1))
    return services


def _rel(path: Path) -> str:
    return str(path.relative_to(REPO_ROOT)) if path.is_relative_to(REPO_ROOT) else str(path)


def _code_lines(path: Path):
    for number, line in enumerate(path.read_text().splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        yield number, line


@pytest.mark.unit
def test_stock_service_set_is_derived_from_compose() -> None:
    services = _stock_services()
    # A derivation that found nothing would make the scan below vacuous.
    assert {"backend", "postgres", "celery-worker", "minio", "opensearch", "mock-asr"} <= services


def _literal_name_hits(paths: list[Path]) -> list[str]:
    services = "|".join(sorted(map(re.escape, _stock_services()), key=len, reverse=True))
    # A container name, not an image (`davidamacey/opentranscribe-backend`), a host path
    # (`/mnt/nas/opentranscribe-minio`) or a longer name (`opentranscribe-backend-lite`).
    pattern = re.compile(rf"(?<![/\w.-])opentranscribe-(?:{services})(?![\w-])")
    hits = []
    for path in paths:
        if path in ALLOWED:
            continue
        for number, line in _code_lines(path):
            if pattern.search(line):
                hits.append(f"{_rel(path)}:{number}: {line.strip()}")
    return hits


def _scenario_code() -> list[Path]:
    return sorted(RELEASE_TESTS.rglob("*.sh")) + [REHEARSE]


@pytest.mark.unit
def test_no_literal_stock_container_name_in_scenario_code() -> None:
    hits = _literal_name_hits(_scenario_code())
    assert not hits, (
        "scenario code names a stock container literally; under a namespace that is the stock "
        "chain's container. Use sc_container <service> (lib/scenario-names.sh):\n" + "\n".join(hits)
    )


@pytest.mark.unit
def test_literal_name_scan_finds_a_planted_name(tmp_path: Path) -> None:
    planted = tmp_path / "planted.sh"
    planted.write_text('pg="opentranscribe-postgres"\nimg=davidamacey/opentranscribe-backend:v1\n')
    hits = _literal_name_hits([planted])
    assert len(hits) == 1 and "opentranscribe-postgres" in hits[0], hits


@pytest.mark.unit
def test_no_literal_stock_project_filter_in_scenario_libs() -> None:
    literal = re.compile(r"com\.docker\.compose\.project=opentranscribe['\"\s]")
    hits = [
        f"{_rel(path)}:{number}"
        for path in sorted((RELEASE_TESTS / "lib").glob("*.sh"))
        if path not in ALLOWED
        for number, line in _code_lines(path)
        if literal.search(line)
    ]
    assert not hits, "filter by the scenario's project (GR_SCENARIO_PROJECT): " + ", ".join(hits)


def _published_port_defaults() -> dict[str, int]:
    found: dict[str, int] = {}
    for path in SCENARIO_COMPOSE:
        for var, default in re.findall(r"\$\{([A-Z_]*PORT):-(\d+)\}", path.read_text()):
            found[var] = int(default)
    return found


def _bash(script: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", f'set -euo pipefail; source "{COMPOSE_PATCH}"; source "{NAMES}"; {script}'],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env={"PATH": os.environ["PATH"], "TEST_PROJECT_NAME": "ot-reltest-x", **(env or {})},
    )


@pytest.mark.unit
def test_port_vars_cover_every_published_port() -> None:
    proc = _bash('printf "%s\\n" "${SC_PORT_VARS[@]}"')
    assert proc.returncode == 0, proc.stderr
    listed = {k: int(v) for k, v in (line.split("=") for line in proc.stdout.split())}
    published = _published_port_defaults()
    assert published, "no published port found; the derivation is broken"
    assert listed == published, f"SC_PORT_VARS {listed} != published {published}"


@pytest.mark.unit
def test_port_block_moves_every_port() -> None:
    proc = _bash("sc_export_port_block 1300; sc_ports")
    assert proc.returncode == 0, proc.stderr
    ports = [int(p) for p in proc.stdout.split()]
    assert ports == sorted(v + 1300 for v in _published_port_defaults().values())


@pytest.mark.unit
@pytest.mark.parametrize(
    "namespace",
    ["opentranscribe", "transcribe-app", "otfresh-x", "ot-reltest-lite", "ot-reltest-A"],
)
def test_namespace_outside_the_release_test_space_is_refused(namespace: str) -> None:
    proc = _bash("sc_check_namespace", {"OT_SCENARIO_NS": namespace})
    assert proc.returncode == 2, (namespace, proc.stdout, proc.stderr)


@pytest.mark.unit
def test_apply_namespace_renames_containers_and_writes_project_and_ports(tmp_path: Path) -> None:
    deploy = tmp_path / "install"
    (deploy / "deploy" / "compose").mkdir(parents=True)
    (deploy / "docker-compose.yml").write_text(
        "services:\n  backend:\n    container_name: opentranscribe-backend\n"
        "  scaled:\n    container_name: ${COMPOSE_PROJECT_NAME:-opentranscribe}-celery-worker-gpu-scaled\n"
    )
    (deploy / "deploy" / "compose" / "docker-compose.mock-asr.yml").write_text(
        "services:\n  mock-asr:\n    container_name: ${MOCK_ASR_CONTAINER_NAME:-opentranscribe-mock-asr}\n"
    )
    (deploy / ".env").write_text("COMPOSE_PROJECT_NAME=opentranscribe\nFRONTEND_PORT=5173\n")
    proc = _bash(
        f'sc_export_port_block 1300; sc_apply_namespace "{deploy}"',
        {"OT_SCENARIO_NS": "ot-reltest-a-tiny"},
    )
    assert proc.returncode == 0, proc.stderr
    base = (deploy / "docker-compose.yml").read_text()
    assert "container_name: ot-reltest-a-tiny-backend" in base
    assert "${COMPOSE_PROJECT_NAME:-opentranscribe}-celery-worker-gpu-scaled" in base
    mock = (deploy / "deploy" / "compose" / "docker-compose.mock-asr.yml").read_text()
    assert "${MOCK_ASR_CONTAINER_NAME:-ot-reltest-a-tiny-mock-asr}" in mock
    env = dict(
        line.split("=", 1) for line in (deploy / ".env").read_text().splitlines() if "=" in line
    )
    assert env["COMPOSE_PROJECT_NAME"] == "ot-reltest-a-tiny"
    for var, default in _published_port_defaults().items():
        assert env[var] == str(default + 1300), var
    assert list((deploy / ".env").read_text().splitlines()).count("FRONTEND_PORT=6473") == 1


@pytest.mark.unit
def test_apply_namespace_is_a_no_op_for_a_stock_scenario(tmp_path: Path) -> None:
    (tmp_path / "docker-compose.yml").write_text("    container_name: opentranscribe-backend\n")
    proc = _bash(f'sc_apply_namespace "{tmp_path}"')
    assert proc.returncode == 0, proc.stderr
    assert "opentranscribe-backend" in (tmp_path / "docker-compose.yml").read_text()
    assert not (tmp_path / ".env").exists()
