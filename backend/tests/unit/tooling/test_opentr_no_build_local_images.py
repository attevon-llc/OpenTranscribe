"""``opentr.sh --no-build`` and ``start --local-images <tag>``: build once, start many times.

Owner rule: images are built once and every check runs against those images. ``start dev``
used to pass ``--build`` unconditionally and ``start prod --build`` rebuilt every time, so a
test wave, a soak and the release checks each ran different image IDs. ``--no-build`` runs what
the daemon already holds (``up --no-build --pull never``, Docker Compose ``up`` reference) and
``--local-images <tag>`` runs the legs ``release.sh build`` produced.

Driven through ``--dry-run`` with docker stubbed, in a copied checkout (same harness as
``test_opentr_fresh_image_tag_isolation.py``).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from tests.unit.tooling._opentr_stubbed import make_port_probe

REPO_ROOT = Path(__file__).resolve().parents[4]
OPENTR = REPO_ROOT / "opentr.sh"

DOCKER_STUB = r"""#!/bin/bash
case "$1" in
  info) echo "Runtimes: runc"; exit 0 ;;
  ps|volume) exit 0 ;;
  image) exit 1 ;;
  compose)
    case " $* " in
      *" config --services "*)
        printf 'backend\nfrontend\ndocs\npostgres\n'
        case " $* " in *docker-compose.keycloak.yml*) echo keycloak ;; esac
        exit 0 ;;
    esac
    exit 0 ;;
