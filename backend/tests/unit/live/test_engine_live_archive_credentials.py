"""The engine archives live sessions with its own least-privilege MinIO user.

The shipped compose left ``[live.archive]`` empty, so a live session ended "without an archive"
and finalise started no batch pass. The fix gives the engine a dedicated MinIO user that may only
write under ``live-parts/`` in the media bucket, created by the one-shot ``minio-init`` service with
the root credential that never reaches the engine. These tests pin that shape: what the engine
gets (scoped credentials, as files, read-only), what it does not (any root credential), the
policy's exact grants, and the init script's behaviour (idempotent, never prints the secret).
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.services.live.archive_keys import PARTS_ROOT
from tests.fixtures.compose_tree import compose_files

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
BUCKET_EXPR = "${MEDIA_BUCKET_NAME:-opentranscribe}"
ARCHIVE_ENV = "OT_ENGINE__LIVE__ARCHIVE__"


def _load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((REPO / name).read_text(encoding="utf-8"))
    return data


def _base() -> dict[str, Any]:
    return _load("docker-compose.yml")


def _env(service: dict[str, Any]) -> dict[str, str]:
    raw = service.get("environment") or []
    if isinstance(raw, dict):
        return {k: str(v) for k, v in raw.items()}
    return dict(item.split("=", 1) if "=" in item else (item, "") for item in raw)


def _archive_env() -> dict[str, str]:
    return {
        k.removeprefix(ARCHIVE_ENV): v
        for k, v in _env(_base()["services"]["ot-engine"]).items()
        if k.startswith(ARCHIVE_ENV)
    }


def _mount(service: dict[str, Any], volume: str) -> tuple[str, str]:
    """(container path, mode) of a named volume in a service's short-syntax volume list."""
    for entry in service.get("volumes") or []:
        parts = entry.split(":")
        if parts[0] == volume:
            return parts[1], parts[2] if len(parts) > 2 else "rw"
    raise AssertionError(f"{volume} is not mounted")


def _policy() -> dict[str, Any]:
    """The policy JSON the init script writes (its heredoc), with the bucket variable resolved."""
    script: str = _base()["services"]["minio-init"]["entrypoint"][2]
    match = re.search(r"<<POLICY\n(.*?)\nPOLICY\n", script, re.DOTALL)
    assert match, "the init script must write the policy itself"
    policy: dict[str, Any] = json.loads(match[1].replace("$$OT_MEDIA_BUCKET", "opentranscribe"))
    return policy


