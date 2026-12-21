"""deploy/helm/tests/k3s-gpu/isolate-gpu.sh on a fake /dev, /proc and /sys.

k3d starts its node containers privileged, and a privileged container gets the device node of every
host GPU whatever `--gpus device=<uuid>` says (the 2026-12-21 rehearsal's node listed all three
cards). The script runs in the node before k3s and must leave only the named card's device node, or
stop the node. The fake tree copies the release host's layout, where the device minor is not the
nvidia-smi index: the card at index 1 is /dev/nvidia2. `mount` and `mountpoint` are stubs, so the
script never touches a real mount.
"""

from __future__ import annotations

import importlib.util
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
GPU_DIR = REPO / "deploy" / "helm" / "tests" / "k3s-gpu"
SCRIPT = GPU_DIR / "isolate-gpu.sh"
GPU0 = "GPU-00000000-0000-0000-0000-000000000000"
GPU1 = "GPU-11111111-1111-1111-1111-111111111111"
GPU2 = "GPU-22222222-2222-2222-2222-222222222222"
# uuid, bus, device minor, drm card, drm render node: the release host's layout.
CARDS = [
    (GPU0, "0000:03:00.0", 0, "card3", "renderD130"),
    (GPU1, "0000:04:00.0", 2, "card2", "renderD129"),
    (GPU2, "0000:84:00.0", 1, "card1", "renderD128"),
]
SHARED = ["nvidiactl", "nvidia-uvm", "nvidia-uvm-tools", "nvidia-modeset"]


