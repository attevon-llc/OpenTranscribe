"""The chart install scripts on stubbed helm, k3d, kubectl, docker and nvidia-smi.

No cluster is created: every tool is a stub on PATH that logs its arguments. The tests prove the
harness rules of plan 14 "Test leg": a failed install still deletes its own cluster, the GPU is
chosen by one UUID and asserted, a busy GPU is refused, and the cluster name is never a wildcard.
"""

from __future__ import annotations

import base64
import json
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[4]
TESTS_DIR = REPO / "deploy" / "helm" / "tests"
NAME_RE = re.compile(r"^ot-helm-(cpu|gpu)-[0-9a-f]{8}$")
GPU0 = "GPU-00000000-0000-0000-0000-000000000000"
GPU1 = "GPU-11111111-1111-1111-1111-111111111111"
GPU2 = "GPU-22222222-2222-2222-2222-222222222222"
APP_IMAGE = "docker.io/davidamacey/opentranscribe-backend:v0.7.0"

STUB = r"""#!/bin/bash
printf '%s %s\n' "$(basename "$0")" "$*" >> "$STUB_LOG"
tool="$(basename "$0")"
case "$tool $1 $2" in
    "k3d version "*) echo "k3d version ${STUB_K3D_VERSION:-v5.9.0}" ;;
    "k3d cluster create") exit "${STUB_K3D_CREATE_RC:-0}" ;;
    "helm version "*) echo "${STUB_HELM_VERSION:-v4.3.0+gbec5b06}" ;;
    "helm install "*) exit "${STUB_HELM_INSTALL_RC:-0}" ;;
    "helm template "*) echo "        image: \"$STUB_APP_IMAGE\"" ;;
    "kubectl version "*) echo "Client Version: ${STUB_KUBECTL_VERSION:-v1.37.3}" ;;
    "kubectl apply "*) cat >"$STUB_LOG.apply" ;;
    "kubectl get all,pvc,configmap,secret") printf '%b' "${STUB_LEFT:-}" ;;
    "kubectl -n "*)
        case "$*" in
            *" get secret "*) printf '%s' "${STUB_SECRET_B64:-}" ;;
            *" get pods "*) printf '%s' "${STUB_POD_CID-containerd://$(printf 'c%.0s' {1..64})}" ;;
            *" exec "*nvidia-smi*) printf '%b' "${STUB_POD_GPUS:-}" ;;
        esac ;;
    "docker inspect "*) echo "${STUB_NODE_LABEL-helm-chart}" ;;
    "docker exec -i")
        # k3s-gpu/device-uuids.sh in the node: from the second listing on, STUB_NODE_DEVICES_LATER.
        n=$(($(cat "$STUB_LOG.devices" 2>/dev/null || echo 0) + 1))
        echo "$n" >"$STUB_LOG.devices"
        if ((n >= 2)) && [[ -n "${STUB_NODE_DEVICES_LATER:-}" ]]; then
            printf '%b' "$STUB_NODE_DEVICES_LATER"
        else
            printf '%b' "${STUB_NODE_DEVICES:-}"
        fi ;;
    "docker exec "*)
        if [[ "$*" == *config.json* ]]; then printf '%s' "${STUB_POD_SPEC:-}"; else printf '%b' "${STUB_NODE_GPUS:-}"; fi ;;
    "nvidia-smi --query-gpu=index,uuid "*) printf '%b' "$STUB_HOST_GPUS" ;;
    "nvidia-smi --query-compute-apps=gpu_uuid "*) printf '%b' "${STUB_BUSY:-}" ;;
    "sysctl "*) echo 1048576 ;;
esac
exit 0
"""
TOOLS = ("helm", "k3d", "kubectl", "docker", "nvidia-smi", "sysctl")


