"""``scripts/guards/audit-route-coverage.py`` resolves the URL shapes the backend tests really use (G8).

Each case is a test-source snippet and the route it must (or must not) cover. The first five
are the shapes that read as "no test" before: an f-string whose base is a fixture value, a
partly parametrised last segment, a URL helper called with a literal, a route table walked by
``client.request`` and a constant imported from a fixture module. Each has a twin that must stay
uncovered so the fix cannot be "achieved" by matching everything.
"""

from __future__ import annotations

import collections
import importlib.util
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "guards" / "audit-route-coverage.py"

pytestmark = pytest.mark.unit


def _load():
    spec = importlib.util.spec_from_file_location("_audit_route_coverage_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


audit = _load()


def _covered(method: str, path: str, source: str, backend: Path | None = None) -> bool:
    kwargs = {} if backend is None else {"backend": backend}
    evidence = collections.defaultdict(list)
    for item in audit._evidence_from_source(source, **kwargs):
        evidence[len(item[1])].append(item)
    return bool(audit._covered(method, path, evidence))


HLS = "/api/files/{file_uuid}/hls/{token}"

CASES = [
    (
        "a fixture-built base reaches a literal tail",
        "GET",
        f"{HLS}/main.m3u8",
        'client.get(f"{base}/main.m3u8")',
        True,
    ),
    (
        "...only for its own method",
        "POST",
        f"{HLS}/main.m3u8",
        'client.get(f"{base}/main.m3u8")',
        False,
    ),
    (
        "...only for its own literal tail",
        "GET",
        f"{HLS}/init.mp4",
        'client.get(f"{base}/main.m3u8")',
        False,
    ),
    (
        "a base with an all-wildcard tail names nothing",
        "GET",
        f"{HLS}/main.m3u8",
        'client.get(f"{base}/{name}")',
        False,
    ),
    (
        "a looped tail resolves from its table",
        "GET",
        f"{HLS}/init.mp4",
        'for p in ("main.m3u8", "init.mp4"):\n    client.get(f"{base}/{p}")',
        True,
    ),
    (
        "a part-parameter segment accepts a concrete one",
        "GET",
        f"{HLS}/seg/{{number}}.m4s",
        'client.get(f"{base}/seg/3.m4s")',
        True,
    ),
    (
        "...but not a different extension",
        "GET",
        f"{HLS}/seg/{{number}}.m4s",
        'client.get(f"{base}/seg/3.mp4")',
        False,
    ),
    (
        "a URL helper called with a literal",
        "PUT",
        "/api/privacy/profiles/{profile_uuid}/restriction",
        'def _url(p, tail):\n    return f"/api/privacy/profiles/{p.uuid}/{tail}"\n'
        'client.put(_url(profile, "restriction"))',
        True,
    ),
    (
        "...and with another literal it covers the other route",
        "PUT",
        "/api/privacy/profiles/{profile_uuid}/restriction",
        'def _url(p, tail):\n    return f"/api/privacy/profiles/{p.uuid}/{tail}"\n'
        'client.put(_url(profile, "withdraw-consent"))',
        False,
    ),
    (
        "an attribute of the test class",
        "POST",
        "/api/admin/local-models/licence-acceptances",
        'URL = "/api/admin/local-models"\nclass T:\n    ACCEPT = f"{URL}/licence-acceptances"\n'
        "    def t(self, client):\n        client.post(self.ACCEPT)",
        True,
    ),
    (
        "a route table walked by request, row by row",
        "DELETE",
        "/api/files/{file_uuid}/cache",
        "class Route:\n    name: str\n    method: str\n    path: str\n"
        'ROUTES = [Route("a", "POST", "/api/files/{f}/x"), Route("b", "DELETE", "/api/files/{f}/cache")]\n'
        "def call(actor, route, f):\n    url = route.path.format(f=f)\n"
        "    return actor.request(route.method, url)",
        True,
    ),
    (
        "...a row's method is not lent to another row's path",
        "DELETE",
        "/api/files/{file_uuid}/x",
        "class Route:\n    name: str\n    method: str\n    path: str\n"
        'ROUTES = [Route("a", "POST", "/api/files/{f}/x"), Route("b", "DELETE", "/api/files/{f}/cache")]\n'
        "def call(actor, route, f):\n    url = route.path.format(f=f)\n"
        "    return actor.request(route.method, url)",
        False,
    ),
]


@pytest.mark.parametrize(
    ("why", "method", "path", "source", "expected"), CASES, ids=[c[0] for c in CASES]
)
def test_the_matcher_reads_the_shape(why, method, path, source, expected):
    assert _covered(method, path, source) is expected, why


def test_a_constant_imported_from_a_fixture_module_resolves(tmp_path):
    fixtures = tmp_path / "tests" / "fixtures"
    fixtures.mkdir(parents=True)
    (fixtures / "paths.py").write_text('ADMIN_PURGE = "/api/admin/privacy-policy/purge"\n')
    source = (
        "from tests.fixtures.paths import ADMIN_PURGE\n"
        "def t(client):\n    client.post(ADMIN_PURGE, json={})\n"
    )
    assert _covered("POST", "/api/admin/privacy-policy/purge", source, tmp_path)
    assert not _covered("GET", "/api/admin/privacy-policy/purge", source, tmp_path)
