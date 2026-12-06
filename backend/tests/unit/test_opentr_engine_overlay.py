"""The v0.8.0 engine overlay (``--with-engine``): static compose guards and dry-run behaviour.

Nothing here starts a container. The compose files are read as YAML; ``opentr.sh`` runs from a
scratch copy of the checkout with ``docker`` and ``nvidia-smi`` stubbed on PATH, and only ever with
``--dry-run`` or the ``engine --dry-run`` form, which print the command that WOULD run.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.unit._opentr_stubbed import make_port_probe

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
ENGINE = ROOT / "docker-compose.engine.yml"
ENGINE_GPU = ROOT / "docker-compose.engine-gpu.yml"
SWEEP = ROOT / "docker-compose.engine-sweep.yml"
DIAR_NATIVE = ROOT / "docker-compose.diar-native.yml"
DEFAULTS = ROOT / "engine" / "config" / "defaults.toml"


def _load(path: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded


def _env(service: dict[str, Any]) -> dict[str, str]:
    """A service's ``environment`` as a dict, whichever of the two compose forms it uses."""
    raw = service.get("environment") or []
    if isinstance(raw, dict):
        return {k: str(v) for k, v in raw.items()}
    return {item.partition("=")[0]: item.partition("=")[2] for item in raw}


def _defaults() -> dict[str, Any]:
    return tomllib.loads(DEFAULTS.read_text(encoding="utf-8"))


def _cpu_safety_violation(doc: dict[str, Any]) -> str | None:
    """What makes an overlay unsafe to load on a CPU host or exposed on the host, else None."""
    for name, service in doc.get("services", {}).items():
        if service.get("ports"):
            return f"{name} publishes ports"
        reservations = (service.get("deploy") or {}).get("resources", {}).get("reservations", {})
        if reservations.get("devices"):
            return f"{name} reserves a device"
    return None


# ---- the overlay files --------------------------------------------------------------------


def test_engine_overlay_is_cpu_safe() -> None:
    assert _cpu_safety_violation(_load(ENGINE)) is None


def test_the_cpu_safety_check_would_notice_a_published_port_or_a_device() -> None:
    """Must-fire control: the check above cannot pass because it never looks."""
    planted_port = {"services": {"ot-engine": {"ports": ["8710:8710"]}}}
    planted_device = {
        "services": {
            "ot-engine": {
                "deploy": {"resources": {"reservations": {"devices": [{"driver": "nvidia"}]}}}
            }
        }
    }
    assert _cpu_safety_violation(planted_port) == "ot-engine publishes ports"
    assert _cpu_safety_violation(planted_device) == "ot-engine reserves a device"


def test_engine_gpu_overlay_never_names_gpu_zero() -> None:
    text = ENGINE_GPU.read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    device = _load(ENGINE_GPU)["services"]["ot-engine"]["deploy"]["resources"]["reservations"][
        "devices"
    ][0]
    assert device["driver"] == "nvidia"
    (ids,) = device["device_ids"]
    assert ids.startswith("${ENGINE_GPU_DEVICE_ID"), ids
    assert not re.search(r":-\s*0\s*[}:]", code), "a `:-0` default would put the engine on GPU 0"
    assert "CUDA_VISIBLE_DEVICES" not in code, "placement is the reservation, not an env remap"
    assert _load(ENGINE_GPU)["services"].keys() == {"ot-engine"}


def test_engine_service_is_hardened_and_drains_before_docker_kills_it() -> None:
    service = _load(ENGINE)["services"]["ot-engine"]
    assert service["user"].startswith("${CONTAINER_UID_GID:-1000:999}")
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in service["security_opt"]
    assert service["healthcheck"]["test"] == ["CMD", "ot-engine", "healthcheck"]
    grace = int(str(service["stop_grace_period"]).rstrip("s"))
    drain = _defaults()["shutdown"]["drain_s"]
    assert grace > drain, f"stop_grace_period {grace}s must exceed shutdown.drain_s {drain}s"
    assert service["image"].startswith("${OT_ENGINE_IMAGE:-")
    assert service["build"]["dockerfile"] == "engine/docker/Dockerfile"


