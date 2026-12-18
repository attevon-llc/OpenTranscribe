"""``--fresh`` must isolate the docker IMAGE TAG a dev build writes to, not just the
compose project, named volumes, ports and container_names.

Reproduced live twice: ``./opentr.sh start dev --fresh <name>`` builds through
``deploy/compose/dev/docker-compose.dev.yml``, which hard-coded a bare ``opentranscribe-backend:latest``
(and ``-frontend``/``-docs``) for every dev service. The build can be **implicit** — an
unbuilt ``--with-*`` overlay (e.g. ``--with-diar-native``) triggers one with no ``--build``
flag given. Because the tag string is shared across every compose PROJECT on the host, a
fresh-project build re-tags the SAME ``:latest`` the MAIN dev stack's already-running
containers are pinned to by image ID. Docker resolves running containers to that ID and
they are unaffected, so the hazard is invisible until the next
``./opentr.sh restart-backend`` on the main stack, which then silently picks up the fresh
branch's code. Measured: control image ``30013f376fdb`` -> branch build ``dd96d1584629``
under ``:latest``.

This is the same family the repo already guards for aux overlays
(``test_opentr_fresh_aux_isolation.py``, issue #347) and container name/DB scoping
(``test_opentr_stop_container_scoping.py``, issue #693): a shared namespace that
``--fresh`` claims to isolate but a specific plane of which slips through.

Fix: ``deploy/compose/dev/docker-compose.dev.yml``'s backend/frontend/docs ``image:`` keys interpolate
``${OT_DEV_IMAGE_TAG:-latest}``; ``opentr.sh``'s ``--fresh`` block exports
``OT_DEV_IMAGE_TAG="$FRESH_PROJECT"`` (e.g. ``otfresh-tagiso``) before any build/up, and the
diar-native dev-default mirrors the same variable so the sidecar it may build stays paired
with the same tag as the workers it serves. The non-fresh path explicitly resets it to
``"latest"`` (not merely leaving it unset) — an ``OT_DEV_IMAGE_TAG`` inherited from a prior
fresh shell session, a CI job, or a wrapper script must not silently carry over into a plain
``start dev`` and point it at a stale fresh tag instead of the shared ``:latest``.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._opentr_source import opentr_text
from tests.unit.tooling._opentr_stubbed import make_port_probe

REPO_ROOT = Path(__file__).resolve().parents[4]
OPENTR = REPO_ROOT / "opentr.sh"
OVERRIDE = REPO_ROOT / "deploy/compose/dev/docker-compose.dev.yml"

pytestmark = pytest.mark.skipif(
    not OPENTR.exists(), reason="opentr.sh not present in this checkout"
)


@pytest.fixture(scope="module")
def opentr_source() -> str:
    return opentr_text()


@pytest.fixture(scope="module")
def override_source() -> str:
    return OVERRIDE.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# Static: no hard-coded shared tag left in the dev override
# --------------------------------------------------------------------------- #


def _image_lines(text: str) -> list[str]:
    return [
        line.strip() for line in text.splitlines() if re.match(r"\s*image:\s*opentranscribe-", line)
    ]


def test_no_dev_override_image_line_hardcodes_latest(override_source):
    """Every backend/frontend/docs ``image:`` line must key off ``OT_DEV_IMAGE_TAG``.

    A bare ``:latest`` here is exactly the defect: any project's build recreates the
    literal tag every other project's already-running containers are pinned to.
    """
    lines = _image_lines(override_source)
    assert lines, (
        "expected image: lines for backend/frontend/docs in deploy/compose/dev/docker-compose.dev.yml"
    )
    bad = [line for line in lines if "OT_DEV_IMAGE_TAG" not in line]
    assert not bad, (
        f"these deploy/compose/dev/docker-compose.dev.yml image lines hard-code a shared tag instead of "
        f"interpolating ${{OT_DEV_IMAGE_TAG:-latest}}: {bad}"
    )


def _services(path: Path) -> dict[str, dict]:
    yaml = pytest.importorskip("yaml", reason="PyYAML parses the compose file")
    return dict(yaml.safe_load(path.read_text(encoding="utf-8")).get("services") or {})


def test_dev_override_pins_the_image_of_every_backend_based_service():
    """Must-fire control: the set of pinned services is derived, not counted by hand.

    The base compose file gives a backend-image service neither ``image:`` nor ``build:``
    (frontend and docs are the two non-backend ones among them; postgres, minio, redis,
    opensearch and ot-engine name an upstream image). The override must give every one of
    them, migrate included, a backend ``image:`` line, and no other service.
    """
    expected = {
        name
        for name, service in _services(REPO_ROOT / "docker-compose.yml").items()
        if "image" not in service and name not in {"frontend", "docs"}
    }
    pinned = {
        name
        for name, service in _services(OVERRIDE).items()
        if str(service.get("image", "")).startswith("opentranscribe-backend:")
    }
    assert expected, "the base compose file lists no backend-based service; the derivation broke"
    assert pinned == expected, (
        f"dev override backend image lines differ from the backend-based services: "
        f"missing {sorted(expected - pinned)}, unexpected {sorted(pinned - expected)}"
    )


def test_the_hardcoded_tag_scanner_would_notice_a_regression():
    """Must-fire control for ``_image_lines``/the bad-line filter itself."""
    regressed = "services:\n  backend:\n    image: opentranscribe-backend:latest\n"
    fixed = "services:\n  backend:\n    image: opentranscribe-backend:${OT_DEV_IMAGE_TAG:-latest}\n"

    def bad_lines(text: str) -> list[str]:
        return [line for line in _image_lines(text) if "OT_DEV_IMAGE_TAG" not in line]

    assert bad_lines(regressed) == ["image: opentranscribe-backend:latest"]
    assert bad_lines(fixed) == []


# --------------------------------------------------------------------------- #
# Static: opentr.sh's --fresh block actually exports the var
# --------------------------------------------------------------------------- #


def test_fresh_block_exports_ot_dev_image_tag_pinned_to_the_fresh_project(opentr_source):
    """The export must exist, and must be unconditional (``=`` not ``:-``) — an ambient
    leftover ``OT_DEV_IMAGE_TAG`` from a previous fresh shell session must not survive
    into a different fresh deployment."""
    assert 'export OT_DEV_IMAGE_TAG="$FRESH_PROJECT"' in opentr_source, (
        "opentr.sh's --fresh block must export OT_DEV_IMAGE_TAG=$FRESH_PROJECT so a fresh "
        "build never writes the shared opentranscribe-backend:latest tag"
    )


def test_ot_dev_image_tag_export_sits_in_the_same_block_as_compose_project_name(opentr_source):
    """Anchors the export to the *fresh* code path, not merely present anywhere in the
    file — a stray export elsewhere (e.g. only in rebuild-backend) would not isolate the
    tag for a plain ``start dev --fresh``."""
    anchor = 'export COMPOSE_PROJECT_NAME="$FRESH_PROJECT"'
    idx = opentr_source.index(anchor)
    # The two exports are adjacent lines in the --fresh block (see start_app).
    window = opentr_source[idx : idx + 1200]
    assert 'export OT_DEV_IMAGE_TAG="$FRESH_PROJECT"' in window, (
        "OT_DEV_IMAGE_TAG must be exported alongside COMPOSE_PROJECT_NAME in the --fresh "
        "block, not somewhere unrelated"
    )


def test_the_fresh_engine_image_is_scoped_to_the_deployment_too(opentr_source):
    """The engine image a fresh deployment builds must not re-tag the main stack's either:
    engine_fresh_pin pins OT_ENGINE_IMAGE to the deployment's own tag."""
    lib = (OPENTR.parent / "scripts" / "lib" / "engine-overlay.sh").read_text(encoding="utf-8")
    assert 'OT_ENGINE_IMAGE="${OT_ENGINE_IMAGE:-opentranscribe-engine:otfresh-' in lib
    assert 'engine_fresh_pin "$FRESH_NAME"' in opentr_source


