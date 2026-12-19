"""Pre-publish rehearsals install from this host's assets; only the post-publish smoke downloads.

Owner rule (2026-12-19): every rehearsal before publishing runs from LOCAL assets: the images the
build stage made (legs.tsv), the models already on this host. Scenario D still runs the shipped
downloader from an empty cache, but `models pull` fetches from a loopback mirror of the host's
verified engine cache (`lib/model-mirror.py`, via `HF_ENDPOINT`) and checks every file against its
pinned size and sha256 exactly as against the Hub. Scenario B's FROM images come from the host
when it holds them. The one real new-user install (images from Docker Hub, models from the
internet) is `85-smoke.sh`, after publishing.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import textwrap
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
LIB = REPO_ROOT / "scripts" / "release-tests" / "lib"
MIRROR = LIB / "model-mirror.py"
COLD = REPO_ROOT / "scripts" / "release-tests" / "test-cold-model-download.sh"
FRESH = REPO_ROOT / "scripts" / "release-tests" / "test-fresh-install.sh"
SMOKE = REPO_ROOT / "scripts" / "release" / "85-smoke.sh"
UPGRADE_SETUP = LIB / "upgrade-phases-setup.sh"

HUB_BYTES = b"hub weights\n"
URL_BYTES = b"url asset\n"


def _manifest(tmp_path: Path) -> Path:
    path = tmp_path / "manifest.toml"
    path.write_text(
        textwrap.dedent(
            f"""\
            schema = 1
            [sets.diar]
            repository = "org/models"
            revision = "{"a" * 40}"
            dir = "speakrs"
            license = "MIT"
            gated = false
            [[sets.diar.files]]
            name = "sub/w.bin"
            size = {len(HUB_BYTES)}
            sha256 = "{hashlib.sha256(HUB_BYTES).hexdigest()}"
            [[sets.diar.files]]
            name = "other.bin"
            repository = "org/elsewhere"
            revision = "{"b" * 40}"
            size = {len(HUB_BYTES)}
            sha256 = "{hashlib.sha256(HUB_BYTES).hexdigest()}"
            [sets.vad]
            source = "url"
            repository = "up/stream"
            revision = "{"c" * 40}"
            dir = "vad"
            license = "MIT"
            gated = false
            [[sets.vad.files]]
            name = "v.onnx"
            url = "https://example.invalid/v.onnx"
            size = {len(URL_BYTES)}
            sha256 = "{hashlib.sha256(URL_BYTES).hexdigest()}"
            """
        )
    )
    return path


def _source(tmp_path: Path, *, complete: bool = True) -> Path:
    src = tmp_path / "engine"
    diar = src / "speakrs" / ("a" * 40)
    (diar / "sub").mkdir(parents=True)
    (diar / "sub" / "w.bin").write_bytes(HUB_BYTES)
    if complete:
        (diar / "other.bin").write_bytes(HUB_BYTES)
    (src / "vad" / ("c" * 40)).mkdir(parents=True)
    (src / "vad" / ("c" * 40) / "v.onnx").write_bytes(URL_BYTES)
    return src


def _serve(tmp_path: Path, source: Path) -> tuple[subprocess.Popen[str], Path]:
    port_file, log = tmp_path / "port", tmp_path / "mirror.log"
    proc = subprocess.Popen(
        [
            "python3",
            str(MIRROR),
            "serve",
            "--manifest",
            str(_manifest(tmp_path)),
            "--source",
            str(source),
            "--port-file",
            str(port_file),
            "--log",
            str(log),
        ],
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 10
    while not (port_file.exists() and port_file.read_text().strip()):
        if proc.poll() is not None or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    return proc, log


def _get(port: str, path: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/{path}", timeout=10) as reply:
            return reply.status, reply.read()
    except urllib.error.HTTPError as err:
        return err.code, b""


@pytest.mark.unit
def test_the_mirror_serves_the_hub_route_from_the_local_cache(tmp_path: Path) -> None:
    proc, log = _serve(tmp_path, _source(tmp_path))
    try:
        port = (tmp_path / "port").read_text().strip()
        assert _get(port, f"org/models/resolve/{'a' * 40}/sub/w.bin") == (200, HUB_BYTES)
        # A file pinned to its own repository and revision is served under that route.
        assert _get(port, f"org/elsewhere/resolve/{'b' * 40}/other.bin") == (200, HUB_BYTES)
        assert _get(port, f"org/models/resolve/{'f' * 40}/sub/w.bin")[0] == 404
        assert _get(port, "../../etc/passwd")[0] == 404
    finally:
        proc.terminate()
        proc.wait(timeout=10)
    assert log.read_text().splitlines()[0] == f"200\torg/models/resolve/{'a' * 40}/sub/w.bin"


@pytest.mark.unit
def test_the_mirror_refuses_a_local_cache_that_lacks_a_provisioned_file(tmp_path: Path) -> None:
    proc, _ = _serve(tmp_path, _source(tmp_path, complete=False))
    assert proc.wait(timeout=10) == 3
    assert "other.bin" in (proc.stderr.read() if proc.stderr else "")


@pytest.mark.unit
def test_url_sets_are_placed_and_a_missing_one_is_not_measured(tmp_path: Path) -> None:
    manifest, source, dest = _manifest(tmp_path), _source(tmp_path), tmp_path / "cache"
    run = [
        "python3",
        str(MIRROR),
        "place-url-sets",
        "--manifest",
        str(manifest),
        "--source",
        str(source),
        "--dest",
        str(dest),
    ]
    done = subprocess.run(run, capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr
    assert (dest / "vad" / ("c" * 40) / "v.onnx").read_bytes() == URL_BYTES
    assert not (dest / "speakrs").exists(), "a Hub set is downloaded through the mirror, not copied"
    (source / "vad" / ("c" * 40) / "v.onnx").unlink()
    gone = subprocess.run(run, capture_output=True, text=True, timeout=30, check=False)
    assert gone.returncode == 3 and "vad/v.onnx" in gone.stderr


@pytest.mark.unit
def test_scenario_d_downloads_from_the_local_mirror_by_default() -> None:
    text = COLD.read_text(encoding="utf-8")
    assert 'COLD_SOURCE="${OT_COLD_CACHE_SOURCE:-local}"' in text
    assert 'PROVISION_ENV=(HF_ENDPOINT="http://127.0.0.1:' in text
    # The provisioning run gets the endpoint, and its containers reach the loopback mirror.
    assert 'env ${PROVISION_ENV[@]+"${PROVISION_ENV[@]}"}' in text
    assert "SHIM_NET=(--network host)" in text and '"${SHIM_NET[@]}"' in text
    # The verification is the downloader's own: nothing here skips `models verify` or the oracle.
    assert 'bash "$DOWNLOADER_SH" "$CACHE"' in text
    assert 'python3 "$ORACLE" verify --cache "$CACHE"' in text


@pytest.mark.unit
def test_the_shipped_downloader_forwards_the_mirror_endpoint() -> None:
    """The local mirror reaches `models pull` only because download-models.sh forwards it."""
    text = (REPO_ROOT / "scripts" / "ops" / "download-models.sh").read_text(encoding="utf-8")
    assert text.count("-e HF_ENDPOINT") >= 2, "models pull no longer receives HF_ENDPOINT"


@pytest.mark.unit
def test_the_post_publish_smoke_is_the_one_internet_install() -> None:
    smoke = SMOKE.read_text(encoding="utf-8")
    assert "USE_HUB_IMAGES=true" in smoke, "the smoke stage no longer pulls from Docker Hub"
    for local_only in ("OT_COLD_CACHE_SOURCE", "SEED_MODEL_CACHE", "HF_ENDPOINT"):
        assert local_only not in smoke, f"the smoke stage installs from a local asset: {local_only}"
    fresh = FRESH.read_text(encoding="utf-8")
    hub = fresh[fresh.index('if [[ "$USE_HUB_IMAGES" == "true" && "${SEED_MODEL_CACHE:-false}"') :]
    hub = hub[: hub.index("elif ")]
    assert "env -u HF_ENDPOINT" in hub and "./scripts/ops/download-models.sh" in hub, hub
    assert "pull_policy=always" in fresh, "hub mode no longer forces the registry pull"


def _from_record(tmp_path: Path, policy: str, present: bool) -> str:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    docker = bindir / "docker"
    docker.write_text(f"#!/bin/bash\nexit {0 if present else 1}\n")
    docker.chmod(0o755)
    text = UPGRADE_SETUP.read_text(encoding="utf-8")
    start = text.index("_record_from_image_source() {")
    body = text[start : text.index("\n}\n", start) + 3]
    script = f'set -euo pipefail\ngr_log() {{ :; }}\nFROM_VERSION=v0.6.1\nTEST_ROOT="{tmp_path}"\n{body}\n_record_from_image_source {policy}\n'
    subprocess.run(
        ["bash", "-c", script],
        check=True,
        timeout=30,
        env={"PATH": f"{bindir}:{os.environ['PATH']}"},
    )
    return (tmp_path / "from-images.txt").read_text(encoding="utf-8")


@pytest.mark.unit
def test_from_images_come_from_the_host_when_it_holds_them(tmp_path: Path) -> None:
    text = UPGRADE_SETUP.read_text(encoding="utf-8")
    assert 'local from_policy="${OT_UPGRADE_FROM_PULL:-missing}"' in text
    assert 'cp_force_pull_policy "$stage/$prod" "$from_policy"' in text
    record = _from_record(tmp_path, "missing", present=True)
    assert record.startswith("pull_policy=missing\n")
    assert "opentranscribe-backend:v0.6.1\tlocal" in record


@pytest.mark.unit
def test_a_from_image_the_host_lacks_is_pulled(tmp_path: Path) -> None:
    record = _from_record(tmp_path, "missing", present=False)
    assert "opentranscribe-frontend:v0.6.1\tdocker-hub" in record
