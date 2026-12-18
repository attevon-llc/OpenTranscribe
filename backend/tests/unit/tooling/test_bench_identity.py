"""``scripts/bench/bench_identity.py``: no number is recorded without its card and commit."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
sys.path.insert(0, str(_SCRIPTS))
try:
    ident = importlib.import_module("bench_identity")
finally:
    sys.path.remove(str(_SCRIPTS))

_SMI = (
    "0, NVIDIA RTX A6000, 00000000:01:00.0\n"
    "1, NVIDIA GeForce RTX 3080 Ti, 00000000:41:00.0\n"
    "2, NVIDIA RTX A6000, 00000000:81:00.0\n"
)


def _runner(smi: str = _SMI, status: str = ""):
    def run(cmd: list[str]) -> str:
        if cmd[0] == "nvidia-smi":
            return smi
        return status if "status" in cmd else "deadbeef\n"

    return run


def test_identity_names_the_card_and_its_pci_bus_id():
    got = ident.run_identity(1, {"CUDA_DEVICE_ORDER": "PCI_BUS_ID"}, _runner())
    assert got == {
        "commit": "deadbeef",
        "gpu": {"index": 1, "name": "NVIDIA GeForce RTX 3080 Ti", "pci_bus_id": "00000000:41:00.0"},
        "cuda_device_order": "PCI_BUS_ID",
    }


def test_a_modified_tree_is_marked_dirty():
    got = ident.run_identity(None, {}, _runner(status=" M scripts/x.py\n"))
    assert got["commit"] == "deadbeef+dirty"
    assert got["gpu"] is None  # an explicit CPU-only record, not a missing one
    assert got["cuda_device_order"] == ""


def test_a_missing_card_is_an_error_not_a_blank():
    with pytest.raises(ident.IdentityError, match="GPU 7"):
        ident.gpu_identity(7, _runner())


@pytest.mark.parametrize("smi", ["1, only two", "x, name, 00000000:41:00.0", "1, name, "])
def test_unparseable_smi_output_is_an_error(smi):
    with pytest.raises(ident.IdentityError):
        ident.parse_gpus(smi)
