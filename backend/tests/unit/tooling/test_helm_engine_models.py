"""The chart's link-models init container (defect D-049): rendered by Helm, and its script on disk.

The engine serves only from ``/models/engine`` (``engine/config/defaults.toml`` ``models_root``). In
the chart that is the writable models claim; the provisioned sets arrive read-only at
``/models/engine-shared``. Without the links the engine never turns ready and ``helm install
--wait`` times out. The render tests run the host's ``helm template`` (no cluster); the script tests
run ``files/link-shared-models.sh`` with bash on temporary directories. Helm is not in the gate's
test image, so the render tests are ``host_venv_only`` (the host venv and CI's runner have it).
"""

from __future__ import annotations

import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[4]
CHART = REPO / "deploy" / "helm" / "opentranscribe"
SCRIPT = CHART / "files" / "link-shared-models.sh"
HELM = shutil.which("helm")
REQUIRED = ("speakrs", "whisper-native", "embed-minilm-l6", "punkt-tab")
MARKER = '{"schema": 1, "sets": {"diar": {"revision": "abc"}}}\n'

TOOL_VERSIONS = REPO / "deploy" / "helm" / "tests" / "tool-versions.env"


def _needs_helm(test):
    """Deselected by the container gate; on a host without helm the skip says why."""
    test = pytest.mark.skipif(HELM is None, reason="helm is not on PATH")(test)
    return pytest.mark.host_venv_only(test)


def _kube_version() -> str:
    match = re.search(r'^KUBE_VERSION="?([0-9.]+)"?$', TOOL_VERSIONS.read_text(), flags=re.M)
    assert match, "tool-versions.env has no KUBE_VERSION"
    return match.group(1)


def _render(*args: str) -> list[dict]:
    assert HELM is not None
    out = subprocess.run(
        [HELM, "template", "ot", str(CHART), "--kube-version", _kube_version(), *args],
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    ).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def _engine_pod(docs: list[dict]) -> dict:
    (engine,) = [
        d
        for d in docs
        if d["kind"] == "Deployment"
        and d["metadata"]["labels"].get("app.kubernetes.io/component") == "engine"
    ]
    pod: dict = engine["spec"]["template"]["spec"]
    return pod


def _init(pod: dict, name: str) -> dict | None:
    return next((c for c in pod.get("initContainers", []) if c["name"] == name), None)


@_needs_helm
@pytest.mark.parametrize("leg", ["cpu", "gpu"])
def test_link_models_runs_first_as_the_engine_user_and_writes_only_the_models_claim(
    leg: str,
) -> None:
    docs = _render("-f", str(CHART / "ci" / f"{leg}-values.yaml"))
    pod = _engine_pod(docs)
    assert [c["name"] for c in pod["initContainers"]] == ["link-models", "archive-credentials"]
    init = _init(pod, "link-models")
    assert init is not None
    engine = next(c for c in pod["containers"] if c["name"] == "engine")
    assert init["image"] == engine["image"], "the script needs the engine image's bash"
    assert init["command"][:2] == ["/bin/bash", "/scripts/link-shared-models.sh"]

    sec = pod["securityContext"]
    assert (sec["runAsUser"], sec["runAsGroup"], sec["runAsNonRoot"]) == (1000, 999, True)
    assert "runAsUser" not in init.get("securityContext", {}), "must inherit 1000:999"
    csec = init["securityContext"]
    assert csec["readOnlyRootFilesystem"] is True
    assert csec["allowPrivilegeEscalation"] is False
    assert csec["capabilities"]["drop"] == ["ALL"]

    mounts = {m["mountPath"]: m for m in init["volumeMounts"]}
    writable = [m for m in init["volumeMounts"] if not m.get("readOnly")]
    engine_models = next(m for m in engine["volumeMounts"] if m["mountPath"] == "/models/engine")
    assert writable == [engine_models], "it may write only where the engine serves from"
    assert mounts["/models/engine-shared"] == {
        "name": "models-shared",
        "mountPath": "/models/engine-shared",
        "readOnly": True,
    }
    assert mounts["/scripts"]["readOnly"] is True

    volumes = {v["name"]: v for v in pod["volumes"]}
    assert volumes["models-shared"]["persistentVolumeClaim"] == {
        "claimName": "ot-models-ro",
        "readOnly": True,
    }
    cm_name = volumes[mounts["/scripts"]["name"]]["configMap"]["name"]
    (cm,) = [d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == cm_name]
    assert cm["data"]["link-shared-models.sh"] == SCRIPT.read_text()

    env = {e["name"]: e["value"] for e in init["env"]}
    assert env["OT_LINK_REQUIRED_SETS"].split() == list(REQUIRED)