def test_engine_mounts_what_it_reads_and_writes() -> None:
    volumes = _load(ENGINE)["services"]["ot-engine"]["volumes"]
    assert "pipeline_scratch:/scratch/opentranscribe:ro" in volumes
    assert "engine_spool:/var/lib/ot-engine/spool" in volumes
    assert any(v.endswith(":/models/engine") and "MODEL_CACHE_DIR" in v for v in volumes)
    defaults = _defaults()
    assert defaults["scratch"]["root"] == "/scratch/opentranscribe"
    assert defaults["scratch"]["spool_dir"] == "/var/lib/ot-engine/spool"
    assert "engine_spool" in _load(ENGINE)["volumes"]


def test_the_secret_is_a_file_mounted_where_the_engine_reads_it_and_never_an_env_value() -> None:
    doc = _load(ENGINE)
    assert doc["secrets"]["ot_engine_internal_secret"]["file"].startswith(
        "${OT_ENGINE_SECRET_FILE:-"
    )
    assert _defaults()["auth"]["internal_secret_file"] == "/run/secrets/ot_engine_internal_secret"
    assert _defaults()["auth"]["compat_routes_require_secret"] is True
    for name, service in doc["services"].items():
        assert "ot_engine_internal_secret" in service["secrets"], name
        for key, value in _env(service).items():
            assert "SECRET" not in key.upper() or key.endswith("_FILE"), (name, key)
            assert "secrets/" not in value or key.endswith("_FILE"), (name, key)


def _patched(path: Path) -> set[str]:
    return {
        name
        for name, service in _load(path)["services"].items()
        if "DIAR_NATIVE_URL" in _env(service)
    }


def test_every_service_that_called_the_sidecar_calls_the_engine_with_the_secret() -> None:
    engine = _load(ENGINE)["services"]
    sidecar_callers = _patched(DIAR_NATIVE) - {"diar-native"}
    assert sidecar_callers, "the diar-native overlay patches no caller: this test would be vacuous"
    wanted = sidecar_callers | {"backend", "celery-cpu-worker", "celery-redaction"}
    assert wanted <= _patched(ENGINE), sorted(wanted - _patched(ENGINE))
    for name in wanted:
        env = _env(engine[name])
        assert env["DIAR_NATIVE_URL"] == "http://ot-engine:8710", name
        assert env["OT_ENGINE_INTERNAL_SECRET_FILE"] == "/run/secrets/ot_engine_internal_secret"
    for name in sidecar_callers:
        shared = _env(_load(DIAR_NATIVE)["services"][name])["DIAR_NATIVE_SHARED_DIR"]
        assert _env(engine[name])["DIAR_NATIVE_SHARED_DIR"] == shared, name


def test_private_networks_are_opened_for_the_in_network_minio_and_nothing_else() -> None:
    env = _env(_load(ENGINE)["services"]["ot-engine"])
    assert env["OT_ENGINE__DECODE__ALLOW_PRIVATE_NETWORKS"] == "true"
    assert env["OT_ENGINE__DECODE__ALLOWED_HOSTS"] == '["minio:9000"]'
    assert _defaults()["decode"]["allow_private_networks"] is False
    assert _defaults()["decode"]["allowed_hosts"] == []
    base = _load(ROOT / "docker-compose.yml")["services"]["minio"]
    assert any(p.endswith(":9000") for p in base["ports"]), "the host:port the allow-list names"
    header = ENGINE.read_text(encoding="utf-8").split("\nservices:")[0]
    assert "SSRF" in header and "minio:9000" in header, "the opt-in must say why it is set"


def test_the_tune_file_and_cuda_cache_are_set_by_the_deployment() -> None:
    env = _env(_load(ENGINE_GPU)["services"]["ot-engine"])
    tune = _defaults()["models"]["speakrs-community1"]["tune_file"]
    assert env["SPEAKRS_CUDA_TUNE_FILE"] == tune
    assert env["CUDA_CACHE_PATH"].startswith("/models/engine/")
    assert env["OT_ENGINE__GPU__PROFILE"].endswith("auto}")
    assert "OT_ENGINE__GPU__RESERVED_EXTERNAL_MB" in env
    assert env["OT_ENGINE__GPU__RESERVED_EXTERNAL_MB"] == "", "a bare entry: absent unless exported"
    assert "OT_ENGINE__GPU__PROFILE=${OT_ENGINE_GPU_PROFILE:-cpu}" in ENGINE.read_text()