@pytest.fixture
def stubs(tmp_path: Path) -> dict[str, str]:
    """A PATH of logging stubs, a provisioned model cache and an empty run root."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in TOOLS:
        path = bin_dir / tool
        path.write_text(STUB)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    cache = tmp_path / "models"
    (cache / "engine").mkdir(parents=True)
    (cache / "engine" / "engine-provision.json").write_text("{}")
    (tmp_path / "run").mkdir()
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "STUB_LOG": str(tmp_path / "calls.log"),
        "STUB_APP_IMAGE": APP_IMAGE,
        "STUB_HOST_GPUS": f"0, {GPU0}\n1, {GPU1}\n2, {GPU2}\n",
        "STUB_NODE_DEVICES": f"/dev/nvidia2 {GPU1}\n",
        "OT_HELM_MODEL_CACHE": str(cache),
        "OT_HELM_RUN_ROOT": str(tmp_path / "run"),
        "OT_HELM_LOG_DIR": str(tmp_path / "logs"),
    }


def run(
    script: str, env: dict[str, str], *args: str
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run one install script with the stubs; return the result and the logged tool calls."""
    proc = subprocess.run(
        ["bash", str(TESTS_DIR / script), "--yes", APP_IMAGE, *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    log = Path(env["STUB_LOG"])
    calls = log.read_text().splitlines() if log.exists() else []
    return proc, calls


def created_names(calls: list[str]) -> list[str]:
    return [c.split()[3] for c in calls if c.startswith("k3d cluster create ")]


def deleted_args(calls: list[str]) -> list[list[str]]:
    return [c.split()[3:] for c in calls if c.startswith("k3d cluster delete")]


def test_failed_install_still_deletes_its_own_cluster(stubs: dict[str, str]) -> None:
    proc, calls = run("install-cpu.sh", {**stubs, "STUB_HELM_INSTALL_RC": "1"})
    assert proc.returncode == 1, proc.stderr
    names = created_names(calls)
    assert len(names) == 1 and NAME_RE.match(names[0]), calls
    assert deleted_args(calls) == [[names[0]]], calls
    assert not any(Path(stubs["OT_HELM_RUN_ROOT"]).iterdir()), "the run directory was left behind"
    assert (Path(stubs["OT_HELM_LOG_DIR"]) / names[0]).is_dir(), "no diagnostics were written"


def test_cluster_without_the_test_label_is_never_deleted(stubs: dict[str, str]) -> None:
    proc, calls = run(
        "install-cpu.sh", {**stubs, "STUB_HELM_INSTALL_RC": "1", "STUB_NODE_LABEL": ""}
    )
    assert proc.returncode == 1, proc.stderr
    assert deleted_args(calls) == [], calls


@pytest.mark.parametrize(
    "name",
    ["", "*", "ot-helm-*", "--all", "ot-helm-cpu-1234567", "ot-helm-cpu-1234567g", "k3s-default"],
)
def test_cluster_name_is_never_a_wildcard(stubs: dict[str, str], name: str) -> None:
    lib = TESTS_DIR / "lib" / "cluster.sh"
    proc = subprocess.run(
        ["bash", "-c", 'source "$1"; ht_assert_name "$2"', "_", str(lib), name],
        env=stubs,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode != 0, f"{name!r} was accepted"


def test_every_delete_names_one_generated_cluster(stubs: dict[str, str]) -> None:
    for kind in ("cpu", "gpu"):
        env = {
            **stubs,
            "STUB_HELM_INSTALL_RC": "1",
            "OT_HELM_GPU_UUID": GPU1,
            "STUB_NODE_GPUS": f"{GPU1}\n",
        }
        _, calls = run(f"install-{kind}.sh", env)
    deletes = deleted_args(calls)
    assert len(deletes) == 2, calls
    for args in deletes:
        assert len(args) == 1 and NAME_RE.match(args[0]), args


def test_gpu_install_passes_exactly_one_uuid(stubs: dict[str, str]) -> None:
    env = {
        **stubs,
        "STUB_HELM_INSTALL_RC": "1",
        "OT_HELM_GPU_UUID": GPU1,
        "STUB_NODE_GPUS": f"{GPU1}\n",
    }
    proc, calls = run("install-gpu.sh", env)
    assert proc.returncode == 1, proc.stderr
    create = next(c for c in calls if c.startswith("k3d cluster create "))
    assert f'--gpus "device={GPU1}"' in create, create
    assert "--gpus all" not in create
    # The node's isolate-gpu.sh keeps only this card: k3d nodes are privileged, so --gpus alone
    # leaves every card's device node in the node (the 2026-12-21 rehearsal saw all three).
    assert f"--env OT_NODE_GPU_UUID={GPU1}@server:0" in create, create


@pytest.mark.parametrize(
    "uuid",
    [
        "",
        "1",
        "all",
        f"{GPU1},{GPU2}",
        GPU0,
        "GPU-99999999-9999-9999-9999-999999999999",
    ],
    ids=["unset", "index", "all", "second-gpu", "gpu-zero", "unknown-uuid"],
)
def test_gpu_selection_refuses_anything_but_one_known_uuid(
    stubs: dict[str, str], uuid: str
) -> None:
    proc, calls = run("install-gpu.sh", {**stubs, "OT_HELM_GPU_UUID": uuid})
    assert proc.returncode == 3, proc.stderr
    assert created_names(calls) == [], calls


def test_busy_gpu_is_refused(stubs: dict[str, str]) -> None:
    proc, calls = run(
        "install-gpu.sh", {**stubs, "OT_HELM_GPU_UUID": GPU1, "STUB_BUSY": f"{GPU1}\n"}
    )
    assert proc.returncode == 3, proc.stderr
    assert "busy" in proc.stderr
    assert created_names(calls) == [], calls


@pytest.mark.parametrize(
    "node_gpus", [f"{GPU1}\n{GPU2}\n", f"{GPU2}\n", ""], ids=["second-gpu", "other-uuid", "none"]
)
def test_node_seeing_another_gpu_stops_and_deletes(stubs: dict[str, str], node_gpus: str) -> None:
    env = {**stubs, "OT_HELM_GPU_UUID": GPU1, "STUB_NODE_GPUS": node_gpus}
    proc, calls = run("install-gpu.sh", env)
    assert proc.returncode == 1, proc.stderr
    assert not any(c.startswith("helm install") for c in calls), calls
    names = created_names(calls)
    assert deleted_args(calls) == [names], calls


@pytest.mark.parametrize(
    ("devices", "later"),
    [
        (f"/dev/nvidia0 {GPU0}\n/dev/nvidia2 {GPU1}\n", ""),
        (f"/dev/nvidia1 {GPU2}\n", ""),
        ("/dev/nvidia0 unknown\n", ""),
        ("", ""),
        (f"/dev/nvidia2 {GPU1}\n", f"/dev/nvidia0 {GPU0}\n/dev/nvidia2 {GPU1}\n"),
    ],
    ids=["gpu0-node-too", "other-card", "unknown-node", "no-node", "back-after-device-plugin"],
)
def test_node_holding_another_cards_device_node_stops_and_deletes(
    stubs: dict[str, str], devices: str, later: str
) -> None:
    """nvidia-smi listing one UUID is not enough: a device node is what reaches a card."""
    env = {
        **stubs,
        "OT_HELM_GPU_UUID": GPU1,
        "STUB_NODE_GPUS": f"{GPU1}\n",
        "STUB_NODE_DEVICES": devices,
        "STUB_NODE_DEVICES_LATER": later,
    }
    proc, calls = run("install-gpu.sh", env)
    assert proc.returncode == 1, proc.stderr
    assert "expected exactly one, of " + GPU1 in proc.stderr, proc.stderr
    assert not any(c.startswith("helm install") for c in calls), calls
    assert deleted_args(calls) == [created_names(calls)], calls


def oci_spec(*rules: tuple[bool, str, int | None, int | None, str]) -> str:
    """A runc config.json whose device cgroup holds RULES (allow, type, major, minor, access)."""
    devices = [{"allow": False, "access": "rwm"}]
    for allow, kind, major, minor, access in rules:
        rule: dict[str, object] = {"allow": allow, "type": kind, "access": access}
        if major is not None:
            rule["major"] = major
        if minor is not None:
            rule["minor"] = minor
        devices.append(rule)
    return json.dumps({"linux": {"resources": {"devices": devices}}})


# The engine container as the NVIDIA runtime in the node configured it on 2026-12-21: its card
# (minor 2), the control, modeset and UVM nodes, and that card's DRM nodes.
ONE_CARD = oci_spec(
    (True, "c", 195, 2, "rwm"),
    (True, "c", 195, 254, "rwm"),
    (True, "c", 195, 255, "rwm"),
    (True, "c", 234, 0, "rwm"),
    (True, "c", 226, 129, "rwm"),
    (True, "c", None, None, "m"),
)


@pytest.mark.parametrize(
    ("pod_gpus", "spec", "message"),
    [
        (f"{GPU1}\n{GPU0}\n", ONE_CARD, "the engine pod sees"),
        ("", ONE_CARD, "the engine pod sees"),
        (f"{GPU1}\n", oci_spec((True, "c", 195, 2, "rwm"), (True, "c", 195, 0, "rwm")), "195:0"),
        (f"{GPU1}\n", oci_spec((True, "a", None, None, "rwm")), "allows the GPU nodes 'all'"),
        (f"{GPU1}\n", oci_spec((True, "c", 195, None, "rw")), "allows the GPU nodes 'all'"),
        (f"{GPU1}\n", oci_spec((True, "c", 195, 1, "rwm")), "195:1"),
        (f"{GPU1}\n", "", "allows the GPU nodes ''"),
    ],
    ids=[
        "smi-two",
        "smi-none",
        "cgroup-gpu0-too",
        "privileged",
        "all-minors",
        "other-card",
        "no-spec",
    ],
)
def test_engine_pod_able_to_open_another_gpu_stops_before_the_job(
    stubs: dict[str, str], pod_gpus: str, spec: str, message: str
) -> None:
    env = {
        **stubs,
        "OT_HELM_GPU_UUID": GPU1,
        "STUB_NODE_GPUS": f"{GPU1}\n",
        "STUB_POD_GPUS": pod_gpus,
        "STUB_POD_SPEC": spec,
    }
    proc, calls = run("install-gpu.sh", env)
    assert proc.returncode == 1, proc.stderr
    assert message in proc.stderr, proc.stderr
    assert any(c.startswith("helm install") for c in calls), calls
    assert not any(c.startswith("kubectl port-forward") for c in calls), calls
    assert deleted_args(calls) == [created_names(calls)], calls


def pod_check(env: dict[str, str], minor: str = "2") -> subprocess.CompletedProcess[str]:
    body = f'source "{TESTS_DIR}/lib/gpu.sh"; HT_NAME=x; HG_MINOR={minor}; hg_assert_engine_pod_gpu'
    return source_and_call({**env, "OT_HELM_GPU_UUID": GPU1}, body)


def test_engine_pod_with_only_the_given_card_passes(stubs: dict[str, str]) -> None:
    proc = pod_check({**stubs, "STUB_POD_GPUS": f"{GPU1}\n", "STUB_POD_SPEC": ONE_CARD})
    assert proc.returncode == 0, proc.stderr
    calls = Path(stubs["STUB_LOG"]).read_text().splitlines()
    cid = "c" * 64
    assert calls[-1] == (
        "docker exec k3d-x-server-0 cat "
        f"/run/k3s/containerd/io.containerd.runtime.v2.task/k8s.io/{cid}/config.json"
    ), calls


@pytest.mark.parametrize(
    "cid", ["", "containerd://abc", f"containerd://{'c' * 64} containerd://{'d' * 64}"]
)
def test_engine_pod_without_one_engine_container_fails(stubs: dict[str, str], cid: str) -> None:
    env = {**stubs, "STUB_POD_GPUS": f"{GPU1}\n", "STUB_POD_SPEC": ONE_CARD, "STUB_POD_CID": cid}
    proc = pod_check(env)
    assert proc.returncode == 1, proc.stderr
    assert "no single engine container" in proc.stderr


def test_engine_pod_check_needs_the_nodes_device_minor(stubs: dict[str, str]) -> None:
    proc = pod_check({**stubs, "STUB_POD_GPUS": f"{GPU1}\n", "STUB_POD_SPEC": ONE_CARD}, minor="")
    assert proc.returncode == 1, proc.stderr
    assert "device minor is unknown" in proc.stderr


@pytest.mark.parametrize(
    ("tool", "env_key", "version"),
    [
        ("k3d", "STUB_K3D_VERSION", "v6.0.0"),
        ("helm", "STUB_HELM_VERSION", "v3.19.0+g1"),
        ("kubectl", "STUB_KUBECTL_VERSION", "v2.0.0"),
    ],
)
def test_other_major_tool_is_exit_3_with_install_line(
    stubs: dict[str, str], tool: str, env_key: str, version: str
) -> None:
    proc, calls = run("install-cpu.sh", {**stubs, env_key: version})
    assert proc.returncode == 3, proc.stderr
    assert "install" in proc.stderr.lower() and tool in proc.stderr
    assert created_names(calls) == []


def test_missing_tool_is_exit_3(stubs: dict[str, str]) -> None:
    # k3d lives in ~/.local/bin on the test host, never in /usr/bin or /bin: removing the stub removes it.
    (Path(stubs["PATH"].split(":")[0]) / "k3d").unlink()
    proc, calls = run("install-cpu.sh", stubs)
    assert proc.returncode == 3, proc.stderr
    assert "k3d" in proc.stderr and "install" in proc.stderr.lower()
    assert created_names(calls) == []


def test_without_yes_nothing_runs(stubs: dict[str, str]) -> None:
    proc = subprocess.run(
        ["bash", str(TESTS_DIR / "install-cpu.sh"), APP_IMAGE],
        env=stubs,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 2
    assert not Path(stubs["STUB_LOG"]).exists()


def source_and_call(env: dict[str, str], body: str) -> subprocess.CompletedProcess[str]:
    """Source cluster.sh with the stubs on PATH, then run BODY (bash) in the same shell."""
    lib = TESTS_DIR / "lib" / "cluster.sh"
    return subprocess.run(
        ["bash", "-c", f'set -euo pipefail; source "$1"; {body}', "_", str(lib)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_the_read_only_model_volume_is_the_cache_engine_directory(stubs: dict[str, str]) -> None:
    """The node mounts <cache> at /ot-models; the engine's sets live in <cache>/engine."""
    proc = source_and_call(
        stubs, 'HT_NAME=ot-helm-cpu-0123abcd; HT_RUN_DIR="$HOME"; ht_model_claims'
    )
    assert proc.returncode == 0, proc.stderr
    docs = list(yaml.safe_load_all(Path(stubs["STUB_LOG"] + ".apply").read_text()))
    (pv,) = [d for d in docs if d["kind"] == "PersistentVolume"]
    assert pv["spec"]["hostPath"] == {"path": "/ot-models/engine", "type": "Directory"}
    create = (TESTS_DIR / "lib" / "cluster.sh").read_text()
    assert '--volume "$cache:/ot-models:ro@server:0"' in create


def test_the_smoke_password_is_the_release_secrets_initial_admin_password(
    stubs: dict[str, str],
) -> None:
    """The hardened backend's admin password is the Secret's, never a development default."""
    encoded = base64.b64encode(b"s3cret-Value").decode()
    proc = source_and_call({**stubs, "STUB_SECRET_B64": encoded}, "ht_admin_password")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "s3cret-Value"
    assert "s3cret-Value" not in proc.stderr
    calls = Path(stubs["STUB_LOG"]).read_text().splitlines()
    assert calls == [
        "kubectl -n ot get secret ot-opentranscribe-test -o jsonpath={.data.INITIAL_ADMIN_PASSWORD}"
    ]


def test_a_secret_without_the_admin_password_stops_the_smoke(stubs: dict[str, str]) -> None:
    proc = source_and_call(stubs, 'pw="$(ht_admin_password)"; echo "reached:$pw"')
    assert proc.returncode == 1
    assert "has no INITIAL_ADMIN_PASSWORD" in proc.stderr
    assert "reached" not in proc.stdout


def test_uninstall_waits_for_dependents_before_asserting_nothing_is_left(
    stubs: dict[str, str],
) -> None:
    proc = source_and_call(stubs, "ht_test_and_uninstall")
    assert proc.returncode == 0, proc.stderr
    calls = Path(stubs["STUB_LOG"]).read_text().splitlines()
    assert [c.split()[:2] for c in calls] == [
        ["helm", "test"],
        ["helm", "uninstall"],
        ["kubectl", "wait"],
        ["kubectl", "get"],
    ], calls
    uninstall, wait = calls[1].split(), calls[2].split()
    assert "--wait" in uninstall
    assert uninstall[uninstall.index("--cascade") + 1] == "foreground"
    assert "--for=delete" in wait and "pod,pvc" in wait
    assert wait[wait.index("-l") + 1] == "app.kubernetes.io/instance=ot"
    assert any(a.startswith("--timeout=") for a in wait)


def test_anything_left_after_uninstall_fails(stubs: dict[str, str]) -> None:
    proc = source_and_call({**stubs, "STUB_LEFT": "pod/ot-engine-0\\n"}, "ht_test_and_uninstall")
    assert proc.returncode == 1
    assert "uninstall left: pod/ot-engine-0" in proc.stderr


RELEASE_LIB = REPO / "scripts" / "release-tests" / "lib"
SEGMENTS = (
    '{"segments": [{"text": "Welcome everybody", "speaker_id": "S1"},'
    ' {"text": "thanks", "speaker_label": "S2"}]}'
)
# ht_smoke_checks on stubbed API calls. ac_search runs in a command substitution, so it counts its
# calls in a file; from call STUB_HITS_FROM on (0: never) it returns the file.
SMOKE_CHECKS = r"""
source "$RELEASE_LIB/api-client.sh"
ac_get_segments() { printf '%s' "$STUB_SEGMENTS"; }
ac_search() {
    local n
    n=$(($(cat "$HOME/search-calls" 2>/dev/null || echo 0) + 1))
    echo "$n" >"$HOME/search-calls"
    if ((STUB_HITS_FROM > 0 && n >= STUB_HITS_FROM)); then
        echo '{"results": [{"file_id": "fid-1"}]}'
    else
        echo '{"results": [], "attempt": '"$n"'}'
    fi
}
sleep() { :; }
ht_smoke_checks fid-1
"""


def smoke_checks(
    env: dict[str, str], segments: str = SEGMENTS, hits_from: int = 1
) -> subprocess.CompletedProcess[str]:
    stub_env = {
        **env,
        "RELEASE_LIB": str(RELEASE_LIB),
        "STUB_SEGMENTS": segments,
        "STUB_HITS_FROM": str(hits_from),
    }
    return source_and_call(stub_env, SMOKE_CHECKS)


def search_calls(env: dict[str, str]) -> int:
    return int((Path(env["HOME"]) / "search-calls").read_text())


def test_search_is_polled_until_the_index_has_the_file(stubs: dict[str, str]) -> None:
    proc = smoke_checks(stubs, hits_from=5)
    assert proc.returncode == 0, proc.stderr
    assert search_calls(stubs) == 5


def test_search_that_never_finds_the_file_fails_with_the_last_answer(
    stubs: dict[str, str],
) -> None:
    proc = smoke_checks(stubs, hits_from=0)
    assert proc.returncode == 1
    assert search_calls(stubs) == 20
    assert "did not return fid-1" in proc.stderr
    assert '"attempt": 20' in proc.stderr


def test_a_transcript_with_no_segments_fails(stubs: dict[str, str]) -> None:
    proc = smoke_checks(stubs, segments='{"segments": []}')
    assert proc.returncode == 1
    assert "no transcript segments for fid-1" in proc.stderr


def test_segments_without_a_speaker_fail_before_search(stubs: dict[str, str]) -> None:
    unlabelled = '{"segments": [{"text": "Welcome everybody"}, {"text": "thanks again"}]}'
    proc = smoke_checks(stubs, segments=unlabelled)
    assert proc.returncode == 1
    assert "no speaker in the 2 segments of fid-1" in proc.stderr
    assert not (Path(stubs["HOME"]) / "search-calls").exists()


def test_segments_the_api_labels_unknown_speaker_fail_before_search(
    stubs: dict[str, str],
) -> None:
    """The segments API fills speaker_label with "Unknown Speaker" for a segment no speaker was
    attributed to, so a label is no evidence of diarization: only a speaker_id is (pre-flight R9)."""
    unattributed = (
        '{"transcript_segments": ['
        '{"text": "Welcome everybody", "speaker_id": null, "speaker_label": "Unknown Speaker"},'
        ' {"text": "thanks again", "speaker_id": null, "speaker_label": "Unknown Speaker"}]}'
    )
    proc = smoke_checks(stubs, segments=unattributed)
    assert proc.returncode == 1
    assert "no speaker in the 2 segments of fid-1" in proc.stderr
    assert not (Path(stubs["HOME"]) / "search-calls").exists()


def _pins() -> dict[str, str]:
    pins = {}
    for line in (TESTS_DIR / "tool-versions.env").read_text().splitlines():
        if re.match(r"^[A-Z0-9_]+=", line):
            key, _, value = line.partition("=")
            pins[key] = value.strip('"')
    return pins


def test_the_node_image_pins_equal_tool_versions() -> None:
    """Dependabot rewrites the Dockerfile's FROM lines only: a bump must move tool-versions.env too."""
    pins = _pins()
    dockerfile = (TESTS_DIR / "k3s-gpu" / "Dockerfile").read_text()
    froms = re.findall(r"^FROM (\S+)", dockerfile, flags=re.M)
    assert froms == [pins["K3S_IMAGE"], pins["CUDA_BASE_IMAGE"]], froms
    plugin = (TESTS_DIR / "k3s-gpu" / "device-plugin.yaml").read_text()
    assert f"image: {pins['DEVICE_PLUGIN_IMAGE']}" in plugin
    assert pins["K3S_IMAGE"].startswith(f"rancher/k3s:{pins['K3S_TAG']}@sha256:")
    assert pins["K3S_TAG"].startswith(f"v{pins['KUBE_VERSION']}-")