def test_no_compose_file_gives_the_engine_a_root_or_storage_credential() -> None:
    engines = {
        path.name: service
        for path in compose_files(REPO)
        if (
            service := (
                (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("services") or {}
            ).get("ot-engine")
        )
        is not None
    }
    assert "docker-compose.yml" in engines
    markers = ("MINIO_ROOT", "MINIO_ACCESS", "MINIO_SECRET", "AWS_")
    with_env_file = sorted(name for name, engine in engines.items() if "env_file" in engine)
    assert with_env_file == [], "env_file would hand the engine the whole .env (root creds)"
    leaked = sorted(
        f"{name}:{k}"
        for name, engine in engines.items()
        for k, v in _env(engine).items()
        if any(m in k or m in v for m in markers)
    )
    assert leaked == []
    extra_secrets = sorted(
        f"{name}:{secret}"
        for name, engine in engines.items()
        for secret in engine.get("secrets") or []
        if secret != "ot_engine_internal_secret"
    )
    assert extra_secrets == []


def test_the_engine_reads_the_scoped_credentials_as_files_from_a_read_only_volume() -> None:
    services = _base()["services"]
    env = _archive_env()
    target, mode = _mount(services["ot-engine"], "engine_archive_credentials")
    assert mode == "ro"
    assert env["ACCESS_KEY_FILE"] == f"{target}/access_key"
    assert env["SECRET_KEY_FILE"] == f"{target}/secret_key"
    init_target, init_mode = _mount(services["minio-init"], "engine_archive_credentials")
    assert (init_target, init_mode) == (target, "rw")
    assert _env(services["minio-init"])["OT_ARCHIVE_CRED_DIR"] == target
    assert "engine_archive_credentials" in _base()["volumes"]


def test_every_archive_variable_names_a_real_engine_key() -> None:
    defaults = tomllib.loads((REPO / "engine/config/defaults.toml").read_text(encoding="utf-8"))
    archive = defaults["live"]["archive"]
    env = _archive_env()
    assert {"ENDPOINT", "BUCKET", "ACCESS_KEY_FILE", "SECRET_KEY_FILE"} <= set(env)
    assert {k.lower() for k in env} <= set(archive)
    assert archive["endpoint"] == "", "the built-in default stays off; the compose turns it on"


def test_the_engine_writes_where_finalise_reads() -> None:
    services = _base()["services"]
    env = _archive_env()
    backend = _env(services["backend"])
    assert env["ENDPOINT"] == f"http://{backend['MINIO_HOST']}:{backend['MINIO_PORT']}"
    assert env["BUCKET"] == BUCKET_EXPR
    storage = (REPO / "backend/app/core/settings/settings_storage.py").read_text(encoding="utf-8")
    assert 'os.getenv("MEDIA_BUCKET_NAME", "opentranscribe")' in storage


def test_the_policy_allows_only_writing_under_the_archive_prefix() -> None:
    policy = _policy()
    assert policy["Version"] == "2012-10-17"
    [statement] = policy["Statement"]
    assert set(statement) == {"Effect", "Action", "Resource"}
    assert statement["Effect"] == "Allow"
    assert statement["Action"] == ["s3:PutObject"]
    assert statement["Resource"] == [f"arn:aws:s3:::opentranscribe/{PARTS_ROOT}/*"]
    env = _env(_base()["services"]["minio-init"])
    assert env["OT_MEDIA_BUCKET"] == BUCKET_EXPR, "the policy and the engine name one bucket"


def test_the_init_runs_once_per_start_before_the_engine() -> None:
    services = _base()["services"]
    init = services["minio-init"]
    assert init["image"] == services["minio"]["image"]
    assert init["restart"] == "no"
    assert init["depends_on"]["minio"]["condition"] == "service_healthy"
    deps = services["ot-engine"]["depends_on"]
    assert deps["minio-init"]["condition"] == "service_completed_successfully"
    assert init["read_only"] is True
    assert "configs" not in init
    [tmpfs] = init["tmpfs"]
    assert _env(init)["OT_ARCHIVE_POLICY"].startswith(tmpfs.split(":")[0] + "/"), "writable tmpfs"
    assert init["cap_drop"] == ["ALL"]
    assert set(init["cap_add"]) == {"CHOWN", "DAC_OVERRIDE", "FOWNER"}
    offline = _load("deploy/compose/docker-compose.offline.yml")["services"]
    assert offline["minio-init"]["pull_policy"] == "never"


def test_no_read_only_service_takes_an_inline_content_config() -> None:
    """Compose refuses ``content:`` configs for a read-only service: ``file`` is the sole option."""
    problems: list[str] = []
    for path in compose_files(REPO):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        inline = {
            name for name, cfg in (data.get("configs") or {}).items() if "content" in (cfg or {})
        }
        for name, service in (data.get("services") or {}).items():
            used = {c if isinstance(c, str) else c["source"] for c in service.get("configs") or []}
            if service.get("read_only") and used & inline:
                problems.append(f"{path.name}:{name}")
    assert problems == []


def _script() -> str:
    script: str = _base()["services"]["minio-init"]["entrypoint"][2]
    return script.replace("$$", "$")


# Logs every call and plays a bucket's lifecycle rules from $MC_RULES (absent = none), in the
# shape `mc ilm rule ls --json` prints (sorted keys, checked against the pinned image).
LOGGING_MC = """#!/bin/sh
printf "%s\\n" "$*" >> "$MC_LOG"
case "$*" in
  "ilm rule ls --json "*)
    if [ -f "$MC_RULES" ]; then cat "$MC_RULES"; else
      echo '{"status":"error","error":{"message":"Unable to get lifecycle","cause":{"error":{"Code":"NoSuchLifecycleConfiguration"}}}}'; exit 1
    fi ;;
  "ilm rule add "*)
    printf '%s' '{"status":"success","config":{"Rules":[{"Expiration":{"Days":14},"ID":"r1","Filter":{"Prefix":"live-parts/"},"NoncurrentVersionExpiration":{"NoncurrentDays":1},"Status":"Enabled"}]}}' > "$MC_RULES" ;;
esac
"""


def _run(
    tmp_path: Path, extra: dict[str, str] | None = None, mc: str = LOGGING_MC
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "mc"
    fake.write_text(mc, encoding="utf-8")
    fake.chmod(0o755)
    creds = tmp_path / "creds"
    creds.mkdir(exist_ok=True)
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "MC_LOG": str(tmp_path / "mc.log"),
        "MC_RULES": str(tmp_path / "rules.json"),
        "OT_MINIO_URL": "http://minio:9000",
        "OT_ARCHIVE_USER": "ot-engine-archive",
        "OT_ARCHIVE_POLICY_NAME": "ot-engine-live-archive",
        "OT_ARCHIVE_POLICY": str(tmp_path / "policy.json"),
        "OT_ARCHIVE_CRED_DIR": str(creds),
        "OT_MEDIA_BUCKET": "opentranscribe",
        "OT_PARTS_PREFIX": "live-parts/",
        "OT_PARTS_EXPIRE_DAYS": "14",
        "OT_PARTS_NONCURRENT_DAYS": "1",
        "OT_ENGINE_UID_GID": f"{os.getuid()}:{os.getgid()}",
        **(extra or {}),
    }
    return subprocess.run(
        ["/bin/sh", "-c", _script()], env=env, capture_output=True, text=True, timeout=30
    )


def test_the_init_script_creates_the_user_once_and_never_prints_the_secret(
    tmp_path: Path,
) -> None:
    first = _run(tmp_path)
    assert first.returncode == 0, first.stderr
    secret_file = tmp_path / "creds/secret_key"
    secret = secret_file.read_text(encoding="utf-8")
    assert len(secret) == 64 and int(secret, 16) >= 0
    for name in ("secret_key", "access_key"):
        assert stat.S_IMODE((tmp_path / "creds" / name).stat().st_mode) == 0o600
    assert (tmp_path / "creds/access_key").read_text(encoding="utf-8") == "ot-engine-archive"
    assert secret not in first.stdout + first.stderr

    second = _run(tmp_path)
    assert second.returncode == 0, second.stderr
    assert secret_file.read_text(encoding="utf-8") == secret, "a restart keeps the secret"

    calls = (tmp_path / "mc.log").read_text(encoding="utf-8").splitlines()
    assert calls[:5] == [
        "alias set ot http://minio:9000 minioadmin minioadmin",
        f"admin policy create ot ot-engine-live-archive {tmp_path / 'policy.json'}",
        f"admin user add ot ot-engine-archive {secret}",
        "admin policy attach ot ot-engine-live-archive --user ot-engine-archive",
        "mb --ignore-existing ot/opentranscribe",
    ]
    written = json.loads((tmp_path / "policy.json").read_text(encoding="utf-8"))
    assert written["Statement"][0]["Resource"] == [f"arn:aws:s3:::opentranscribe/{PARTS_ROOT}/*"]
    assert calls[5:] == [
        "ilm rule ls --json ot/opentranscribe",
        "ilm rule add --prefix live-parts/ --expire-days 14 --noncurrent-expire-days 1 "
        "ot/opentranscribe",
    ] + calls[:5] + ["ilm rule ls --json ot/opentranscribe"]


def test_the_parts_rule_is_added_once_and_corrected_in_place(tmp_path: Path) -> None:
    rules = tmp_path / "rules.json"
    stale = (
        '{"status":"success","config":{"Rules":[{"Expiration":{"Days":30},"ID":"keep-me",'
        '"Filter":{"Prefix":"live-parts/"},"NoncurrentVersionExpiration":{"NoncurrentDays":1},'
        '"Status":"Enabled"}]}}'
    )
    rules.write_text(stale, encoding="utf-8")
    assert _run(tmp_path).returncode == 0
    calls = (tmp_path / "mc.log").read_text(encoding="utf-8").splitlines()
    assert [c for c in calls if c.startswith("ilm rule add")] == []
    assert (
        "ilm rule edit --id keep-me --prefix live-parts/ --expire-days 14 "
        "--noncurrent-expire-days 1 ot/opentranscribe"
    ) in calls


def test_an_unreadable_rule_list_fails_instead_of_stacking_a_duplicate(tmp_path: Path) -> None:
    broken = '#!/bin/sh\ncase "$*" in "ilm rule ls"*) echo boom; exit 1 ;; esac\n'
    failed = _run(tmp_path, mc=broken)
    assert failed.returncode != 0
    assert "cannot read the lifecycle rules" in failed.stderr


def test_the_init_script_uses_the_deployments_root_credential_and_fails_loudly(
    tmp_path: Path,
) -> None:
    ok = _run(tmp_path, {"MINIO_ROOT_USER": "root-u", "MINIO_ROOT_PASSWORD": "root-p"})
    assert ok.returncode == 0, ok.stderr
    first_call = (tmp_path / "mc.log").read_text(encoding="utf-8").splitlines()[0]
    assert first_call == "alias set ot http://minio:9000 root-u root-p"
    failed = _run(tmp_path, mc="#!/bin/sh\nexit 1\n")
    assert failed.returncode != 0, "the engine must not start on a user that was never created"
