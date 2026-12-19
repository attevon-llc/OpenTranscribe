"""The live-session archive against the real bundled store (a throwaway Silo container).

What the pinned image has to prove for the segmented archive:

(a) the engine's scoped user may PUT under ``live-parts/`` and nothing else, with the
    conditional-create header (``If-None-Match: *``: a second PUT of a key is refused with 412)
    and with a SHA-256 checksum (a wrong one is refused, a right one stored);
(b) an unfinished multipart upload of the older whole-file layout is found by the
    prefix-scoped ListMultipartUploads and completed by ``archive_recovery.complete_or_abort``,
    and only the contiguous run of parts is kept;
(c) the server carries the configured ``stale_uploads_expiry``.

The store is started by ``tests/fixtures/docker_ops`` (labelled ``ot-test-artifact``, removed by name in
``finally``), never the dev stack. The policy under test is the one the ``minio-init`` script
in ``docker-compose.yml`` writes.

Docs: S3 conditional writes
https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html ; object
integrity checksums
https://docs.aws.amazon.com/AmazonS3/latest/userguide/checking-object-integrity.html ;
boto3 ``put_object`` (``IfNoneMatch``, ``ChecksumSHA256``)
https://docs.aws.amazon.com/boto3/latest/reference/services/s3/client/put_object.html .
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import re
import shlex
import shutil
import time
import uuid
from pathlib import Path

import boto3
import pytest
import urllib3
from botocore.client import Config
from botocore.exceptions import ClientError
from minio import Minio
from minio.error import S3Error

import app.services.storage.client as client_minio_service
from app.core.config import settings
from app.services.files import multipart_upload
from app.services.live import archive_recovery
from tests.fixtures.docker_ops import remove_container
from tests.fixtures.docker_ops import run_container
from tests.fixtures.net import free_port

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[3]
COMPOSE = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
BUCKET = f"ot-archive-test-{uuid.uuid4().hex[:12]}"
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
    match = re.search(r"<<POLICY\n(.*?)\n\s*POLICY\n", COMPOSE, re.DOTALL)
    assert match, "the policy heredoc of the minio-init script moved; update this test"
    return json.dumps(json.loads(match.group(1).replace("$$OT_MEDIA_BUCKET", BUCKET)))


class Store:
    """A running throwaway store plus the clients and admin access the tests need."""

    def __init__(self, name: str, port: int) -> None:
        self.name = name
        self.endpoint = f"127.0.0.1:{port}"
        pool = urllib3.PoolManager(timeout=urllib3.Timeout(connect=5, read=30), retries=False)
        self.root = Minio(self.endpoint, ROOT_USER, ROOT_PASSWORD, secure=False, http_client=pool)
        # A region skips minio-py's bucket-location lookup, which the engine's user may not make.
        # The engine's PUTs as raw signed requests: boto3 sends the conditional and checksum
        # headers it is given and nothing else (``when_required`` stops its default CRC32).
        self.engine = boto3.client(
            "s3",
            endpoint_url=f"http://{self.endpoint}",
            aws_access_key_id=ENGINE_USER,
            aws_secret_access_key=ENGINE_SECRET,
            region_name="us-east-1",
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                retries={"max_attempts": 1},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
                connect_timeout=5,
                read_timeout=30,
            ),
        )

    def mc(self, *args: str) -> str:
        quoted = " ".join(shlex.quote(a) for a in args)
        script = f"MC_CONFIG_DIR=/tmp/mc mc {quoted}"
        return run_container(["exec", self.name, "sh", "-c", script]).stdout


def _drop_bucket(s: Store) -> None:
    for obj in s.root.list_objects(BUCKET, recursive=True):
        s.root.remove_object(BUCKET, obj.object_name)
    s.root.remove_bucket(BUCKET)


@pytest.fixture(scope="module")
def store():
    if shutil.which("docker") is None:
        pytest.skip("docker is not on PATH - cannot start a throwaway store")
    name = f"ot-test-silo-{uuid.uuid4().hex[:10]}"
    port = free_port()
    s = None
    try:
        run_container(
            [
                "run",
                "-d",
                "--rm",
                "--name",
                name,
                "--network",
                "bridge",
                "-p",
                f"127.0.0.1:{port}:9000",
                "-e",
                f"MINIO_ROOT_USER={ROOT_USER}",
                "-e",
                f"MINIO_ROOT_PASSWORD={ROOT_PASSWORD}",
                "-e",
                "MINIO_UPDATE=off",
                "-e",
                "MINIO_CALLHOME_ENABLE=off",
                "-e",
                f"MINIO_API_STALE_UPLOADS_EXPIRY={_compose_expiry()}",
                _compose_image(),
                "server",
                "/data",
            ]
        )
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
        if s is not None:
            # The container takes the bucket with it; this keeps the failure path of a failed
            # container removal from leaving a named bucket behind on a store that outlives it.
            with contextlib.suppress(Exception):
                _drop_bucket(s)
        remove_container(name)


def _put(store: Store, key: str, body: bytes, **extra):
    return store.engine.put_object(Bucket=BUCKET, Key=key, Body=body, **extra)


def _sha256_b64(body: bytes) -> str:
    return base64.b64encode(hashlib.sha256(body).digest()).decode()


def _status(error: pytest.ExceptionInfo[ClientError]) -> tuple[int, str]:
    response = error.value.response
    return response["ResponseMetadata"]["HTTPStatusCode"], response["Error"]["Code"]


def _segment_key() -> str:
    return f"live-parts/{uuid.uuid4().hex}/{0:012d}.s16le"


def test_engine_user_may_write_under_live_parts_only(store: Store):
    inside = _segment_key()
    _put(store, inside, b"\x01\x02")
    assert store.root.stat_object(BUCKET, inside).size == 2

    for outside in (f"live/{uuid.uuid4().hex}/audio.wav", f"user_{uuid.uuid4().hex}/other.wav"):
        with pytest.raises(ClientError) as denied:
            _put(store, outside, b"RIFF")
        assert _status(denied) == (403, "AccessDenied")
    # The denial is the policy's, not a dead endpoint: root can write the same key.
    store.root.put_object(BUCKET, outside, io.BytesIO(b"RIFF"), 4)


def test_a_conditional_create_is_stored_once_and_never_overwritten(store: Store):
    key = _segment_key()
    _put(store, key, b"first", IfNoneMatch="*")

    with pytest.raises(ClientError) as refused:
        _put(store, key, b"second", IfNoneMatch="*")
    assert _status(refused)[0] == 412

    body = store.root.get_object(BUCKET, key)
    try:
        assert body.read() == b"first"
    finally:
        body.close()
        body.release_conn()


def test_a_sha256_checksum_is_verified_by_the_store(store: Store):
    key = _segment_key()
    data = b"\x05" * 4096
    _put(store, key, data, ChecksumSHA256=_sha256_b64(data), IfNoneMatch="*")
    assert store.root.stat_object(BUCKET, key).size == len(data)

    wrong_key = _segment_key()
    with pytest.raises(ClientError) as refused:
        _put(store, wrong_key, data, ChecksumSHA256=_sha256_b64(b"another body"), IfNoneMatch="*")
    assert _status(refused)[0] == 400
    with pytest.raises(S3Error) as absent:
        store.root.stat_object(BUCKET, wrong_key)
    assert absent.value.code == "NoSuchKey"


def _upload_part(store: Store, key: str, upload_id: str, number: int, data: bytes) -> None:
    store.root._upload_part(BUCKET, key, data, None, upload_id, number)


def test_recovery_completes_the_contiguous_parts_of_an_unfinished_upload(
    store: Store, monkeypatch: pytest.MonkeyPatch
):
    key = f"live/{uuid.uuid4().hex}/audio.wav"
    upload_id = store.root._create_multipart_upload(BUCKET, key, {})
    header = b"\x00" * 44
    part1 = header + b"\x01" * (PART_SIZE - len(header))
    part2 = b"\x02" * 1000
    stray = b"\x04" * 500  # part 3 never arrived: part 4 would leave a hole in the audio
    _upload_part(store, key, upload_id, 1, part1)
    _upload_part(store, key, upload_id, 2, part2)
    _upload_part(store, key, upload_id, 4, stray)

    monkeypatch.setattr(multipart_upload, "minio_client", store.root)
    monkeypatch.setattr(multipart_upload, "_bucket", lambda: BUCKET)
    monkeypatch.setattr(client_minio_service, "minio_client", store.root)
    monkeypatch.setattr(settings, "MEDIA_BUCKET_NAME", BUCKET)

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
