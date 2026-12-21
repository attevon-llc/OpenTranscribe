"""deploy/helm/tests/check_parity.py on fixtures: no Helm and no Docker on the path."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / "deploy" / "helm" / "tests" / "check_parity.py"
PG = "postgres:17.12-alpine@sha256:" + "a" * 64
INIT = 'set -eu\nif [ ! -s "$$secret" ]; then\n  echo hi > "$$secret"\nfi\n'
CHART_INIT = (
    '#!/bin/sh\n# header\nset -eu\nif [ ! -s "$secret" ]; then\n    echo hi >"$secret"\nfi\n'
)


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_parity", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_parity"] = module
    spec.loader.exec_module(module)
    return module


parity = _load()


def _workload(component: str, *images: str, kind: str = "Deployment") -> dict:
    return {
        "kind": kind,
        "metadata": {
            "name": f"ot-{component}",
            "labels": {"app.kubernetes.io/component": component},
        },
        "spec": {"template": {"spec": {"containers": [{"name": "c", "image": i} for i in images]}}},
    }


def _fixture() -> tuple[str, dict]:
    docs = [
        _workload("postgres", f"docker.io/library/{PG}", kind="StatefulSet"),
        _workload("api", "docker.io/davidamacey/opentranscribe-backend:v1.2.3"),
        {"kind": "Service", "metadata": {"name": "backend"}},
    ]
    compose = {
        "services": {
            "postgres": {"image": PG},
            "backend": {"image": "davidamacey/opentranscribe-backend:latest"},
            "migrate": {"image": "davidamacey/opentranscribe-backend:latest"},
            "minio-init": {"image": "x", "entrypoint": ["/bin/sh", "-c", INIT]},
        }
    }
    return yaml.safe_dump_all(docs), compose


def test_parity_holds_on_the_fixture() -> None:
    rendered, compose = _fixture()
    assert parity.check(rendered, compose, "v1.2.3", CHART_INIT) == []


def test_a_service_with_no_workload_and_no_exemption_fails() -> None:
    rendered, compose = _fixture()
    compose["services"]["new-sidecar"] = {"image": "busybox:1"}
    assert parity.check(rendered, compose, "v1.2.3", CHART_INIT) == [
        "new-sidecar: no workload and no exemption"
    ]


def test_a_missing_workload_fails() -> None:
    _, compose = _fixture()
    rendered = yaml.safe_dump_all([_workload("postgres", PG, kind="StatefulSet")])
    assert parity.check(rendered, compose, "v1.2.3", CHART_INIT) == [
        "backend: the chart renders no workload 'api'"
    ]


def test_a_different_third_party_image_fails() -> None:
    rendered, compose = _fixture()
    compose["services"]["postgres"]["image"] = "postgres:18-alpine@sha256:" + "b" * 64
    findings = parity.check(rendered, compose, "v1.2.3", CHART_INIT)
    assert len(findings) == 1 and findings[0].startswith("postgres: postgres:18-alpine"), findings


def test_a_first_party_tag_other_than_version_fails() -> None:
    rendered, compose = _fixture()
    findings = parity.check(rendered, compose, "v9.9.9", CHART_INIT)
    assert findings == ["backend: davidamacey/opentranscribe-backend tag ['v1.2.3'] is not v9.9.9"]


def test_a_first_party_repository_mismatch_fails() -> None:
    rendered, compose = _fixture()
    compose["services"]["backend"]["image"] = "davidamacey/opentranscribe-backend-lite:latest"
    findings = parity.check(rendered, compose, "v1.2.3", CHART_INIT)
    assert findings == [
        "backend: no davidamacey/opentranscribe-backend-lite image in workload 'api'"
    ]


def test_an_edited_init_script_fails_but_whitespace_does_not() -> None:
    rendered, compose = _fixture()
    reflowed = CHART_INIT.replace(">", " > ").replace("    ", "\t")
    assert parity.check(rendered, compose, "v1.2.3", reflowed) == []
    edited = CHART_INIT.replace("echo hi", "echo bye")
    assert parity.check(rendered, compose, "v1.2.3", edited) == [
        "minio-init: files/minio-init.sh differs from the compose entrypoint"
    ]


def test_the_chart_init_script_matches_the_compose_entrypoint() -> None:
    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text())
    script = (REPO / "deploy/helm/opentranscribe/files/minio-init.sh").read_text()
    entry = compose["services"]["minio-init"]["entrypoint"][-1].replace("$$", "$")
    assert parity.shell_words(entry) == parity.shell_words(script)


LINK_FN = """engine_link_shared_models() {
    local dir="$1" shared="$2"
    # a comment
    ln -s "/models/engine-shared/x" "$dir/x"
}
"""


def test_the_chart_link_script_runs_the_compose_linking_function() -> None:
    chart = (REPO / "deploy/helm/opentranscribe/files/link-shared-models.sh").read_text()
    overlay = (REPO / "scripts/lib/engine-overlay.sh").read_text()
    assert parity.shell_function(overlay, parity.LINK_FUNCTION), (
        "engine-overlay.sh lost the function"
    )
    assert parity.check_link_models(chart, overlay) == []


def test_an_edited_link_function_fails_but_whitespace_and_comments_do_not() -> None:
    overlay = f"#!/bin/bash\nother() {{\n    :\n}}\n{LINK_FN}tail() {{\n    :\n}}\n"
    reflowed = "#!/bin/bash\n# header\n" + LINK_FN.replace("    ", "\t").replace(
        "# a comment", "# b"
    )
    assert parity.check_link_models(reflowed + "main\n", overlay) == []
    edited = LINK_FN.replace("ln -s", "ln -sf")
    assert parity.check_link_models(edited, overlay) == [
        "link-models: files/link-shared-models.sh engine_link_shared_models differs from"
        " engine-overlay.sh"
    ]
    assert parity.check_link_models("main\n", overlay) == [
        "link-models: engine_link_shared_models is missing from the chart script or"
        " engine-overlay.sh"
    ]


@pytest.mark.parametrize(
    ("ref", "want"),
    [
        ("docker.io/library/redis:8", "redis:8"),
        ("docker.io/a/b:1", "a/b:1"),
        ("ghcr.io/a/b:1", "ghcr.io/a/b:1"),
    ],
)
def test_default_registry_prefix_is_normalised(ref: str, want: str) -> None:
    assert parity.normalise_image(ref) == want


def test_main_exit_codes(tmp_path: Path) -> None:
    import json

    rendered, compose = _fixture()
    (tmp_path / "r.yaml").write_text(rendered)
    (tmp_path / "c.json").write_text(json.dumps(compose))
    (tmp_path / "init.sh").write_text(CHART_INIT)
    args = [
        "--rendered",
        str(tmp_path / "r.yaml"),
        "--compose",
        str(tmp_path / "c.json"),
        "--minio-init",
        str(tmp_path / "init.sh"),
        "--link-models",
        str(REPO / "deploy/helm/opentranscribe/files/link-shared-models.sh"),
        "--engine-overlay",
        str(REPO / "scripts/lib/engine-overlay.sh"),
    ]
    assert parity.main([*args, "--version", "v1.2.3"]) == 0
    assert parity.main([*args, "--version", "v0.0.1"]) == 1
