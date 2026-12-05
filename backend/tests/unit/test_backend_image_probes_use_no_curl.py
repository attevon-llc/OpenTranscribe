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
#: The text-embeddings-* services run Hugging Face's TEI image (cpu-1.10.1 and 86-1.10.1, as
#: pinned in docker-compose.embeddings*.yml), not a backend image; both ship /usr/bin/curl
#: (checked with `command -v curl` inside each pinned digest, 2026-12-05).
CURL_IMAGES = {
    "minio",
    "opensearch",
    "text-embeddings-a",
    "text-embeddings-b",
    "text-embeddings-c",
}
# The one shape a backend-image COMPOSE healthcheck may take: the probe when the image has it,
# curl only when it does not (an images-only rollback to an image that predates the probe). An
# if/else, so a probe that fails is the answer and never falls through to curl; same URL and
# the same timeouts on both branches.
_PROBE_OR_CURL = re.compile(
    r"if \[ -f /app/scripts/http_probe\.py \]; "
    r"then exec python3 -I /app/scripts/http_probe\.py --connect-timeout 2 --max-time 4 (?P<url>\S+); "
    r"else exec curl -sf --connect-timeout 2 --max-time 4 (?P=url); fi"
)
BACKEND_IMAGE_SERVICES = ["backend", "flower", "diar-native"]
_EXEC_CURL = re.compile(
    r"\bexec\b[^|\n]*?(backend|celery[\w-]*|flower|diar-native|sidecar)\b[^|\n]*\bcurl\b",
    re.IGNORECASE,
)


@cache
def _compose_healthchecks() -> list[tuple[str, str, str]]:
    """(file, service, command): a CMD-SHELL test yields its shell string, CMD its joined argv."""
    found = []
    for path in sorted(REPO.glob("docker-compose*.yml")):
        services = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("services") or {}
        for name, service in services.items():
            test = ((service or {}).get("healthcheck") or {}).get("test")
            if isinstance(test, list) and test[:1] == ["CMD-SHELL"] and len(test) == 2:
                found.append((path.name, name, test[1]))
            elif test:
                found.append((path.name, name, " ".join(test) if isinstance(test, list) else test))
    return found


def test_compose_healthchecks_are_found_at_all() -> None:
    names = {name for _, name, _ in _compose_healthchecks()}
    assert {"backend", "flower", "diar-native", "minio", "opensearch"} <= names, names


def test_only_images_that_ship_curl_are_probed_with_it() -> None:
    """curl appears only in minio/opensearch checks or as the probe-or-curl fallback branch."""
    offenders = [
        f"{file}:{name}: {test}"
        for file, name, test in _compose_healthchecks()
        if re.search(r"\bcurl\b", test)
        and name not in CURL_IMAGES
        and not _PROBE_OR_CURL.fullmatch(test)
    ]
    assert not offenders, "\n".join(offenders)


@pytest.mark.parametrize("service", BACKEND_IMAGE_SERVICES)
def test_backend_image_compose_healthchecks_are_probe_or_curl(service: str) -> None:
    tests = [test for _, name, test in _compose_healthchecks() if name == service]
    assert tests, f"no compose healthcheck for {service}"
    assert all(_PROBE_OR_CURL.fullmatch(test) for test in tests), tests


def test_the_shape_check_rejects_a_fall_through() -> None:
    """Controls: `&&`/`||` would run curl after a FAILED probe, and a branch may not drift."""
    url = "http://localhost:8080/health/ready"
    good = (
        f"if [ -f /app/scripts/http_probe.py ]; then exec python3 -I /app/scripts/http_probe.py "
        f"--connect-timeout 2 --max-time 4 {url}; else exec curl -sf --connect-timeout 2 "
        f"--max-time 4 {url}; fi"
    )
    assert _PROBE_OR_CURL.fullmatch(good)
    fall_through = (
        f"[ -f /app/scripts/http_probe.py ] && python3 -I /app/scripts/http_probe.py {url} "
        f"|| curl -sf {url}"
    )
    assert not _PROBE_OR_CURL.fullmatch(fall_through)
    assert not _PROBE_OR_CURL.fullmatch(good.replace("curl -sf", "curl -s"))
    assert not _PROBE_OR_CURL.fullmatch(
        good.replace(
            f"curl -sf --connect-timeout 2 --max-time 4 {url}",
            "curl -sf --connect-timeout 2 --max-time 4 http://localhost:8080/health",
        )
    )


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