def test_the_sweep_file_is_mounted_only_by_its_own_overlay() -> None:
    sweep = _load(SWEEP)["services"]
    assert sweep.keys() == {"ot-engine"}
    assert sweep["ot-engine"]["command"] == [
        "serve",
        "--operator-file",
        "/etc/ot-engine/operator.sweep.toml",
    ]
    assert sweep["ot-engine"]["volumes"] == [
        "./engine/config/operator.sweep.toml:/etc/ot-engine/operator.sweep.toml:ro"
    ]
    assert (ROOT / "engine" / "config" / "operator.sweep.toml").is_file()
    for path in (ENGINE, ENGINE_GPU):
        body = path.read_text(encoding="utf-8")
        code = "\n".join(line for line in body.splitlines() if not line.lstrip().startswith("#"))
        assert "sweep" not in code, f"{path.name} must never mount the SWEEP-ONLY operator file"
    assert "SWEEP-ONLY" in SWEEP.read_text(encoding="utf-8")


def test_the_image_owns_the_spool_directory_the_named_volume_will_copy() -> None:
    dockerfile = (ROOT / "engine" / "docker" / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"install -d -o 1000 -g 999 .*/var/lib/ot-engine/spool", dockerfile)


def test_the_runtime_image_has_the_ca_store_models_pull_verifies_tls_with() -> None:
    """`ot-engine models pull` runs in this image; reqwest's rustls verifier reads the system
    roots and refuses to build a client without any ("builder error" before any request)."""
    dockerfile = (ROOT / "engine" / "docker" / "Dockerfile").read_text(encoding="utf-8")
    runtime = dockerfile[dockerfile.index(" AS runtime") :]
    code = "\n".join(line for line in runtime.splitlines() if not line.lstrip().startswith("#"))
    assert re.search(r"apt-get install[^\n]*\bca-certificates\b", code), (
        "the runtime stage must install ca-certificates"
    )


def test_the_runtime_image_carries_a_pinned_cublaslt_where_the_loader_finds_it() -> None:
    """Whisper and the encoders plan their GEMMs with cuBLASLt, which cudakit opens at run time
    (libcublasLt.so.12/.13 through the ldconfig cache). The image installs no CUDA toolkit, so
    without this every such model faulted at load: "could not load the cuBLASLt shared library"."""
    dockerfile = (ROOT / "engine" / "docker" / "Dockerfile").read_text(encoding="utf-8")
    code = "\n".join(line for line in dockerfile.splitlines() if not line.lstrip().startswith("#"))
    assert re.search(r"CUBLAS_WHEEL_SHA256=[0-9a-f]{64}\b", code), "the wheel is pinned by sha256"
    assert "sha256sum -c" in code
    runtime = code[code.index(" AS runtime") :]
    assert "libcublasLt.so.13" in runtime
    assert re.search(r"ld\.so\.conf\.d/[^\s]*cublas[^\n]*\n?.*ldconfig", runtime, re.S)


# ---- opentr.sh --------------------------------------------------------------------------


def _scratch(tmp_path: Path, *, nvidia: bool = False) -> tuple[Path, dict[str, str]]:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "scripts").symlink_to(ROOT / "scripts")
    (root / "engine").mkdir()
    shutil.copytree(ROOT / "engine" / "config", root / "engine" / "config")
    for f in ROOT.glob("docker-compose*.yml"):
        shutil.copy(f, root / f.name)
    shutil.copy(ROOT / "opentr.sh", root / "opentr.sh")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "docker.log"
    runtimes = "Runtimes: io.containerd.runc.v2 nvidia runc" if nvidia else ""
    docker = bindir / "docker"
    docker.write_text(
        f'#!/bin/bash\necho "$@" >> "{log}"\n'
        f'if [ "$1" = info ]; then echo "{runtimes}"; fi\nexit 0\n'
    )
    smi = bindir / "nvidia-smi"
    smi.write_text("#!/bin/bash\n" + ('echo "8.6"\n' if nvidia else "exit 1\n"))
    for tool in (docker, smi):
        tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    env = {
        "PATH": f"{bindir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "OPENTR_NO_ENV_LINK": "1",
        "OT_PORT_PROBE": str(make_port_probe(tmp_path, busy=False)),
    }
    return root, env


