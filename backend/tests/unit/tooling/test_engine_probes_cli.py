"""``scripts/engine/engine_probes.py`` command line: help, required arguments, identity, bounds."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "engine" / "engine_probes.py"
_ID = json.dumps({"commit": "abc", "gpu": {"name": "RTX", "pci_bus_id": "00000000:81:00.0"}})
_GRPC = ["--s3", "b/k", "--identity-json", _ID, "--system", "s"]


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize("probe", ["cancel", "reattach", "shadow-assembly", "rss"])
def test_every_probe_has_help(probe):
    done = _run(probe, "--help")
    assert done.returncode == 0, done.stderr
    assert "--identity-json" in done.stdout


def test_the_top_level_help_documents_what_each_probe_measures():
    done = _run("--help")
    assert done.returncode == 0
    for word in ("cancel", "reattach", "rss", "shadow-assembly"):
        assert word in done.stdout


@pytest.mark.parametrize(
    "args",
    [
        ["cancel"],  # no source, no identity
        ["cancel", "--s3", "b/k", "--system", "s"],  # no identity
        ["cancel", "--s3", "b/k", "--url", "http://x/y", "--identity-json", _ID, "--system", "s"],
        ["shadow-assembly", *_GRPC],  # needs --stored
        ["rss", "--identity-json", _ID, "--system", "s"],  # needs --container and --duration
        ["unknown"],
    ],
)
def test_missing_or_conflicting_arguments_exit_2(args):
    assert _run(*args).returncode == 2


@pytest.mark.parametrize(
    ("identity", "message"),
    [
        ("not json", "not JSON"),
        (json.dumps({"gpu": {"name": "x", "pci_bus_id": "y"}}), "no commit"),
        (json.dumps({"commit": "abc", "gpu": None}), "names no GPU"),
        (json.dumps({"commit": "abc", "gpu": {"name": "RTX"}}), "names no GPU"),
    ],
)
def test_a_result_without_commit_and_card_is_refused(identity, message):
    done = _run("cancel", "--s3", "b/k", "--identity-json", identity, "--system", "s")
    assert done.returncode == 2
    assert message in done.stderr


def test_the_deadline_is_bounded():
    done = _run("cancel", *_GRPC, "--deadline-s", str(7 * 3600))
    assert done.returncode == 2
    assert "--deadline-s" in done.stderr


def test_the_rss_duration_is_bounded():
    done = _run(
        "rss",
        "--identity-json",
        _ID,
        "--system",
        "s",
        "--container",
        "c",
        "--duration",
        str(5 * 3600),
    )
    assert done.returncode == 2
    assert "--duration" in done.stderr
