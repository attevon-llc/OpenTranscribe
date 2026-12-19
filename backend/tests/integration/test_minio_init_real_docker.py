"""``minio-init`` really starts under Docker Compose and creates the engine's archive user.

``docker compose config`` accepts a read-only service with an inline ``content:`` config and the
unit tests parse the YAML, yet Compose refuses to *create* that container: "cannot create config
... in read-only service minio-init: `file` is the sole supported option". Every stack start
failed on it. Only creating the container proves the service, so this test takes the
real ``minio-init`` definition from ``docker-compose.yml``, runs it with ``docker compose run``
against a throwaway MinIO and reads the user and policy back through ``mc``.

Everything it creates carries ``ot-test-artifact=1`` and is removed in ``finally``.
"""

from __future__ import annotations

import copy
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.fixtures.docker_ops import DOCKER_OP_TIMEOUT
from tests.fixtures.docker_ops import TEST_ARTIFACT_LABEL
from tests.fixtures.docker_ops import remove_container
from tests.fixtures.docker_ops import run_container

REPO_ROOT = Path(__file__).resolve().parents[3]
READY_BUDGET_S = 90

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("docker") is None, reason="needs a docker CLI and daemon"),
]


def _minio_init_compose(network: str) -> tuple[dict[str, Any], str]:
    """A compose file holding only the real ``minio-init`` service, joined to ``network``."""
    base = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    service = copy.deepcopy(base["services"]["minio-init"])
    service.pop("depends_on")
    used = {c if isinstance(c, str) else c["source"] for c in service.get("configs") or []}
    project: dict[str, Any] = {
        "services": {"minio-init": service},
        "volumes": {"engine_archive_credentials": {}},
        "networks": {"default": {"name": network, "external": True}},
    }
    if used:
        project["configs"] = {k: v for k, v in base["configs"].items() if k in used}
    return project, service["image"]


def _mc(network: str, image: str, host: str, *args: str) -> str:
    return run_container(
        [
            "run",
            "--rm",
            "--network",
            network,
            "-e",
            f"MC_HOST_ot=http://minioadmin:minioadmin@{host}:9000",
            "--entrypoint",
            "mc",
            image,
            *args,
        ]
    ).stdout


def _wait_ready(network: str, image: str, host: str) -> None:
    deadline = time.monotonic() + READY_BUDGET_S
    while True:
        try:
            _mc(network, image, host, "ready", "ot")
            return
        except Exception:
            if time.monotonic() > deadline:
                raise
            time.sleep(2)


def test_minio_init_starts_read_only_and_creates_the_scoped_archive_user(tmp_path: Path) -> None:
    run_id = uuid.uuid4().hex[:8]
    network = f"ot-test-minit-net-{run_id}"
    minio = f"ot-test-minit-minio-{run_id}"
    project_name = f"ot-test-minit-{run_id}"
    compose, image = _minio_init_compose(network)
    compose_file = tmp_path / "compose.yml"
    compose_file.write_text(yaml.safe_dump(compose), encoding="utf-8")
    base = ["docker", "compose", "-f", str(compose_file), "-p", project_name]
    try:
        subprocess.run(
            ["docker", "network", "create", "--label", TEST_ARTIFACT_LABEL, network],
            check=True,
            capture_output=True,
            timeout=DOCKER_OP_TIMEOUT,
        )
        run_container(
            [
                "run",
                "-d",
                "--name",
                minio,
                "--network",
                network,
                "--tmpfs",
                "/data",
                "-e",
                "MINIO_ROOT_USER=minioadmin",
                "-e",
                "MINIO_ROOT_PASSWORD=minioadmin",
                image,
                "server",
                "/data",
            ]
        )
        _wait_ready(network, image, minio)

        init = subprocess.run(
            [
                *base,
                "run",
                "--rm",
                "--label",
                TEST_ARTIFACT_LABEL,
                "-e",
                f"OT_MINIO_URL=http://{minio}:9000",
                "-e",
                "OT_MEDIA_BUCKET=ot-test-bucket",
                "minio-init",
            ],
            capture_output=True,
            text=True,
            timeout=DOCKER_OP_TIMEOUT,
            check=False,
        )
        assert init.returncode == 0, init.stderr[-2000:]
        assert "holds ot-engine-live-archive" in init.stdout

        users = _mc(network, image, minio, "admin", "user", "list", "ot")
        assert "ot-engine-archive" in users
        policy = _mc(
            network, image, minio, "admin", "policy", "info", "ot", "ot-engine-live-archive"
        )
        assert "arn:aws:s3:::ot-test-bucket/live-parts/*" in policy
        assert "s3:PutObject" in policy and "s3:AbortMultipartUpload" not in policy
        assert "s3:GetObject" not in policy and "s3:DeleteObject" not in policy
    finally:
        remove_container(minio)
        subprocess.run(
            [*base, "down", "-v", "--remove-orphans"],
            capture_output=True,
            timeout=DOCKER_OP_TIMEOUT,
            check=False,
        )
        subprocess.run(
            ["docker", "network", "rm", network],
            capture_output=True,
            timeout=DOCKER_OP_TIMEOUT,
            check=False,
        )