def _run(root: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "opentr.sh", *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _files(stdout: str) -> list[str]:
    return re.findall(r"^\s+- (docker-compose[\w.-]+\.yml)$", stdout, re.MULTILINE)


def test_with_engine_loads_the_engine_overlays_after_the_gpu_overlay_and_not_diar_native(
    tmp_path: Path,
) -> None:
    root, env = _scratch(tmp_path, nvidia=True)
    out = _run(root, env, "start", "dev", "--with-engine", "--gpu-device", "1", "--dry-run")
    assert out.returncode == 0, out.stdout + out.stderr
    files = _files(out.stdout)
    assert "docker-compose.engine.yml" in files and "docker-compose.gpu.yml" in files, files
    assert (
        files.index("docker-compose.engine-gpu.yml") == files.index("docker-compose.engine.yml") + 1
    )
    assert files.index("docker-compose.engine.yml") > files.index("docker-compose.gpu.yml")
    assert not [f for f in files if "diar-native" in f], files
    assert "docker-compose.engine-sweep.yml" not in files
    assert "ENGINE_GPU_DEVICE_ID=1" in out.stdout
    assert not (root / "secrets").exists(), "a dry run writes no secret"


def test_with_engine_on_a_host_without_the_nvidia_runtime_loads_only_the_cpu_safe_file(
    tmp_path: Path,
) -> None:
    root, env = _scratch(tmp_path)
    out = _run(root, env, "start", "dev", "--with-engine", "--dry-run")
    assert out.returncode == 0, out.stdout + out.stderr
    files = _files(out.stdout)
    assert "docker-compose.engine.yml" in files
    assert "docker-compose.engine-gpu.yml" not in files


def test_the_sweep_overlay_loads_only_when_asked_and_only_with_the_engine(tmp_path: Path) -> None:
    root, env = _scratch(tmp_path, nvidia=True)
    out = _run(
        root,
        env,
        "start",
        "dev",
        "--with-engine",
        "--with-engine-sweep",
        "--gpu-device",
        "1",
        "--dry-run",
    )
    assert out.returncode == 0, out.stdout + out.stderr
    files = _files(out.stdout)
    assert files.index("docker-compose.engine-sweep.yml") > files.index("docker-compose.engine.yml")
    assert "SWEEP-ONLY" in out.stdout
    alone = _run(root, env, "start", "dev", "--with-engine-sweep", "--dry-run")
    assert alone.returncode == 2
    assert "--with-engine" in alone.stdout


@pytest.mark.parametrize(
    "extra",
    [["--with-diar-native"], ["--no-engine"]],
)
def test_contradicting_flags_exit_2(tmp_path: Path, extra: list[str]) -> None:
    root, env = _scratch(tmp_path)
    out = _run(root, env, "start", "dev", "--with-engine", *extra, "--dry-run")
    assert out.returncode == 2, out.stdout + out.stderr
    assert "docker compose" not in out.stdout.split("DRY RUN")[-1], "nothing may be planned"


def test_with_engine_suppresses_the_sidecar_auto_load(tmp_path: Path) -> None:
    root, env = _scratch(tmp_path)
    env = {**env, "HUGGINGFACE_TOKEN": "x" * 8}  # the condition that auto-loads the sidecar
    plain = _run(root, env, "start", "dev", "--dry-run")
    assert "docker-compose.diar-native.yml" in _files(plain.stdout), "premise: it auto-loads"
    engine = _run(root, env, "start", "dev", "--with-engine", "--dry-run")
    assert "docker-compose.diar-native.yml" not in _files(engine.stdout)


def test_the_engine_refuses_a_forbidden_gpu(tmp_path: Path) -> None:
    root, env = _scratch(tmp_path, nvidia=True)
    out = _run(root, env, "start", "dev", "--with-engine", "--gpu-device", "0", "--dry-run")
    assert out.returncode == 2, out.stdout + out.stderr
    assert "OT_FORBIDDEN_GPUS" in out.stdout
    allowed = _run(
        root,
        {**env, "OT_FORBIDDEN_GPUS": "3"},
        "start",
        "dev",
        "--with-engine",
        "--gpu-device",
        "0",
        "--dry-run",
    )
    assert allowed.returncode == 0, allowed.stdout


def test_gpu_device_moves_the_engine_with_the_rest_of_the_stack(tmp_path: Path) -> None:
    root, env = _scratch(tmp_path, nvidia=True)
    out = _run(root, env, "start", "dev", "--with-engine", "--gpu-device", "2", "--dry-run")
    assert out.returncode == 0, out.stdout
    assert "ENGINE_GPU_DEVICE_ID=2" in out.stdout and "GPU_DEVICE_ID=2" in out.stdout


def test_the_engine_subcommand_targets_the_fresh_project(tmp_path: Path) -> None:
    root, env = _scratch(tmp_path)
    fresh = root / ".fresh"
    fresh.mkdir()
    (fresh / "x.yml").write_text("services: {}\n")
    (fresh / "x.aux").write_text("docker-compose.engine.yml\n")
    out = _run(root, env, "engine", "--fresh", "x", "--dry-run", "selftest")
    assert out.returncode == 0, out.stdout + out.stderr
    assert "COMPOSE_PROJECT_NAME=otfresh-x " in out.stdout
    assert "docker compose" in out.stdout and " exec -T ot-engine ot-engine selftest" in out.stdout
    assert "docker-compose.engine.yml" in out.stdout


def test_models_pull_and_lock_run_in_a_one_shot_container_never_in_the_serving_one(
    tmp_path: Path,
) -> None:
    root, env = _scratch(tmp_path)
    pull = _run(root, env, "engine", "--dry-run", "models", "pull", "--set", "diar")
    assert pull.returncode == 0, pull.stdout + pull.stderr
    assert " run --rm --no-deps " in pull.stdout and " exec " not in pull.stdout
    lock = _run(root, env, "engine", "--dry-run", "models", "lock", "--set", "diar")
    assert "engine/models:/manifest" in lock.stdout
    assert "--manifest /manifest/manifest.toml --write" in lock.stdout
    verify = _run(root, env, "engine", "--dry-run", "models", "verify")
    assert " exec -T ot-engine ot-engine models verify" in verify.stdout


def test_the_engine_subcommand_needs_arguments_and_a_real_fresh_name(tmp_path: Path) -> None:
    root, env = _scratch(tmp_path)
    assert _run(root, env, "engine").returncode == 2
    missing = _run(root, env, "engine", "--fresh", "nope", "--dry-run", "selftest")
    assert missing.returncode == 2
    assert "No fresh deployment 'nope'" in missing.stderr


def test_a_fresh_start_pins_the_secret_models_directory_and_image_to_the_deployment(
    tmp_path: Path,
) -> None:
    root, env = _scratch(tmp_path)
    out = _run(root, env, "start", "dev", "--fresh", "e1", "--with-engine", "--dry-run")
    assert out.returncode == 0, out.stdout + out.stderr
    assert not (root / ".fresh").exists(), "a dry run writes nothing"
    pinned = subprocess.run(
        [
            "bash",
            "-c",
            'FRESH_OVERLAY_DIR=.fresh; fresh_sanitize_name() { echo "$1"; };'
            " source scripts/lib/engine-overlay.sh; engine_fresh_pin e1;"
            ' echo "$OT_ENGINE_SECRET_FILE|$ENGINE_MODELS_DIR|$OT_ENGINE_IMAGE"',
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    secret, models, image = pinned.split("|")
    assert secret == ".fresh/e1/engine/ot_engine_internal_secret"
    assert models == ".fresh/e1/engine/models"
    assert image == "opentranscribe-engine:otfresh-e1"


def test_the_secret_is_created_once_private_and_never_printed(tmp_path: Path) -> None:
    secret = tmp_path / "secrets" / "ot_engine_internal_secret"
    script = f'source "{ROOT}/scripts/lib/engine-overlay.sh"; engine_ensure_secret "{secret}"'
    first = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    body = secret.read_text(encoding="utf-8")
    assert re.fullmatch(r"[0-9a-f]{64}", body), "32 random bytes as hex"
    assert stat.S_IMODE(secret.stat().st_mode) == 0o600
    assert body not in first.stdout + first.stderr
    subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    assert secret.read_text(encoding="utf-8") == body, "an existing secret is never rotated"
    assert os.access(secret.parent, os.W_OK)


# ---- the card the engine must run on and the cards it must never open ----------------------

_SMI_CARDS = """#!/bin/bash
case "$*" in
  *pci.bus_id*) printf '0, 00000000:03:00.0\\n1, 00000000:04:00.0\\n2, 00000000:84:00.0\\n' ;;
  *) echo 8.6 ;;
esac
"""


def _card_identity(tmp_path: Path, card: str, forbidden: str, smi: str = _SMI_CARDS) -> str:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "nvidia-smi"
    tool.write_text(smi)
    tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    script = (
        f'source "{ROOT}/scripts/lib/engine-overlay.sh"; '
        f'OT_FORBIDDEN_GPUS="{forbidden}" engine_export_card_identity "{card}"; '
        'echo "declared=${OT_ENGINE__GPU__DECLARED-unset}"; '
        'echo "forbidden=${OT_ENGINE__GPU__FORBIDDEN-unset}"'
    )
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": f"{bindir}:/usr/bin:/bin"},
    ).stdout


def test_the_engine_is_told_its_card_and_the_forbidden_cards_by_pci_bus_id(tmp_path: Path) -> None:
    out = _card_identity(tmp_path, "1", "0")
    assert "declared=00000000:04:00.0" in out
    assert 'forbidden=["00000000:03:00.0"]' in out


def test_every_forbidden_gpu_is_named_not_only_the_first(tmp_path: Path) -> None:
    out = _card_identity(tmp_path, "1", "0,2")
    assert 'forbidden=["00000000:03:00.0","00000000:84:00.0"]' in out


def test_a_card_nvidia_smi_does_not_list_is_left_to_the_engine_to_refuse(tmp_path: Path) -> None:
    out = _card_identity(tmp_path, "7", "0,9")
    assert "declared=unset" in out and "forbidden=unset" in out


def test_a_failing_nvidia_smi_exports_nothing(tmp_path: Path) -> None:
    out = _card_identity(tmp_path, "1", "0", smi="#!/bin/bash\nexit 1\n")
    assert "declared=unset" in out and "forbidden=unset" in out


def test_the_gpu_overlay_passes_the_card_identity_through_unset_when_absent() -> None:
    env = _env(_load(ENGINE_GPU)["services"]["ot-engine"])
    for name in ("OT_ENGINE__GPU__DECLARED", "OT_ENGINE__GPU__FORBIDDEN"):
        assert name in env and env[name] == "", f"{name}: a bare entry, absent unless exported"


# ---- rebuild-backend keeps the engine overlay ---------------------------------------------


def _rebuild(
    tmp_path: Path, *args: str, engine_deployed: bool
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run ``rebuild-backend`` with a docker stub that answers the engine-container probe."""
    root, env = _scratch(tmp_path)
    log = tmp_path / "docker.log"
    docker = tmp_path / "bin" / "docker"
    docker.write_text(
        "#!/bin/bash\n"
        f'echo "$@" >> "{log}"\n'
        'if [ "$1" = ps ] && [[ "$*" == *"com.docker.compose.service=ot-engine"* ]]'
        f" && [ {1 if engine_deployed else 0} = 1 ]; then echo deadbeefcafe; fi\n"
        "exit 0\n"
    )
    out = _run(root, env, "rebuild-backend", *args)
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return out, calls


def _rebuild_chain(calls: list[str]) -> list[str]:
    (up,) = [c for c in calls if c.startswith("compose ") and " up -d --build --no-deps" in c]
    return re.findall(r"-f\s+(\S+)", up)


def test_rebuild_backend_keeps_the_engine_overlay_of_a_deployment_that_has_the_engine(
    tmp_path: Path,
) -> None:
    out, calls = _rebuild(tmp_path, engine_deployed=True)
    assert out.returncode == 0, out.stdout + out.stderr
    chain = _rebuild_chain(calls)
    assert "docker-compose.engine.yml" in chain, chain
    assert not [f for f in chain if "diar-native" in f], chain
    assert any("com.docker.compose.project=proj" in c for c in calls), "probes this project"


def test_rebuild_backend_never_starts_an_engine_nobody_asked_for(tmp_path: Path) -> None:
    out, calls = _rebuild(tmp_path, engine_deployed=False)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "docker-compose.engine.yml" not in _rebuild_chain(calls)


def test_rebuild_backend_honours_the_explicit_engine_flags(tmp_path: Path) -> None:
    forced, calls = _rebuild(tmp_path, "--with-engine", engine_deployed=False)
    assert forced.returncode == 0, forced.stdout + forced.stderr
    assert "docker-compose.engine.yml" in _rebuild_chain(calls)
    off = tmp_path / "off"
    off.mkdir()
    suppressed, calls = _rebuild(off, "--no-engine", engine_deployed=True)
    assert suppressed.returncode == 0, suppressed.stdout + suppressed.stderr
    assert "docker-compose.engine.yml" not in _rebuild_chain(calls)
