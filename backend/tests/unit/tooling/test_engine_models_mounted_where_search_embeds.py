"""Every process that embeds search text can read the engine's verified tokenizer.json.

The backend truncates search text with the tokenizer of the engine set the engine embeds with
(``services/embeddings/engine_tokenizer.py``, ``ENGINE_MODELS_ROOT``). Before this, no backend
service mounted the engine's models, so an air-gapped install had no tokenizer at all: parity never
passed and no upload was ever searchable. Search text is embedded by the API (queries, the startup
parity check) and by the workers of the ``embedding`` (chunk writes, rebuild batches), ``cpu``
(summary planes, maintenance, re-embeds), ``utility`` (the bootstrap and parity beat tick) and
``nlp`` (summaries) queues. Each mounts the engine's two model paths read-only, from the sources the
engine itself mounts (a --fresh stack's sets are links into /models/engine-shared).
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from app.core.constants.local_models import ENGINE_MODELS_ROOT

REPO = Path(__file__).resolve().parents[4]
CHART = REPO / "deploy" / "helm" / "opentranscribe"
HELM = shutil.which("helm")
EMBEDDING_QUEUES = {"embedding", "cpu", "utility", "nlp"}
TARGETS = (ENGINE_MODELS_ROOT, "/models/engine-shared")


def _compose(name: str) -> dict:
    data: dict = yaml.safe_load((REPO / name).read_text(encoding="utf-8"))
    services: dict = data["services"]
    return services


def _queues(service: dict) -> set[str]:
    match = re.search(r"\s-Q\s+(\S+)", str(service.get("command", "")))
    return set(match.group(1).split(",")) if match else set()


def _mounts(service: dict) -> dict[str, str]:
    """Target -> the whole volume string."""
    out = {}
    for volume in service.get("volumes", []) or []:
        text = str(volume)
        # A `${A:-${B}}/sub:/target:ro` source holds colons of its own: what follows its last `}` is
        # `/sub:/target[:mode]`, and a plain `name:/target` has none.
        out[text.rsplit("}", 1)[-1].split(":")[1]] = text
    return out


def _source(mount: str) -> str:
    return mount.rsplit(":", 2)[0] if mount.endswith(":ro") else mount.rsplit(":", 1)[0]


@pytest.mark.unit
def test_every_service_that_embeds_mounts_the_engine_models_read_only() -> None:
    services = _compose("docker-compose.yml")
    engine = _mounts(services["ot-engine"])
    embedders = ["backend"] + sorted(
        n for n, s in services.items() if _queues(s) & EMBEDDING_QUEUES
    )
    assert {"celery-embedding-worker", "celery-cpu-worker", "celery-nlp-worker"} <= set(embedders)
    for name in embedders:
        mounts = _mounts(services[name])
        for target in TARGETS:
            assert target in mounts, f"{name} does not mount {target}"
            assert mounts[target].endswith(f"{target}:ro"), f"{name}: {target} is not read-only"
            assert _source(mounts[target]) == _source(engine[target]), (name, target)


def _needs_helm(test):
    test = pytest.mark.skipif(HELM is None, reason="helm is not on PATH")(test)
    return pytest.mark.host_venv_only(test)


def _render(*args: str) -> list[dict]:
    assert HELM is not None
    versions = (REPO / "deploy" / "helm" / "tests" / "tool-versions.env").read_text()
    kube = re.search(r'^KUBE_VERSION="?([0-9.]+)"?$', versions, flags=re.M)
    assert kube
    out = subprocess.run(
        [HELM, "template", "ot", str(CHART), "--kube-version", kube.group(1), *args],
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    ).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def _pods(docs: list[dict]) -> dict[str, dict]:
    return {
        d["metadata"]["labels"]["app.kubernetes.io/component"]: d["spec"]["template"]["spec"]
        for d in docs
        if d["kind"] == "Deployment"
    }


def _engine_mounts(pod: dict) -> dict[str, dict]:
    container = next(c for c in pod["containers"] if c["name"] in ("api", "worker"))
    return {
        m["mountPath"]: m for m in container.get("volumeMounts", []) if m["mountPath"] in TARGETS
    }


@_needs_helm
@pytest.mark.unit
@pytest.mark.parametrize("shared", [False, True], ids=["one-claim", "shared-claim"])
def test_the_chart_mounts_the_engine_models_where_search_embeds(shared: bool) -> None:
    args = ["--set", "testSecret.create=true"]
    if shared:
        args += ["--set", "engine.models.sharedExistingClaim=provisioned-models"]
    pods = _pods(_render(*args))
    for component in ("api", "worker-cpu", "worker-nlp", "worker-embedding"):
        mounts = _engine_mounts(pods[component])
        own = mounts.get(ENGINE_MODELS_ROOT)
        assert own is not None, component
        assert (own["name"], own.get("subPath"), own.get("readOnly")) == ("models", "engine", True)
        if shared:
            link_target = mounts.get("/models/engine-shared")
            assert link_target is not None, component
            assert (link_target["name"], link_target.get("readOnly")) == ("models-shared", True)
            claims = {
                v["name"]: v["persistentVolumeClaim"]["claimName"]
                for v in pods[component]["volumes"]
                if "persistentVolumeClaim" in v
            }
            assert claims["models-shared"] == "provisioned-models", component
        else:
            assert "/models/engine-shared" not in mounts, component
