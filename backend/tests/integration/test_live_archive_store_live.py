"""The live-session archive against the real bundled store (a throwaway Silo container).

Three things the plan (``docs/design/live_archive_production_plan.md`` 1.1, Lane A) had never
proven on the pinned image:

(a) the engine's scoped user can PUT under ``live/`` and is denied everywhere else;
(b) an unfinished multipart upload written as that user is found by the prefix-scoped
    ListMultipartUploads and completed by ``archive_recovery.complete_or_abort``, and only the
    contiguous run of parts is kept;
(c) the server carries the configured ``stale_uploads_expiry``.

The store is started by ``tests/docker_ops`` (labelled ``ot-test-artifact``, removed by name in
``finally``), never the dev stack. The policy under test is the one in ``docker-compose.yml``.
"""

from __future__ import annotations

import io
import json
import re
import shlex
import shutil
import time
import uuid
from pathlib import Path

import pytest
import urllib3
from minio import Minio
from minio.error import S3Error

from app.services import minio_service
from app.services import multipart_upload
from app.services.live import archive_recovery
from tests.docker_ops import remove_container
from tests.docker_ops import run_container
from tests.fixtures.net import free_port

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[3]
COMPOSE = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
BUCKET = "ot-archive-test"
ROOT_USER = "ot-test-root"
ROOT_PASSWORD = uuid.uuid4().hex + uuid.uuid4().hex
ENGINE_USER = "ot-engine-archive"
ENGINE_SECRET = uuid.uuid4().hex + uuid.uuid4().hex
PART_SIZE = 5 * 1024 * 1024
READY_TIMEOUT_S = 90


def _compose_image() -> str:
    match = re.search(r"^\s+image:\s*(docker\.io/pgsty/silo:\S+)\s*$", COMPOSE, re.MULTILINE)
    assert match, "the minio service image line moved; update this test"
    return match.group(1)


def _compose_expiry() -> str:
    match = re.search(r"MINIO_API_STALE_UPLOADS_EXPIRY:-([0-9a-z]+)\}", COMPOSE)
    assert match, "MINIO_API_STALE_UPLOADS_EXPIRY is not set in docker-compose.yml"
    return match.group(1)


def _engine_policy() -> str:
    """The policy compose attaches to the engine's user, with the test bucket substituted."""
    match = re.search(r"ot_engine_archive_policy:\n\s+content: \|\n((?:\s{6,}.*\n)+)", COMPOSE)
    assert match, "the ot_engine_archive_policy config moved; update this test"
    text = re.sub(r"\$\{MEDIA_BUCKET_NAME:-[^}]*\}", BUCKET, match.group(1))
    return json.dumps(json.loads(text))


class Store:
    """A running throwaway store plus the clients and admin access the tests need."""

    def __init__(self, name: str, port: int) -> None:
        self.name = name
        self.endpoint = f"127.0.0.1:{port}"
        pool = urllib3.PoolManager(timeout=urllib3.Timeout(connect=5, read=30), retries=False)
        self.root = Minio(self.endpoint, ROOT_USER, ROOT_PASSWORD, secure=False, http_client=pool)
        # A region skips minio-py's bucket-location lookup, which the engine's user may not make.
        self.engine = Minio(
            self.endpoint,
            ENGINE_USER,
            ENGINE_SECRET,
            secure=False,
            region="us-east-1",
            http_client=pool,
        )

    def mc(self, *args: str) -> str:
        quoted = " ".join(shlex.quote(a) for a in args)
        script = f"MC_CONFIG_DIR=/tmp/mc mc {quoted}"
        return run_container(["exec", self.name, "sh", "-c", script]).stdout


