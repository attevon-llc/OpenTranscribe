"""Seed a throwaway bucket on the stack's own object store for the watch-source import test.

Command line (also called by ``scripts/test/watch.sh``-style wrappers; keep it stable)::

    python backend/tests/e2e/watch_seed.py --create [--bucket NAME]
    python backend/tests/e2e/watch_seed.py --remove --bucket NAME

``--create`` makes the bucket (default name ``e2e-watch-<8 hex>``, a shape the test-artifact
sweep already knows), puts the two audio files in it and prints the bucket name on stdout.
``--remove`` empties and deletes the bucket, and, when ``E2E_BACKEND_URL`` is set, deletes every
library file a watch source pointing at that exact bucket imported, then the source itself.

The object store is reached through the host-published port of the stack under test, with the
credentials the stack's own environment exports (``MINIO_ROOT_USER`` / ``MINIO_ROOT_PASSWORD``,
never printed). The same functions are the fixture of ``test_watch_sources_import_e2e.py``.
"""

from __future__ import annotations

import argparse
import io
import os
import sys
import time
import uuid
import wave
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

import boto3
import requests
from botocore.client import Config
from botocore.exceptions import ClientError

if TYPE_CHECKING:
    from playwright.sync_api import Page

MEDIA_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "media"

#: Two distinct clips: the import path de-duplicates by content hash, so identical bytes
#: would turn the second file into a "duplicate" skip instead of an import. They are also never
#: seeded as committed: see ``unique_clip``.
SEED_FILES = ("sample_short.wav", "fox_speech.wav")

BUCKET_PREFIX = "e2e-watch-"

TEST_ADMIN_EMAIL = os.environ.get("E2E_ADMIN_EMAIL", "admin@example.com")
TEST_ADMIN_PASSWORD = os.environ.get("E2E_ADMIN_PASSWORD", "password")


def open_watch_sources(page: Page) -> None:
    """Open Settings, then the Watch Sources panel (shared by the watch e2e files)."""
    from playwright.sync_api import expect

    page.locator(".user-button").click()
    settings_item = page.locator(".dropdown-menu .dropdown-item", has_text="Settings")
    expect(settings_item.first).to_be_visible(timeout=5000)
    settings_item.first.click()
    expect(page.locator(".settings-modal")).to_be_visible(timeout=10000)
    nav = page.locator(".settings-sidebar .nav-item", has_text="Watch Sources")
    expect(nav.first).to_be_visible(timeout=8000)
    nav.first.click()


def close_settings(page: Page) -> None:
    """Close the Settings modal; its full-screen backdrop covers the navbar until it is gone."""
    from playwright.sync_api import expect

    page.locator(".settings-modal .modal-close-button").click()
    expect(page.locator(".settings-modal")).to_have_count(0, timeout=10000)


def new_bucket_name() -> str:
    """A run-unique bucket name matching the registered ``e2e-watch-<8 hex>`` sweep shape."""
    return f"{BUCKET_PREFIX}{uuid.uuid4().hex[:8]}"


def s3_endpoint_for_stack() -> str:
    """Where the BACKEND container reaches the object store (the compose service name).

    The container-side port never moves under ``--port-offset``; only the host port does.
    """
    return os.environ.get("WATCH_E2E_S3_ENDPOINT", "http://minio:9000")


def s3_credentials() -> tuple[str, str]:
    """The stack's own object-store credentials, from the environment (never printed)."""
    user = os.environ.get("MINIO_ROOT_USER") or "minioadmin"
    password = os.environ.get("MINIO_ROOT_PASSWORD")
    if not password:
        raise RuntimeError(
            "MINIO_ROOT_PASSWORD is not exported: the runner must export the stack's object-store "
            "credentials; this seed never reads .env files and never falls back to a default."
        )
    return user, password


def _host_client() -> Any:
    port = os.environ.get("OT_RESOLVED_MINIO_PORT") or os.environ.get("MINIO_PORT")
    if not port:
        raise RuntimeError(
            "neither OT_RESOLVED_MINIO_PORT nor MINIO_PORT is set: the runner resolves the stack's "
            "object-store port (scripts/lib/stack_target.py); this seed never guesses the live stack's."
        )
    user, password = s3_credentials()
    return boto3.client(
        "s3",
        endpoint_url=f"http://127.0.0.1:{port}",
        aws_access_key_id=user,
        aws_secret_access_key=password,
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 3}),
    )


#: Most frames ``unique_clip`` trims: 4000 frames is 0.25 s of 16 kHz audio, so the speech stays.
_MAX_TRIM_FRAMES = 4000


