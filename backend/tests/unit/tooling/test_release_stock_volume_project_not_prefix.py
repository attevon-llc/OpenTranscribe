"""The stock project's volume sweeps select by compose project, never by the name prefix.

``opentranscribe_homepage_data`` starts with ``opentranscribe_`` and belongs to the homepage
project. ``gr_cleanup_owned_stock_resources`` (lib/stack-ownership.sh) and ``test-upgrade.sh``'s
``ensure_clean_test_state`` both listed candidates with ``grep "^opentranscribe_"``; the upgrade one
removed every match with no further check. Both run here against the fake daemon.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import extract_function
from tests.unit.tooling._fake_docker_daemon import REPO
from tests.unit.tooling._fake_docker_daemon import Host
from tests.unit.tooling._fake_docker_daemon import merge
from tests.unit.tooling._fake_docker_daemon import stack

pytestmark = pytest.mark.unit

_UPGRADE = REPO / "scripts" / "release-tests" / "test-upgrade.sh"


def _host(tmp_path: Path) -> Host:
    homepage = stack("opentranscribe_homepage", None, [], ["opentranscribe_homepage_data"])
    ours = stack("opentranscribe", "upgrade", [], ["opentranscribe_pipeline_scratch"])
    state = merge(homepage, ours)
    state["networks"] = {}
    return Host(tmp_path, json.loads(json.dumps(state)))


def test_owned_stock_cleanup_leaves_another_projects_prefixed_volume(tmp_path: Path) -> None:
    host = _host(tmp_path)
    (tmp_path / "owned-stamp").write_text("project=opentranscribe\n", encoding="utf-8")

    done = host.run(host.scenario_script("fresh-install", "gr_cleanup_owned_stock_resources"))

    volumes = host.state["volumes"]
    assert "opentranscribe_homepage_data" in volumes, done.stdout + done.stderr
    assert "opentranscribe_pipeline_scratch" not in volumes, done.stdout + done.stderr


def test_upgrade_stale_volume_sweep_leaves_another_projects_prefixed_volume(
    tmp_path: Path,
) -> None:
    host = _host(tmp_path)
    func = extract_function(_UPGRADE, "ensure_clean_test_state")

    done = host.run(host.scenario_script("upgrade", f"{func}\nensure_clean_test_state"))

    assert done.returncode == 0, done.stdout + done.stderr
    volumes = host.state["volumes"]
    assert "opentranscribe_homepage_data" in volumes
    assert "opentranscribe_pipeline_scratch" not in volumes
