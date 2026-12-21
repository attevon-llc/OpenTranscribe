"""Every backend process of the chart gets a startup budget a slow boot survives.

A compose ``start_period`` only delays the unhealthy mark; a failed Kubernetes startup probe kills
the container (https://kubernetes.io/docs/concepts/configuration/liveness-readiness-startup-probes/).
On a node that starts every pod at once, a 20 or 40 s budget restarts a slow celery or gRPC boot
in a loop until ``helm install --wait`` gives up. Helm is not in the gate's test image, so these
render tests are ``host_venv_only``.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[4]
CHART = REPO / "deploy" / "helm" / "opentranscribe"
HELM = shutil.which("helm")
MIN_BACKEND_START_S = 120

pytestmark = [
    pytest.mark.host_venv_only,
    pytest.mark.skipif(HELM is None, reason="helm is not on PATH"),
]


def _kube_version() -> str:
    env = (REPO / "deploy" / "helm" / "tests" / "tool-versions.env").read_text()
    match = re.search(r'^KUBE_VERSION="?([0-9.]+)"?$', env, flags=re.M)
    assert match, "tool-versions.env has no KUBE_VERSION"
    return match.group(1)


@pytest.mark.parametrize("values", ["cpu-values.yaml", "gpu-values.yaml"])
def test_every_backend_container_may_take_two_minutes_to_start(values: str) -> None:
    assert HELM is not None
    out = subprocess.run(
        [HELM, "template", "ot", str(CHART), "--kube-version", _kube_version()]
        + ["-f", str(CHART / "ci" / values), "--set", "flower.enabled=true"],
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    ).stdout
    budgets: dict[str, int] = {}
    for doc in yaml.safe_load_all(out):
        if not doc or doc.get("kind") not in {"Deployment", "StatefulSet"}:
            continue
        for container in doc["spec"]["template"]["spec"]["containers"]:
            if "opentranscribe-backend" not in container["image"]:
                continue
            probe = container["startupProbe"]
            budgets[doc["metadata"]["name"]] = probe["periodSeconds"] * probe["failureThreshold"]
    assert {"ot-opentranscribe-beat", "ot-opentranscribe-internal-rpc"} <= set(budgets), budgets
    short = {name: s for name, s in budgets.items() if s < MIN_BACKEND_START_S}
    assert short == {}, f"startup budget under {MIN_BACKEND_START_S} s: {short}"