esac
exit 0
"""

OVERLAYS = (
    "docker-compose.yml",
    "deploy/compose/dev/docker-compose.dev.yml",
    "deploy/compose/docker-compose.nas.yml",
    "deploy/compose/docker-compose.prod.yml",
    "deploy/compose/docker-compose.local.yml",
    "deploy/compose/dev/docker-compose.keycloak.yml",
)


def _run(tmp_path: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "scripts").symlink_to(OPENTR.parent / "scripts")
    for name in OVERLAYS:
        (checkout / name).parent.mkdir(parents=True, exist_ok=True)
        (checkout / name).write_text("services: {}\n", encoding="utf-8")
    (checkout / "VERSION").write_text("0.0.0-test\n", encoding="utf-8")
    shutil.copy2(
        REPO_ROOT / "deploy/compose/overlays.tsv", checkout / "deploy/compose/overlays.tsv"
    )
    shutil.copy2(OPENTR, checkout / "opentr.sh")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(DOCKER_STUB, encoding="utf-8")
    (bin_dir / "nvidia-smi").write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
    for tool in bin_dir.iterdir():
        tool.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(tmp_path),
        "OPENTR_NO_ENV_LINK": "1",
        "OT_PORT_PROBE": str(make_port_probe(tmp_path, busy=False)),
    }
    return subprocess.run(
        ["./opentr.sh", *args],
        cwd=checkout,
        capture_output=True,
        text=True,
        env=env,
        # `reset` confirms before it parses its options; answer so the parser is reached.
        input="y\n",
        timeout=120,
    )


def _ok(proc: subprocess.CompletedProcess[str]) -> str:
    assert proc.returncode == 0, f"exit {proc.returncode}\n{proc.stdout}\n{proc.stderr}"
    return proc.stdout


def _up_line(stdout: str) -> list[str]:
    lines = [ln.strip() for ln in stdout.splitlines() if ln.strip().startswith("docker compose ")]
    up = [ln for ln in lines if " up -d" in ln]
    assert up, f"no 'would run' up line in:\n{stdout}"
    return up[-1].split()


def test_plain_dev_start_still_builds(tmp_path: Path) -> None:
    argv = _up_line(_ok(_run(tmp_path, ["start", "dev", "--dry-run"])))
    assert "--build" in argv
    assert "--no-build" not in argv


def test_dev_no_build_never_builds_or_pulls(tmp_path: Path) -> None:
    argv = _up_line(_ok(_run(tmp_path, ["start", "dev", "--no-build", "--dry-run"])))
    assert "--build" not in argv
    assert "--no-build" in argv
    assert argv[argv.index("--pull") + 1] == "never"


def test_prod_local_images_runs_the_tag_without_building(tmp_path: Path) -> None:
    out = _ok(_run(tmp_path, ["start", "prod", "--local-images", "v9.9.9", "--dry-run"]))
    argv = _up_line(out)
    assert "deploy/compose/docker-compose.local.yml" in argv
    assert "--build" not in argv and "--no-build" in argv
    for repo in ("backend", "engine", "frontend", "docs"):
        assert f"would require local image: davidamacey/opentranscribe-{repo}:v9.9.9" in out
    assert "OT_ENGINE_IMAGE: davidamacey/opentranscribe-engine:v9.9.9" in out


def test_dev_local_images_runs_the_shipped_backend_and_engine(tmp_path: Path) -> None:
    out = _ok(
        _run(
            tmp_path,
            [
                "start",
                "dev",
                "--fresh",
                "li",
                "--port-offset",
                "4500",
                "--local-images",
                "v9.9.9",
                "--dry-run",
            ],
        )
    )
    assert (
        "would tag: davidamacey/opentranscribe-backend:v9.9.9 -> opentranscribe-backend:otfresh-li"
        in out
    )
    assert "OT_ENGINE_IMAGE: davidamacey/opentranscribe-engine:v9.9.9" in out
    assert "build frontend docs" in out, "only the dev-only images are built"
    argv = _up_line(out)
    assert "--build" not in argv and "--no-build" in argv
    # The dev chain (bind mounts, dev env) is kept: only the images change.
    assert "deploy/compose/dev/docker-compose.dev.yml" in argv


def test_dev_local_images_builds_the_keycloak_test_image_the_overlay_names(tmp_path: Path) -> None:
    """D-021: the release test stage started Keycloak from a tag nothing had built.

    The overlay's ``image:`` is a hash of the Dockerfile folder and compose builds it only when
    that tag is absent; the local-images start builds an explicit list, so keycloak must be on it.
    """
    out = _ok(
        _run(
            tmp_path,
            [
                "start",
                "dev",
                "--fresh",
                "li",
                "--port-offset",
                "4500",
                "--local-images",
                "v9.9.9",
                "--with-keycloak-test",
                "--dry-run",
            ],
        )
    )
    assert "build frontend docs keycloak" in out, out


def test_prod_lite_local_images_names_the_lite_backend_tag_under_test(tmp_path: Path) -> None:
    """D-021: the lite compose file defaults its backend to :latest; the smoke ran that stale image."""
    out = _ok(
        _run(
            tmp_path,
            ["start", "prod", "--fresh", "li", "--port-offset", "4500"]
            + ["--local-images", "v9.9.9", "--lite", "--dry-run"],
        )
    )
    assert "BACKEND_LITE_IMAGE: davidamacey/opentranscribe-backend-lite:v9.9.9" in out, out


def test_local_images_with_no_build_builds_nothing_at_all(tmp_path: Path) -> None:
    out = _ok(
        _run(tmp_path, ["start", "dev", "--local-images", "v9.9.9", "--no-build", "--dry-run"])
    )
    assert "would build the dev-only images" not in out


def test_contradictory_flags_are_misuse(tmp_path: Path) -> None:
    for i, args in enumerate(
        (
            ["start", "dev", "--build", "--no-build", "--dry-run"],
            ["start", "prod", "--build", "--local-images", "v1", "--dry-run"],
            ["start", "prod", "--pull", "--local-images", "v1", "--dry-run"],
            ["start", "prod", "--local-images", "--dry-run"],
            ["start", "dev", "--lite", "--local-images", "v1", "--dry-run"],
            ["reset", "dev", "--local-images", "v1", "--dry-run"],
        )
    ):
        sub = tmp_path / f"c{i}"
        sub.mkdir()
        proc = _run(sub, args)
        assert proc.returncode == 2, f"{args}: exit {proc.returncode}\n{proc.stdout}\n{proc.stderr}"


def test_fresh_prod_local_images_records_the_local_overlay(tmp_path: Path) -> None:
    out = _ok(
        _run(
            tmp_path,
            [
                "start",
                "prod",
                "--fresh",
                "lp",
                "--port-offset",
                "4600",
                "--local-images",
                "v9.9.9",
                "--dry-run",
            ],
        )
    )
    assert "deploy/compose/docker-compose.local.yml" in out
    assert "OT_ENGINE_IMAGE: davidamacey/opentranscribe-engine:v9.9.9" in out, (
        "a fresh pin must not replace the engine leg with an otfresh-<name> tag"
    )
