"""Where a Dockerfile may live and what it is called (layout decision D8, the path rule).

Docker's own default is a file named ``Dockerfile``; a variant is told apart by its name, and
an ignore file named after a Dockerfile sits beside it and wins over the context's
``.dockerignore`` (https://docs.docker.com/build/concepts/dockerfile/,
https://docs.docker.com/build/concepts/context/). This repo's rule on top of that:

* a component's Dockerfile sits at the top of the component and is ``Dockerfile.<variant>``
  (``prod`` is the shipped image), so ``ls <component>`` shows every image it builds;
* the Dockerfile of a test image sits beside the test that uses it, as a plain ``Dockerfile``
  in ``deploy/compose/dev/<name>/`` or ``deploy/helm/tests/<name>/``;
* a ``<Dockerfile name>.dockerignore`` exists only beside the Dockerfile it is named after.

Only the path rule lives here; the content rules (pinned bases, a non-root user, used stages)
join this file later.
"""

from __future__ import annotations

import re
import subprocess
from functools import cache
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]

_COMPONENT = re.compile(r"^[^/]+/Dockerfile\.[a-z][a-z0-9-]*$")
_TEST_IMAGE = re.compile(r"^deploy/(compose/dev|helm/tests)/[^/]+/Dockerfile$")
_IGNORE_SUFFIX = ".dockerignore"

#: A Dockerfile that breaks the rule and is already scheduled to go, with the reason. An entry
#: whose file is gone fails `test_every_exemption_still_names_a_tracked_dockerfile`.
EXEMPT = {
    "frontend/ffmpeg-wasm-build/Dockerfile": (
        "the WebAssembly core build; it becomes the ffmpeg-wasm-export target of "
        "frontend/Dockerfile.prod and this file is deleted"
    ),
}


def is_dockerfile(path: str) -> bool:
    """True for a Dockerfile by name: ``Dockerfile``, ``Dockerfile.x`` or ``x.Dockerfile``."""
    name = path.rsplit("/", 1)[-1]
    if name.endswith(_IGNORE_SUFFIX):
        return False
    return name == "Dockerfile" or name.startswith("Dockerfile.") or name.endswith(".Dockerfile")


def path_finding(path: str) -> str | None:
    """Why ``path`` breaks the path rule, or None when it follows it."""
    if _COMPONENT.match(path) or _TEST_IMAGE.match(path):
        return None
    return (
        f"{path}: a Dockerfile is <component>/Dockerfile.<variant>, or a test image's "
        "Dockerfile in deploy/compose/dev/<name>/ or deploy/helm/tests/<name>/"
    )


@cache
def _tracked() -> tuple[str, ...]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout
    return tuple(out.splitlines())


@pytest.mark.unit
def test_every_dockerfile_sits_at_the_top_of_its_component() -> None:
    dockerfiles = [p for p in _tracked() if is_dockerfile(p)]
    assert len(dockerfiles) >= 8, f"the search found too few Dockerfiles: {dockerfiles}"
    findings = [f for p in dockerfiles if p not in EXEMPT and (f := path_finding(p))]
    assert not findings, "\n".join(findings)


@pytest.mark.unit
def test_every_component_with_a_dockerfile_ships_a_prod_one() -> None:
    components = {p.split("/", 1)[0] for p in _tracked() if _COMPONENT.match(p)}
    assert components, "no component Dockerfile was found"
    missing = sorted(c for c in components if f"{c}/Dockerfile.prod" not in _tracked())
    assert not missing, f"no Dockerfile.prod at the top of: {missing}"


@pytest.mark.unit
def test_every_ignore_file_sits_beside_the_dockerfile_it_is_named_after() -> None:
    tracked = set(_tracked())
    ignores = [
        p for p in tracked if p.endswith(_IGNORE_SUFFIX) and p.rsplit("/", 1)[-1] != _IGNORE_SUFFIX
    ]
    orphans = sorted(p for p in ignores if p.removesuffix(_IGNORE_SUFFIX) not in tracked)
    assert not orphans, f"ignore files with no Dockerfile beside them: {orphans}"


@pytest.mark.unit
def test_every_exemption_still_names_a_tracked_dockerfile() -> None:
    stale = sorted(set(EXEMPT) - set(_tracked()))
    assert not stale, f"remove these entries from EXEMPT, the files are gone: {stale}"
    assert all(path_finding(p) for p in EXEMPT), "an exempt file already follows the rule"


@pytest.mark.unit
@pytest.mark.parametrize(
    "path",
    [
        "engine/docker" + "/Dockerfile",
        "engine/docker" + "/Dockerfile.kernel-builder",
        "docs-site" + "/Dockerfile",
        "docker/keycloak" + "/Dockerfile",
        "backend/prod.Dockerfile",
        "backend/Dockerfile.Prod",
        "deploy/compose/dev/keycloak/Dockerfile.prod",
        "Dockerfile",
    ],
)
def test_the_rule_rejects_a_misplaced_or_misnamed_dockerfile(path: str) -> None:
    assert is_dockerfile(path)
    assert path_finding(path) is not None


@pytest.mark.unit
@pytest.mark.parametrize(
    "path",
    [
        "engine/Dockerfile.prod",
        "engine/Dockerfile.kernel-builder",
        "docs-site/Dockerfile.prod",
        "deploy/compose/dev/keycloak/Dockerfile",
        "deploy/helm/tests/smoke/Dockerfile",
    ],
)
def test_the_rule_accepts_the_two_allowed_places(path: str) -> None:
    assert is_dockerfile(path)
    assert path_finding(path) is None
