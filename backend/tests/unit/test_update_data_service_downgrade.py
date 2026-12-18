"""``update`` refuses to start a data service on an older version than the one that opened its data.

OpenSearch nodes cannot be downgraded, and Postgres cannot open a newer major version's data
directory. A version change that did either would stop the stack and never bring it back, so
``refuse_data_service_downgrade`` compares, BEFORE anything is stopped, the image each data
service's existing container runs against the image the compose chain would start. It is a
data-loss guard, so ``--force-downgrade`` does not bypass it (owner decision 2026-12-10).
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.unit.support._shell_extract import MANAGER
from tests.unit.support._shell_extract import extract_functions
from tests.unit.support._shell_extract import requires_install_scripts
from tests.unit.support._shell_extract import run_shell

pytestmark = requires_install_scripts

CHAIN = "-f docker-compose.yml -f deploy/compose/docker-compose.prod.yml"


def _run(tmp_path: Path, running: dict[str, str], target: dict[str, str]) -> tuple[str, list[str]]:
    calls = tmp_path / "docker.calls"
    arms = "".join(
        f'    *" ps -a -q {svc}") echo "cid-{svc}" ;;\n'
        f'    "inspect --format {{{{.Config.Image}}}} cid-{svc}") echo "{image}" ;;\n'
        for svc, image in running.items()
    ) + "".join(
        f'    *" config --images {svc}") echo "{image}" ;;\n' for svc, image in target.items()
    )
    snippet = f"""
RED=''; YELLOW=''; NC=''
UPDATE_FORCE_DOWNGRADE=true
docker() {{
  echo "$*" >> {calls}
  case "$*" in
{arms}  esac
  return 0
}}
{extract_functions(MANAGER, ["image_release_number", "refuse_data_service_downgrade"])}
refuse_data_service_downgrade "{CHAIN}"
echo "RC:$?"
"""
    out = run_shell(snippet)
    return out, calls.read_text().splitlines() if calls.exists() else []


def test_an_opensearch_downgrade_is_refused_even_with_force(tmp_path: Path) -> None:
    out, calls = _run(
        tmp_path,
        {"opensearch": "opensearchproject/opensearch:3.10.1"},
        {"opensearch": "opensearchproject/opensearch:3.4.0"},
    )

    assert "RC:1" in out, out
    assert "opensearch" in out and "3.10.1" in out and "3.4.0" in out, out
    assert "upgrading-to-0-7-0#rolling-back-to-06x" in out, "the documented way back"
    assert f"compose {CHAIN} ps -a -q opensearch" in calls, "the existing container, any state"


def test_a_postgres_major_downgrade_is_refused(tmp_path: Path) -> None:
    out, _ = _run(tmp_path, {"postgres": "postgres:17.12-alpine"}, {"postgres": "postgres:16.4"})

    assert "RC:1" in out and "postgres" in out, out


def test_a_postgres_minor_move_is_allowed(tmp_path: Path) -> None:
    out, _ = _run(
        tmp_path, {"postgres": "postgres:17.12-alpine"}, {"postgres": "postgres:17.5-alpine"}
    )

    assert "RC:0" in out and "Refusing" not in out, out


def test_same_or_newer_versions_and_absent_containers_pass(tmp_path: Path) -> None:
    out, _ = _run(
        tmp_path,
        {"opensearch": "opensearchproject/opensearch:3.4.0"},
        {"opensearch": "opensearchproject/opensearch:3.10.1", "postgres": "postgres:17.12-alpine"},
    )

    assert "RC:0" in out and "Refusing" not in out, out


def test_an_unreadable_version_is_reported_not_guessed(tmp_path: Path) -> None:
    out, _ = _run(
        tmp_path,
        {"opensearch": "opensearchproject/opensearch:latest"},
        {"opensearch": "opensearchproject/opensearch:3.4.0"},
    )

    assert "RC:0" in out and "Cannot compare the opensearch versions" in out, out


def test_the_upgrade_sequence_checks_before_pulling_or_stopping() -> None:
    text = MANAGER.read_text(encoding="utf-8")
    sequence = re.search(r"\nrun_upgrade_sequence\(\) \{.*?\n\}\n", text, re.S)
    assert sequence, "run_upgrade_sequence is gone"
    body = sequence.group(0)
    check = body.find('refuse_data_service_downgrade "$compose_files"')
    assert (
        0 <= check < body.find("compose_pull_for_upgrade") < body.find("compose_down_for_upgrade")
    )
    guard = re.search(r"\nrefuse_data_service_downgrade\(\) \{.*?\n\}\n", text, re.S)
    assert guard and "FORCE_DOWNGRADE" not in guard.group(0), "force must not bypass it"