# --------------------------------------------------------------------------- #
# Dynamic: run the real script, prove the resolved value differs by path
# --------------------------------------------------------------------------- #

#: No GPU on the test host, whatever the real host has.
NVIDIA_SMI_STUB = "#!/bin/bash\nexit 1\n"

#: Enough of `docker` for detect_and_configure_hardware / port-probe helpers to get
#: through --dry-run without touching a daemon. `--dry-run` itself never calls docker,
#: but code upstream of it (hardware detection, `docker info`) does.
DOCKER_STUB = r"""#!/bin/bash
case "$1" in
  info)
    echo "Runtimes: runc"
    exit 0
    ;;
  ps)
    exit 0
    ;;
  volume)
    exit 0
    ;;
  image)
    exit 1
    ;;
esac
exit 0
"""

BASE_OVERLAYS = (
    "docker-compose.yml",
    "deploy/compose/dev/docker-compose.dev.yml",
    "deploy/compose/docker-compose.gpu.yml",
    "deploy/compose/docker-compose.nas.yml",
)


def _make_checkout(tmp_path: Path) -> Path:
    checkout = tmp_path / "checkout"
    checkout.mkdir(parents=True)
    # Every library opentr.sh sources, read-only: a dry run writes nothing under scripts/.
    (checkout / "scripts").symlink_to(OPENTR.parent / "scripts")
    for name in BASE_OVERLAYS:
        (checkout / name).parent.mkdir(parents=True, exist_ok=True)
        (checkout / name).write_text("services: {}\n", encoding="utf-8")
    (checkout / "VERSION").write_text("0.0.0-test\n", encoding="utf-8")
    shutil.copy2(OPENTR, checkout / "opentr.sh")
    (checkout / "opentr.sh").chmod(0o755)
    return checkout