@_needs_helm
@pytest.mark.parametrize(
    "args",
    [
        ["--set", "existingSecret=ot-secrets"],
        ["-f", str(CHART / "ci" / "cpu-values.yaml"), "--set", "engine.models.linkShared=false"],
    ],
    ids=["no-shared-claim", "switched-off"],
)
def test_no_link_models_without_a_shared_claim_or_with_the_switch_off(args: list[str]) -> None:
    docs = _render(*args)
    pod = _engine_pod(docs)
    assert _init(pod, "link-models") is None
    assert _init(pod, "archive-credentials") is not None, "the other init container must stay"
    assert not [d for d in docs if d["metadata"]["name"].endswith("-engine-link-models")]


@_needs_helm
def test_the_smoke_reads_the_admin_password_from_the_secret_the_ci_values_render() -> None:
    docs = _render("-f", str(CHART / "ci" / "cpu-values.yaml"))
    secrets = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Secret"}
    assert "INITIAL_ADMIN_PASSWORD" in secrets["ot-opentranscribe-test"]["stringData"]
    cluster = (REPO / "deploy" / "helm" / "tests" / "lib" / "cluster.sh").read_text()
    assert 'HT_SECRET="$HT_RELEASE-opentranscribe-test"' in cluster


def _shared(tmp_path: Path, sets: tuple[str, ...] = REQUIRED, marker: str = MARKER) -> Path:
    shared = tmp_path / "shared"
    for name in (*sets, "tune", "cuda-cache"):
        (shared / name / "rev").mkdir(parents=True)
    (shared / "engine-provision.json").write_text(marker)
    (shared / "licences").mkdir()
    (shared / "licences" / "acceptances.jsonl").write_text('{"set":"a"}\n{"set":"b"}\n')
    return shared


def _link(dest: Path, shared: Path, required: str = " ".join(REQUIRED)):
    dest.mkdir(exist_ok=True)
    return subprocess.run(
        ["bash", str(SCRIPT), str(dest), str(shared)],
        env={"PATH": "/usr/bin:/bin", "OT_LINK_REQUIRED_SETS": required},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _read_only(path: Path) -> None:
    for p in [path, *path.rglob("*")]:
        p.chmod(p.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def test_every_set_is_linked_and_nothing_is_written_to_the_shared_claim(tmp_path: Path) -> None:
    shared = _shared(tmp_path)
    _read_only(shared)
    dest = tmp_path / "dest"
    proc = _link(dest, shared)
    assert proc.returncode == 0, proc.stderr
    for name in REQUIRED:
        assert (dest / name).is_symlink()
        assert str((dest / name).readlink()) == f"/models/engine-shared/{name}"
    assert not (dest / "tune").exists() and not (dest / "cuda-cache").exists()
    assert (dest / "engine-provision.json").read_text() == MARKER
    log = (dest / "licences" / "acceptances.jsonl").read_text()
    assert log == '{"set":"a"}\n{"set":"b"}\n'

    again = _link(dest, shared)
    assert again.returncode == 0, again.stderr
    assert (dest / "licences" / "acceptances.jsonl").read_text() == log, "a rerun appended"


def test_a_missing_required_set_fails_and_names_it(tmp_path: Path) -> None:
    shared = _shared(tmp_path, sets=("speakrs", "whisper-native", "punkt-tab"))
    proc = _link(tmp_path / "dest", shared)
    assert proc.returncode == 1
    assert "no set: embed-minilm-l6." in proc.stderr
    assert "download-models.sh" in proc.stderr


def test_a_cache_with_no_verified_set_fails(tmp_path: Path) -> None:
    shared = _shared(tmp_path, marker='{"schema": 1, "sets": {}}\n')
    proc = _link(tmp_path / "dest", shared)
    assert proc.returncode == 1
    assert "no verified set" in proc.stderr


def test_an_unmounted_shared_claim_fails(tmp_path: Path) -> None:
    proc = _link(tmp_path / "dest", tmp_path / "absent")
    assert proc.returncode == 1
    assert "is not mounted" in proc.stderr