def unique_clip(name: str) -> bytes:
    """The committed clip *name* with a random number of trailing frames cut off.

    The import path de-duplicates against EVERY file the admin already holds by imohash, which
    hashes the file size with sampled content. The committed clips are the same bytes every other
    suite uploads (``sample_short.wav`` is the session-scoped owned file for the whole run), so
    seeding them as they are makes the import a ``skipped_duplicate`` whenever any other test
    still holds the clip. A different frame count is a different size and so a different hash,
    and the result is still a valid WAV with the speech intact.
    """
    with wave.open(str(MEDIA_DIR / name), "rb") as src:
        params = src.getparams()
        frames = src.readframes(src.getnframes())
    trim = 1 + uuid.uuid4().int % _MAX_TRIM_FRAMES
    keep = (params.nframes - trim) * params.nchannels * params.sampwidth
    out = io.BytesIO()
    with wave.open(out, "wb") as dst:
        dst.setparams(params)
        dst.writeframes(frames[:keep])
    return out.getvalue()


def create_bucket(client: Any, bucket: str) -> None:
    """Create the bucket and put the seed files in it, each with content no other test holds."""
    client.create_bucket(Bucket=bucket)
    for name in SEED_FILES:
        client.put_object(Bucket=bucket, Key=name, Body=unique_clip(name))


def delete_bucket(client: Any, bucket: str) -> None:
    """Empty and delete the bucket; a missing bucket is already removed."""
    try:
        paginator = client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket):
            for obj in page.get("Contents", []):
                client.delete_object(Bucket=bucket, Key=obj["Key"])
        client.delete_bucket(Bucket=bucket)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") not in ("NoSuchBucket", "404"):
            raise


def _admin_headers(backend_url: str) -> dict[str, str]:
    resp = requests.post(
        f"{backend_url}/api/auth/token",
        data={"username": TEST_ADMIN_EMAIL, "password": TEST_ADMIN_PASSWORD},
        timeout=30,
    )
    resp.raise_for_status()
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _delete_library_file(backend_url: str, headers: dict[str, str], file_uuid: str) -> None:
    """Trash then purge one imported file, waiting out a live follow-on task (409)."""
    deadline = time.time() + 120
    while time.time() < deadline:
        resp = requests.delete(f"{backend_url}/api/files/{file_uuid}", headers=headers, timeout=30)
        if resp.status_code in (200, 204, 404):
            requests.delete(
                f"{backend_url}/api/files/{file_uuid}/purge", headers=headers, timeout=30
            )
            return
        time.sleep(3)
    requests.delete(f"{backend_url}/api/files/{file_uuid}/force", headers=headers, timeout=30)
    requests.delete(f"{backend_url}/api/files/{file_uuid}/purge", headers=headers, timeout=30)


def remove_imports(backend_url: str, bucket: str) -> list[str]:
    """Delete every file imported from sources pointing at *bucket*, then those sources.

    Scoped by the exact throwaway bucket name, so it can touch nothing a user owns.

    Returns:
        The uuids of the library files it deleted.
    """
    headers = _admin_headers(backend_url)
    listing = requests.get(f"{backend_url}/api/watch-sources", headers=headers, timeout=30)
    listing.raise_for_status()
    removed: list[str] = []
    for source in listing.json().get("sources", []):
        if source.get("s3_bucket_name") != bucket:
            continue
        cursor: str | None = None
        while True:
            params: dict[str, Any] = {"limit": 200}
            if cursor:
                params["cursor"] = cursor
            page = requests.get(
                f"{backend_url}/api/watch-sources/{source['uuid']}/files",
                headers=headers,
                params=params,
                timeout=30,
            ).json()
            for row in page.get("files", []):
                if row.get("media_file_uuid"):
                    _delete_library_file(backend_url, headers, row["media_file_uuid"])
                    removed.append(row["media_file_uuid"])
            cursor = page.get("next_cursor")
            if not cursor:
                break
        requests.delete(
            f"{backend_url}/api/watch-sources/{source['uuid']}", headers=headers, timeout=30
        )
    return removed


@contextmanager
def throwaway_bucket(backend_url: str | None = None) -> Iterator[str]:
    """Yield a seeded bucket name; always remove the bucket and what was imported from it."""
    client = _host_client()
    bucket = new_bucket_name()
    try:
        create_bucket(client, bucket)
        yield bucket
    finally:
        try:
            if backend_url:
                remove_imports(backend_url, bucket)
        finally:
            delete_bucket(client, bucket)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--create", action="store_true", help="create the bucket and seed it")
    mode.add_argument("--remove", action="store_true", help="remove the bucket and imports")
    parser.add_argument("--bucket", help="bucket name (--create defaults to a unique one)")
    args = parser.parse_args(argv)

    client = _host_client()
    if args.create:
        bucket = args.bucket or new_bucket_name()
        try:
            create_bucket(client, bucket)
        except BaseException:
            delete_bucket(client, bucket)
            raise
        print(bucket)
        return 0

    if not args.bucket:
        parser.error("--remove needs --bucket NAME")
    try:
        backend_url = os.environ.get("E2E_BACKEND_URL")
        if backend_url:
            remove_imports(backend_url, args.bucket)
    finally:
        delete_bucket(client, args.bucket)
    return 0


if __name__ == "__main__":
    sys.exit(main())