def _make_stubs(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "stubbin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(DOCKER_STUB, encoding="utf-8")
    docker.chmod(0o755)
    smi = bin_dir / "nvidia-smi"
    smi.write_text(NVIDIA_SMI_STUB, encoding="utf-8")
    smi.chmod(0o755)
    return bin_dir


def _dry_run(tmp_path: Path, args: list[str], *, extra_env: dict[str, str] | None = None) -> str:
    checkout = _make_checkout(tmp_path)
    bin_dir = _make_stubs(tmp_path)
    env = {
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(tmp_path),
        "OT_PORT_PROBE": str(make_port_probe(tmp_path, busy=False)),
        **(extra_env or {}),
    }
    proc = subprocess.run(
        ["./opentr.sh", *args],
        cwd=str(checkout),
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert proc.returncode == 0, (
        f"./opentr.sh {' '.join(args)} exited {proc.returncode}\n"
        f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}"
    )
    return proc.stdout


def _dry_run_tag(stdout: str) -> str:
    """The FIRST whitespace-delimited token after ``OT_DEV_IMAGE_TAG:`` — the resolved
    tag itself, not the trailing explanatory parenthetical opentr.sh prints after it."""
    for line in stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("OT_DEV_IMAGE_TAG:"):
            return stripped.split(":", 1)[1].strip().split()[0]
    raise AssertionError(f"no OT_DEV_IMAGE_TAG line in dry-run output:\n{stdout}")


def test_non_fresh_dry_run_resolves_to_the_shared_latest_tag(tmp_path: Path):
    """Control: the non-fresh path must be UNCHANGED — plain ``latest``, not a project tag."""
    stdout = _dry_run(tmp_path, ["start", "dev", "--dry-run"])
    assert _dry_run_tag(stdout) == "latest"


def test_fresh_dry_run_resolves_to_a_project_scoped_tag(tmp_path: Path):
    """The fix. A fresh deployment named ``tagiso`` must resolve to a tag namespaced
    under its own compose project, never the shared ``latest``.

    The host port probe is stubbed (``OT_PORT_PROBE``, see ``make_port_probe``), so the
    collision guard never looks at the real host's ports and the result does not depend on
    what this machine is running. ``--port-offset`` is kept only because the real flag
    set a fresh deployment is started with includes it.
    """
    stdout = _dry_run(
        tmp_path,
        [
            "start",
            "dev",
            "--fresh",
            "tagiso",
            "--port-offset",
            "4100",
            "--dry-run",
        ],
    )
    tag = _dry_run_tag(stdout)
    assert tag == "otfresh-tagiso", (
        f"expected the fresh deployment's OT_DEV_IMAGE_TAG to be its own compose project "
        f"(otfresh-tagiso), got {tag!r} — a fresh build would write to the shared tag"
    )
    assert tag != "latest"


def test_non_fresh_dry_run_resets_a_stale_inherited_tag_from_a_prior_fresh_session(
    tmp_path: Path,
):
    """The mirrored hazard: OT_DEV_IMAGE_TAG left exported in the INVOKING shell (a
    prior fresh session, a CI job, a wrapper script) must not leak into a plain,
    non-fresh ``start dev`` and make it build/run the shared backend against a stale
    fresh tag instead of ``:latest``. The non-fresh branch must reset it explicitly,
    not merely rely on it being unset — a `${VAR:-latest}`-only read fails this the
    moment anything upstream of opentr.sh has exported the variable.
    """
    stdout = _dry_run(
        tmp_path,
        ["start", "dev", "--dry-run"],
        extra_env={"OT_DEV_IMAGE_TAG": "otfresh-stale"},
    )
    tag = _dry_run_tag(stdout)
    assert tag == "latest", (
        f"a non-fresh start dev must reset an inherited OT_DEV_IMAGE_TAG back to "
        f"'latest', not leave the stale value '{tag}' in place — this is the SAME "
        f"cross-contamination this file exists to prevent, in the opposite direction"
    )


def test_two_different_fresh_names_resolve_to_two_different_tags(tmp_path: Path):
    """Two independent fresh stacks must not collide with each other either."""
    stdout_a = _dry_run(
        tmp_path / "a",
        ["start", "dev", "--fresh", "alpha", "--port-offset", "4200", "--dry-run"],
    )
    stdout_b = _dry_run(
        tmp_path / "b",
        ["start", "dev", "--fresh", "bravo", "--port-offset", "4300", "--dry-run"],
    )
    tag_a = _dry_run_tag(stdout_a)
    tag_b = _dry_run_tag(stdout_b)
    assert tag_a == "otfresh-alpha"
    assert tag_b == "otfresh-bravo"
    assert tag_a != tag_b


def test_port_probe_hook_is_what_the_collision_guard_consults(tmp_path: Path):
    """Proves the stub is live: a probe that reports every port busy must make the fresh
    guard refuse, and the ports it was asked about must be the offset ones."""
    checkout = _make_checkout(tmp_path)
    bin_dir = _make_stubs(tmp_path)
    probe = make_port_probe(tmp_path, busy=True)
    proc = subprocess.run(
        ["./opentr.sh", "start", "dev", "--fresh", "probed", "--port-offset", "4100", "--dry-run"],
        cwd=str(checkout),
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "HOME": str(tmp_path),
            "OT_PORT_PROBE": str(probe),
        },
        timeout=120,
    )
    assert proc.returncode != 0, proc.stdout
    asked = (tmp_path / "probed_ports").read_text().split()
    assert "9273" in asked, asked