def _write_exe(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def host(tmp_path: Path) -> Path:
    """A fake root with three cards, as a privileged k3d node sees the release host."""
    root = tmp_path / "root"
    gpus = root / "proc" / "driver" / "nvidia" / "gpus"
    (root / "dev" / "dri" / "by-path").mkdir(parents=True)
    for uuid, bus, minor, card, render in CARDS:
        (gpus / bus).mkdir(parents=True)
        (gpus / bus / "information").write_text(
            f"Model: \t\t NVIDIA RTX\nIRQ:   \t\t 100\nGPU UUID: \t {uuid}\n"
            f"Bus Location: \t {bus}\nDevice Minor: \t {minor}\n"
        )
        (root / "dev" / f"nvidia{minor}").write_text("")
        pci = root / "sys" / "devices" / "pci" / bus
        pci.mkdir(parents=True)
        for node in (card, render):
            (root / "dev" / "dri" / node).write_text("")
            (root / "sys" / "class" / "drm" / node).mkdir(parents=True)
            (root / "sys" / "class" / "drm" / node / "device").symlink_to(pci)
        (root / "dev" / "dri" / "by-path" / f"pci-{bus}-card").symlink_to(f"../{card}")
        (root / "dev" / "dri" / "by-path" / f"pci-{bus}-render").symlink_to(f"../{render}")
    for name in SHARED:
        (root / "dev" / name).write_text("")
    (root / "proc" / "driver" / "nvidia" / "params").write_text(
        "ResmanDebugLevel: 4294967295\nModifyDeviceFiles: 0\n"
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_exe(bin_dir / "mount", '#!/bin/bash\necho "mount $*" >>"$STUB_LOG"\nexit 1\n')
    _write_exe(bin_dir / "mountpoint", "#!/bin/bash\nexit 1\n")
    return root


def isolate(host: Path, uuid: str) -> subprocess.CompletedProcess[str]:
    bin_dir = host.parent / "bin"
    return subprocess.run(
        ["bash", str(SCRIPT)],
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "OT_GPU_ISOLATE_ROOT": str(host),
            "OT_NODE_GPU_UUID": uuid,
            "STUB_LOG": str(host.parent / "calls.log"),
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def listing(host: Path) -> list[str]:
    return sorted(str(p.relative_to(host)) for p in (host / "dev").rglob("*"))


def test_only_the_named_cards_device_nodes_are_left(host: Path) -> None:
    proc = isolate(host, GPU1)
    assert proc.returncode == 0, proc.stderr
    assert listing(host) == sorted(
        [
            "dev/dri",
            "dev/dri/by-path",
            "dev/dri/by-path/pci-0000:04:00.0-card",
            "dev/dri/by-path/pci-0000:04:00.0-render",
            "dev/dri/card2",
            "dev/dri/renderD129",
            "dev/nvidia2",
            *(f"dev/{name}" for name in SHARED),
        ]
    )
    assert f"kept {GPU1} (/dev/nvidia2, 0000:04:00.0)" in proc.stderr


@pytest.mark.parametrize(
    "uuid",
    ["", "all", "1", f"{GPU1},{GPU2}", "GPU-99999999-9999-9999-9999-999999999999"],
    ids=["unset", "all", "index", "two", "not-on-host"],
)
def test_anything_but_one_uuid_of_this_host_stops_the_node(host: Path, uuid: str) -> None:
    before = listing(host)
    proc = isolate(host, uuid)
    assert proc.returncode == 1, proc.stderr
    assert listing(host) == before


def test_two_driver_entries_for_the_uuid_stop_the_node(host: Path) -> None:
    gpus = host / "proc" / "driver" / "nvidia" / "gpus"
    (gpus / "0000:05:00.0").mkdir()
    (gpus / "0000:05:00.0" / "information").write_text(
        (gpus / "0000:04:00.0" / "information").read_text()
    )
    before = listing(host)
    proc = isolate(host, GPU1)
    assert proc.returncode == 1, proc.stderr
    assert "found 2 driver entries" in proc.stderr
    assert listing(host) == before


def test_a_driver_free_to_recreate_nodes_that_cannot_be_masked_stops_the_node(
    host: Path,
) -> None:
    """With ModifyDeviceFiles: 1 a removed node comes back on the next open: no mask, no start."""
    params = host / "proc" / "driver" / "nvidia" / "params"
    params.write_text("ModifyDeviceFiles: 1\n")
    before = listing(host)
    proc = isolate(host, GPU1)
    assert proc.returncode == 1, proc.stderr
    assert "cannot mask" in proc.stderr
    assert listing(host) == before
    log = (host.parent / "calls.log").read_text().split()
    assert log[:2] == ["mount", "--bind"] and log[-1] == str(params), log


def test_the_node_image_runs_the_script_before_k3s() -> None:
    """Both entry paths: k3d's entrypoint runs /bin/k3d-entrypoint-*.sh, otherwise it is ours."""
    dockerfile = (GPU_DIR / "Dockerfile").read_text()
    assert "COPY --chmod=0755 isolate-gpu.sh /bin/k3d-entrypoint-ot-gpu.sh" in dockerfile
    assert 'ENTRYPOINT ["/bin/k3d-entrypoint-ot-gpu.sh"]' in dockerfile
    assert 'exec /bin/k3s "$@"' in SCRIPT.read_text()
    gpu_lib = (REPO / "deploy" / "helm" / "tests" / "lib" / "gpu.sh").read_text()
    assert '"$ctx/isolate-gpu.sh"' in gpu_lib, "the node image tag must change with the script"


def _rules(*devices: dict[str, object]) -> list[str]:
    spec = importlib.util.spec_from_file_location(
        "oci_gpu_rules", REPO / "deploy" / "helm" / "tests" / "lib" / "oci_gpu_rules.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    deny_all = {"allow": False, "access": "rwm"}
    result: list[str] = module.gpu_rules(
        {"linux": {"resources": {"devices": [deny_all, *devices]}}}
    )
    return result


@pytest.mark.parametrize(
    ("devices", "expected"),
    [
        ([{"allow": True, "type": "c", "major": 195, "minor": 2, "access": "rwm"}], ["195:2"]),
        ([{"allow": True, "type": "c", "major": 195, "minor": 255, "access": "rwm"}], []),
        ([{"allow": True, "type": "c", "major": 195, "minor": 254, "access": "rw"}], []),
        ([{"allow": False, "type": "c", "major": 195, "minor": 0, "access": "rwm"}], []),
        ([{"allow": True, "type": "c", "access": "m"}], []),
        ([{"allow": True, "type": "c", "major": 226, "minor": 1, "access": "rwm"}], []),
        ([{"allow": True, "type": "a", "access": "rwm"}], ["all"]),
        ([{"allow": True, "access": "rwm"}], ["all"]),
        ([{"allow": True, "type": "c", "access": "r"}], ["all"]),
        ([{"allow": True, "type": "c", "major": 195, "access": "rw"}], ["all"]),
        ([{"allow": True, "type": "c", "major": 195, "minor": -1, "access": "w"}], ["all"]),
    ],
    ids=[
        "the-card",
        "control-node",
        "modeset-node",
        "deny-rule",
        "mknod-only-wildcard",
        "drm-node",
        "privileged",
        "untyped-wildcard",
        "every-char-device",
        "every-nvidia-minor",
        "minus-one-minor",
    ],
)
def test_cgroup_rules_name_every_card_the_container_can_open(
    devices: list[dict[str, object]], expected: list[str]
) -> None:
    assert _rules(*devices) == expected
