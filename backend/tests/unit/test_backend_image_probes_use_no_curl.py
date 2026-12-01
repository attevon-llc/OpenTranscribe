"""Nothing probes a backend-image container with curl: the backend images ship none.

curl was dropped from the backend images (it was only there for healthchecks and carried
CRITICAL CVEs Debian will not fix). A curl probe left behind does not fail loudly: a compose
healthcheck reports the service unhealthy forever, which blocks every `service_healthy`
dependant, and a `docker exec ... curl` in a script reads as "service down". The stdlib
replacement is backend/scripts/http_probe.py (its behaviour: test_http_probe.py).
"""

from __future__ import annotations

import importlib.util
import re
from functools import cache
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location(
    "image_parity", REPO / "scripts" / "release" / "image_parity.py"
)
assert _spec and _spec.loader
image_parity = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(image_parity)
BACKEND_DOCKERFILES = ["Dockerfile.prod", "Dockerfile.lite", "Dockerfile.blackwell"]
# Third-party images that ship their own curl and are probed with it.
CURL_IMAGES = {"minio", "opensearch"}
_EXEC_CURL = re.compile(
    r"\bexec\b[^|\n]*?(backend|celery[\w-]*|flower|diar-native|sidecar)\b[^|\n]*\bcurl\b",
    re.IGNORECASE,
)


@cache
def _compose_healthchecks() -> list[tuple[str, str, str]]:
    found = []
    for path in sorted(REPO.glob("docker-compose*.yml")):
        services = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("services") or {}
        for name, service in services.items():
            test = ((service or {}).get("healthcheck") or {}).get("test")
            if test:
                found.append((path.name, name, " ".join(test) if isinstance(test, list) else test))
    return found


def test_compose_healthchecks_are_found_at_all() -> None:
    names = {name for _, name, _ in _compose_healthchecks()}
    assert {"backend", "flower", "diar-native", "minio", "opensearch"} <= names, names


def test_only_images_that_ship_curl_are_probed_with_it() -> None:
    offenders = [
        f"{file}:{name}: {test}"
        for file, name, test in _compose_healthchecks()
        if re.search(r"\bcurl\b", test) and name not in CURL_IMAGES
    ]
    assert not offenders, "\n".join(offenders)


@pytest.mark.parametrize("service", ["backend", "flower", "diar-native"])
def test_backend_image_services_use_the_stdlib_probe(service: str) -> None:
    tests = [test for _, name, test in _compose_healthchecks() if name == service]
    assert tests and all("/app/scripts/http_probe.py" in test for test in tests), tests


def test_the_probe_is_not_dockerignored() -> None:
    """backend/.dockerignore drops scripts/ except named files; a probe left out of the image
    turns every healthcheck that runs it into "unhealthy forever" (the issue #631 shape)."""
    rules = image_parity.load_dockerignore(
        (REPO / "backend" / ".dockerignore").read_text(encoding="utf-8")
    )
    assert image_parity.is_ignored("scripts/some_other_script.py", rules), "control"
    assert not image_parity.is_ignored("scripts/http_probe.py", rules)


@pytest.mark.parametrize("name", BACKEND_DOCKERFILES)
def test_dockerfile_healthcheck_uses_the_stdlib_probe(name: str) -> None:
    text = re.sub(r"\\\n", " ", (REPO / "backend" / name).read_text(encoding="utf-8"))
    checks = [ln for ln in text.splitlines() if ln.strip().startswith("HEALTHCHECK")]
    assert len(checks) == 1, checks
    assert "/app/scripts/http_probe.py" in checks[0]
    assert not re.search(r"\bcurl\b", checks[0]), checks[0]


@cache
def _probe_call_sites() -> list[Path]:
    roots = [REPO / "opentr.sh", REPO / "opentranscribe.sh"]
    for pattern in ("scripts/**/*.sh", "docs/**/*.md", "docs-site/docs/**/*.md"):
        roots.extend(REPO.glob(pattern))
    return roots


def test_no_script_or_doc_execs_curl_inside_a_backend_container() -> None:
    files = _probe_call_sites()
    assert len(files) > 50, "the scan found almost nothing to scan"
    offenders = [
        f"{path.relative_to(REPO)}:{n}: {line.strip()}"
        for path in files
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _EXEC_CURL.search(line)
    ]
    assert not offenders, "\n".join(offenders)
