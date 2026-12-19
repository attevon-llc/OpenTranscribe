"""`stock-install-on-stock-ports`: the stock chain's Scenario A ran under stock names and ports.

Plan 7.1: once A-tiny, A-small, the older B hops and C run in namespaces, the one remaining proof
that a stock install lands on the installer's own project, container names and ports is the stock
chain. The criterion is judged from what A-std published while it was up
(`diagnostics/published.tsv`, written by lib/stack-evidence.sh before the teardown).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
SCENARIOS = REPO_ROOT / "scripts" / "release" / "rehearse-scenarios.sh"
EVIDENCE = REPO_ROOT / "scripts" / "release-tests" / "lib" / "stack-evidence.sh"
CRITERIA = REPO_ROOT / "scripts" / "release" / "release-criteria.yaml"

STOCK = (
    "opentranscribe-frontend\topentranscribe\t0.0.0.0:5173->8080/tcp, [::]:5173->8080/tcp\n"
    "opentranscribe-backend\topentranscribe\t0.0.0.0:5174->8080/tcp\n"
    "opentranscribe-ot-engine-1\topentranscribe\t\n"
)


def _outcome(tmp_path: Path, published: str | None, *, root: bool = True) -> tuple[str, str]:
    state, run_root = tmp_path / "state", tmp_path / "run"
    state.mkdir(parents=True)
    if root:
        (state / "A-std.root").write_text(f"{run_root}\n")
    if published is not None:
        (run_root / "diagnostics").mkdir(parents=True)
        (run_root / "diagnostics" / "published.tsv").write_text(published)
    proc = subprocess.run(
        [
            "bash",
            "-c",
            f'REPO_ROOT="{REPO_ROOT}"; VERSION=v9.9.9; source "{SCENARIOS}"; rh_stock_install_outcome',
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
        env={
            "PATH": "/usr/bin:/bin",
            "OT_REHEARSE_STATE_DIR": str(state),
            "OT_TEST_RUNS_DIR": str(tmp_path / "runs"),
        },
    )
    verdict, _, detail = proc.stdout.strip().partition("\t")
    return verdict, detail


@pytest.mark.unit
def test_a_stock_install_on_stock_names_and_ports_passes(tmp_path: Path) -> None:
    verdict, detail = _outcome(tmp_path, STOCK)
    assert verdict == "pass", detail
    assert "3 containers" in detail and "5173 5174" in detail


@pytest.mark.unit
@pytest.mark.parametrize(
    ("line", "named"),
    [
        ("ot-reltest-a-tiny-backend\topentranscribe\t0.0.0.0:5174->8080/tcp\n", "not a stock name"),
        ("opentranscribe-redis\tot-reltest-a-tiny\t\n", "runs under project ot-reltest-a-tiny"),
        ("opentranscribe-flower\topentranscribe\t0.0.0.0:6475->5555/tcp\n", "publishes 6475"),
    ],
)
def test_any_namespaced_name_project_or_port_fails(tmp_path: Path, line: str, named: str) -> None:
    verdict, detail = _outcome(tmp_path, STOCK + line)
    assert verdict == "fail" and named in detail, detail


@pytest.mark.unit
def test_a_frontend_off_its_stock_port_fails(tmp_path: Path) -> None:
    moved = STOCK.replace("5173->", "6473->")
    verdict, detail = _outcome(tmp_path, moved)
    assert verdict == "fail" and "5173" in detail, detail


@pytest.mark.unit
def test_no_evidence_is_not_measured(tmp_path: Path) -> None:
    assert _outcome(tmp_path, None)[0] == "not-measured"
    assert _outcome(tmp_path / "x", STOCK, root=False)[0] == "not-measured"


@pytest.mark.unit
def test_the_evidence_is_captured_while_the_stack_is_up() -> None:
    text = EVIDENCE.read_text(encoding="utf-8")
    capture = text[text.index("gr_capture_stack_diagnostics() {") :]
    assert '"$dir/published.tsv"' in capture.split("\n}\n", 1)[0]
    assert "id: stock-install-on-stock-ports" in CRITERIA.read_text(encoding="utf-8")