@pytest.fixture(scope="module")
def store():
    if shutil.which("docker") is None:
        pytest.skip("docker is not on PATH - cannot start a throwaway store")
    name = f"ot-test-silo-{uuid.uuid4().hex[:10]}"
    port = free_port()
    try:
        run_container(
            [
                "run", "-d", "--rm", "--name", name, "--network", "bridge",
                "-p", f"127.0.0.1:{port}:9000",
                "-e", f"MINIO_ROOT_USER={ROOT_USER}",
                "-e", f"MINIO_ROOT_PASSWORD={ROOT_PASSWORD}",
                "-e", "MINIO_UPDATE=off",
                "-e", "MINIO_CALLHOME_ENABLE=off",
                "-e", f"MINIO_API_STALE_UPLOADS_EXPIRY={_compose_expiry()}",
                _compose_image(), "server", "/data",
            ]
        )  # fmt: skip
        s = Store(name, port)
        deadline = time.monotonic() + READY_TIMEOUT_S
        while True:
            try:
                s.root.list_buckets()
                break
            except Exception:
                if time.monotonic() > deadline:
                    pytest.fail("throwaway store did not become ready in time")
                time.sleep(0.5)
        s.mc("alias", "set", "ot", "http://localhost:9000", ROOT_USER, ROOT_PASSWORD)
        s.root.make_bucket(BUCKET)
        run_container(
            [
                "exec",
                name,
                "sh",
                "-c",
                f"printf %s {shlex.quote(_engine_policy())} > /data/ot-policy.json",
            ]
        )
        s.mc("admin", "policy", "create", "ot", "ot-engine-live-archive", "/data/ot-policy.json")
        s.mc("admin", "user", "add", "ot", ENGINE_USER, ENGINE_SECRET)
        s.mc("admin", "policy", "attach", "ot", "ot-engine-live-archive", "--user", ENGINE_USER)
        yield s
    finally:
        remove_container(name)


def test_engine_user_may_write_under_live_only(store: Store):
    file_uuid = uuid.uuid4().hex
    inside = f"live/{file_uuid}/audio.wav"
    store.engine.put_object(BUCKET, inside, io.BytesIO(b"RIFF"), 4)
    assert store.root.stat_object(BUCKET, inside).size == 4

    outside = f"user_{file_uuid}/other.wav"
    with pytest.raises(S3Error) as denied:
        store.engine.put_object(BUCKET, outside, io.BytesIO(b"RIFF"), 4)
    assert denied.value.code == "AccessDenied"
    # The denial is the policy's, not a dead endpoint: root can write the same key.
    store.root.put_object(BUCKET, outside, io.BytesIO(b"RIFF"), 4)


def _upload_part(store: Store, key: str, upload_id: str, number: int, data: bytes) -> None:
    store.engine._upload_part(BUCKET, key, data, None, upload_id, number)


def test_recovery_completes_the_contiguous_parts_of_an_unfinished_upload(
    store: Store, monkeypatch: pytest.MonkeyPatch
):
    key = f"live/{uuid.uuid4().hex}/audio.wav"
    upload_id = store.engine._create_multipart_upload(BUCKET, key, {})
    header = b"\x00" * 44
    part1 = header + b"\x01" * (PART_SIZE - len(header))
    part2 = b"\x02" * 1000
    stray = b"\x04" * 500  # part 3 never arrived: part 4 would leave a hole in the audio
    _upload_part(store, key, upload_id, 1, part1)
    _upload_part(store, key, upload_id, 2, part2)
    _upload_part(store, key, upload_id, 4, stray)

    monkeypatch.setattr(multipart_upload, "minio_client", store.root)
    monkeypatch.setattr(multipart_upload, "_bucket", lambda: BUCKET)
    monkeypatch.setattr(minio_service, "minio_client", store.root)
    monkeypatch.setattr(minio_service.settings, "MEDIA_BUCKET_NAME", BUCKET)

    # The prefix-scoped listing must see the upload the engine left behind (plan 1.1).
    assert multipart_upload.incomplete_upload_ids(key) == [upload_id]

    recovered = archive_recovery.complete_or_abort(key)

    assert recovered == archive_recovery.RecoveredArchive(key, len(part1) + len(part2))
    assert multipart_upload.incomplete_upload_ids(key) == []
    body = store.root.get_object(BUCKET, key)
    try:
        assert body.read() == part1 + part2
    finally:
        body.close()
        body.release_conn()


def test_server_carries_the_configured_stale_upload_expiry(store: Store):
    config = store.mc("admin", "config", "get", "ot", "api")
    assert f"stale_uploads_expiry={_compose_expiry()}" in config
