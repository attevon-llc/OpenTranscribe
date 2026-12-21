"""The upgrade variants' overlay and their row read after a failed update (rehearsal 2026-12-21).

The v0.6.0 hop failed 25 checks in B-doc and B-legacy. ``uv_write_overlay`` asked Compose for the
services of the base file alone, which is not a valid project (its app services take their image
from the prod overlay), so no variant ever ran its update. B-legacy's "rows survive" check then read
nothing, because the 0.6.x ``update-full`` removes every container before it fails.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from tests.unit.support._upgrade_variants_shell import RELEASE_TESTS
from tests.unit.support._upgrade_variants_shell import docker_calls
from tests.unit.support._upgrade_variants_shell import run_variants

pytestmark = pytest.mark.unit

_NS = "ot-reltest-b-v060"
_REPO = RELEASE_TESTS.parents[1]
_CHAIN = ("docker-compose.yml", "deploy/compose/docker-compose.prod.yml")


@pytest.mark.skipif(
    shutil.which("docker") is None, reason="needs the docker compose CLI (no daemon)"
)
def test_the_overlay_covers_every_service_of_the_real_release_chain(tmp_path):
    out = tmp_path / "overlay.yml"
    run_variants(
        tmp_path,
        f'uv_write_overlay "{out}"',
        PATH="/usr/bin:/bin:/usr/local/bin",
        GR_SCENARIO_PROJECT=_NS,
        OT_SCENARIO_NS=_NS,
    )
    files = [arg for f in _CHAIN for arg in ("-f", str(_REPO / f))] + ["-f", str(out)]
    merged = subprocess.run(
        ["docker", "compose", "-p", _NS, *files, "config", "--no-interpolate", "--format", "json"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    services = json.loads(merged.stdout)["services"]
    assert "ot-engine" in services and "backend" in services, sorted(services)
    for name, svc in services.items():
        assert svc.get("pull_policy") == "never", name
        assert svc["labels"].get("com.opentranscribe.release-test") == "upgrade", name
        assert not (svc.get("container_name") or "").startswith("opentranscribe-"), name


def test_the_rows_are_read_from_the_volume_by_a_throwaway_server(tmp_path):
    done = run_variants(
        tmp_path,
        'odr_media_rows ot-reltest-b-v060 sha256:abc; printf "ROWS=%s\\n" "$(odr_rows)"',
        FAKE_VOLUMES=f"{_NS}_postgres_data",
        FAKE_PSQL_ROWS="1|clip-a.mp3|completed",
    )
    assert "ROWS=1|clip-a.mp3|completed" in done.stdout, done.stdout
    calls = docker_calls(tmp_path)
    run = next(c for c in calls if c.startswith("run -d"))
    assert "--network none" in run and f"-v {_NS}_postgres_data:/var/lib/postgresql/data" in run, (
        run
    )
    assert "--label com.opentranscribe.release-test=upgrade" in run, run
    assert run.endswith("sha256:abc"), run
    assert any(
        c.startswith("exec -e PGOPTIONS=-c default_transaction_read_only=on") for c in calls
    ), calls
    assert calls[-2:] == [f"stop -t 120 {_NS}-rowread", f"rm {_NS}-rowread"], calls


def test_a_volume_still_mounted_is_never_opened_by_a_second_server(tmp_path):
    done = run_variants(
        tmp_path,
        'odr_media_rows ot-reltest-b-v060 sha256:abc || printf "ERR=%s\\n" "$(odr_error)"',
        FAKE_VOLUMES=f"{_NS}_postgres_data",
        FAKE_RUNNING="c0ffee",
    )
    assert "ERR=volume ot-reltest-b-v060_postgres_data is still mounted by c0ffee" in done.stdout
    assert not any(c.startswith("run -d") for c in docker_calls(tmp_path))


def test_no_recorded_image_is_a_failure_not_an_empty_read(tmp_path):
    done = run_variants(
        tmp_path,
        'odr_media_rows ot-reltest-b-v060 "" || printf "ERR=%s\\n" "$(odr_error)"',
        FAKE_VOLUMES=f"{_NS}_postgres_data",
    )
    assert "ERR=no postgres image was recorded before the run" in done.stdout, done.stdout
