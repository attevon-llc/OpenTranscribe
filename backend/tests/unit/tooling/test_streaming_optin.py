"""The NVIDIA streaming models for live sessions are opted in automatically, without a prompt.

``download-models.sh`` (and the offline installer) accept the licence of the two streaming sets with
the token the engine prints (``--accept-licence``, the engine's own check), unless the deployment
opts out (``OT_ENGINE_STREAMING_MODELS=false``, ``--no-streaming-models``) or runs the CPU engine,
which cannot run them. Every other set under its own licence is asked about as before.

The script runs whole, from a copy of the checkout in a scratch directory, with ``docker`` a stub
that records each call: no Docker, no network, and no ``.env`` of this checkout is read.
"""

from __future__ import annotations

import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import INSTALLER
from tests.unit.support._shell_extract import REPO_ROOT
from tests.unit.support._shell_extract import extract_function
from tests.unit.support._shell_extract import stage_common

MANIFEST = REPO_ROOT / "engine" / "models" / "manifest.toml"
OPTIN_LIB = REPO_ROOT / "scripts" / "lib" / "streaming-optin.sh"
OFFLINE_INSTALLER = REPO_ROOT / "scripts" / "ops" / "install-offline-package.sh"
DOCS = REPO_ROOT / "docs-site" / "docs" / "features" / "local-transcription-models.md"

EN = "nemotron-speech-streaming-en-0_6b"
MULTI = "nemotron-3_5-asr-streaming-0_6b"
EN_TOKEN = "nvidia-open-model-license@aaaaaaaaaaaa"
MULTI_TOKEN = "openmdw-1.1@bbbbbbbbbbbb"
OTHERS = {
    "parakeet-tdt-ctc-110m": "cc-by-4.0@cccccccccccc",
    "whisper-crisperwhisper-native": "cc-by-nc-4.0@dddddddddddd",
}
GATED = {EN: EN_TOKEN, MULTI: MULTI_TOKEN, **OTHERS}


def _stub_docker(bin_dir: Path, gated: dict[str, str], state: str = "pending") -> None:
    listing = "".join(f"{n}\\t{t}\\t{state}\\tpresent\\n" for n, t in gated.items())
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "docker"
    stub.write_text(
        "#!/bin/bash\n"
        'echo "$*" >> "$CALL_LOG"\n'
        'case "$*" in\n'
        f'  *" models list --gated"*) printf "{listing}" ;;\n'
        '  *" models list --optional"*) ;;\n'
        '  *" models list"*) printf "diar\\n" ;;\n'
        "esac\n"
    )
    stub.chmod(0o755)


def _checkout(tmp_path: Path, *, dotenv: str = "") -> Path:
    """The files of an install the downloader reads, and nothing of this checkout's own ``.env``."""
    root = tmp_path / "repo"
    (root / "scripts" / "ops").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "scripts" / "ops" / "download-models.sh", root / "scripts" / "ops")
    stage_common(root / "scripts" / "lib")
    for name in ("log.sh", "host.sh", "streaming-optin.sh"):
        source = REPO_ROOT / "scripts" / "lib" / name
        if source.is_file():
            shutil.copy(source, root / "scripts" / "lib" / name)
    (root / "engine" / "models").mkdir(parents=True)
    shutil.copy(MANIFEST, root / "engine" / "models")
    if dotenv:
        (root / ".env").write_text(dotenv)
    (root / "cache" / "nltk_data" / "tokenizers" / "punkt_tab").mkdir(parents=True)
    return root


def _download(
    tmp_path: Path,
    *args: str,
    env: dict[str, str] | None = None,
    dotenv: str = "",
    gated: dict[str, str] = GATED,
    state: str = "pending",
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    root = _checkout(tmp_path, dotenv=dotenv)
    _stub_docker(tmp_path / "bin", gated, state)
    log = tmp_path / "calls"
    done = subprocess.run(
        ["bash", "scripts/ops/download-models.sh", *args, str(root / "cache")],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "CALL_LOG": str(log),
            "OT_ENGINE_IMAGE": "engine:test",
            "DOWNLOADER_IMAGE": "backend:test",
            **(env or {}),
        },
        cwd=root,
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )
    return done, log.read_text().splitlines() if log.exists() else []


def _pulls(calls: list[str], name: str) -> list[str]:
    return [c for c in calls if f"models pull --set {name} " in f"{c} "]


def test_a_default_install_accepts_and_pulls_both_streaming_sets_without_a_terminal(
    tmp_path: Path,
) -> None:
    done, calls = _download(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    for name, token in ((EN, EN_TOKEN), (MULTI, MULTI_TOKEN)):
        (pull,) = _pulls(calls, name)
        assert pull.endswith(f"--accept-licence {token}"), pull
        assert any(c.endswith(f"models verify --set {name}") for c in calls), calls
    for name in OTHERS:
        assert not _pulls(calls, name), (name, calls)
    said = done.stdout + done.stderr
    assert "nvidia-open-model-license" in said and "openmdw-1.1" in said, said
    assert "https://www.nvidia.com/en-us/agreements/" in said, said
    assert "https://openmdw.ai/license/1-1/" in said, said
    assert "OT_ENGINE_STREAMING_MODELS=false" in said and "--no-streaming-models" in said, said


@pytest.mark.parametrize(
    ("args", "env", "dotenv"),
    [
        ((), {"OT_ENGINE_STREAMING_MODELS": "false"}, ""),
        ((), {}, "OT_ENGINE_STREAMING_MODELS=false\n"),
        (("--no-streaming-models",), {}, ""),
        # Consent is never guessed: a value that is not `true` opts out.
        ((), {"OT_ENGINE_STREAMING_MODELS": "0"}, ""),
        # The CPU engine has no streaming backend.
        ((), {}, "FORCE_CPU_MODE=true\n"),
        ((), {}, "DEPLOYMENT_MODE=lite\n"),
        ((), {}, "DETECTED_DEVICE=cpu\n"),
        ((), {}, "DETECTED_DEVICE=mps\n"),
    ],
)
def test_nothing_is_accepted_when_opted_out_or_the_engine_cannot_run_them(
    tmp_path: Path, args: tuple[str, ...], env: dict[str, str], dotenv: str
) -> None:
    done, calls = _download(tmp_path, *args, env=env, dotenv=dotenv)
    assert done.returncode == 0, done.stdout + done.stderr
    assert any("models list --gated" in c for c in calls), "the control: the step ran"
    assert not _pulls(calls, EN) and not _pulls(calls, MULTI), calls
    assert not any("--accept-licence" in c for c in calls), calls


def test_a_gpu_host_named_in_the_env_file_is_opted_in(tmp_path: Path) -> None:
    done, calls = _download(tmp_path, dotenv="DETECTED_DEVICE=cuda\nFORCE_CPU_MODE=false\n")
    assert done.returncode == 0, done.stdout + done.stderr
    assert _pulls(calls, EN), calls


def test_a_streaming_set_under_another_licence_id_is_not_accepted_for_the_operator(
    tmp_path: Path,
) -> None:
    done, calls = _download(tmp_path, gated={EN: "some-new-licence@aaaaaaaaaaaa"})
    assert done.returncode == 0, done.stdout + done.stderr
    assert not _pulls(calls, EN), calls


def test_a_named_set_of_another_licence_still_needs_its_token(tmp_path: Path) -> None:
    done, calls = _download(tmp_path, env={"OT_ENGINE_OPTIONAL_SETS": "parakeet-tdt-ctc-110m"})
    assert done.returncode == 0, done.stdout + done.stderr
    (pull,) = _pulls(calls, "parakeet-tdt-ctc-110m")
    assert "--accept-licence" not in pull, pull


def _streaming_sizes() -> dict[str, tuple[float, float, str, str]]:
    """``name -> (download GB, disk GB, licence id, url)`` from the manifest."""
    sets = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))["sets"]
    sizes = {}
    for name in (EN, MULTI):
        model_set = sets[name]
        download = sum(f["size"] for f in model_set["files"])
        disk = download + sum(c["size"] for c in model_set["converted"])
        licence = model_set["acceptance"]
        sizes[name] = (download / 1e9, disk / 1e9, licence["licence_id"], licence["url"])
    return sizes


def _totals() -> tuple[str, str]:
    sizes = _streaming_sizes().values()
    return f"{sum(s[0] for s in sizes):.1f} GB", f"{sum(s[1] for s in sizes):.1f} GB"


def test_the_described_sizes_and_links_come_from_the_manifest(tmp_path: Path) -> None:
    done, calls = _download(tmp_path, "--describe-streaming")
    assert done.returncode == 0, done.stdout + done.stderr
    assert calls == [], "describing pulls nothing"
    for name, (download, disk, licence_id, url) in _streaming_sizes().items():
        (line,) = [ln for ln in done.stdout.splitlines() if name in ln]
        assert f"{download:.1f} GB download" in line and f"{disk:.1f} GB disk" in line, line
        assert licence_id in line and url in line, line
    total_download, total_disk = _totals()
    assert f"{total_download} download" in done.stdout, done.stdout
    assert f"{total_disk} disk" in done.stdout, done.stdout


def test_the_description_says_why_nothing_is_installed(tmp_path: Path) -> None:
    done, _ = _download(tmp_path, "--describe-streaming", dotenv="FORCE_CPU_MODE=true\n")
    assert "not installed" in done.stdout and "CPU engine" in done.stdout, done.stdout
    assert "GB" not in done.stdout, done.stdout


def test_the_docs_state_the_sizes_of_the_manifest() -> None:
    download, disk = _totals()
    text = DOCS.read_text(encoding="utf-8")
    assert f"{download} download" in text and f"{disk} of disk" in text, (download, disk)
    assert "OT_ENGINE_STREAMING_MODELS=false" in text


def test_the_opt_in_list_names_the_streaming_sets_and_their_manifest_licences() -> None:
    sets = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))["sets"]
    listed = subprocess.run(
        ["bash", "-c", f'. "{OPTIN_LIB}" && printf "%s\\n" $OT_STREAMING_OPTIN_SETS'],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert sorted(listed) == sorted(
        f"{name}:{sets[name]['acceptance']['licence_id']}" for name in (EN, MULTI)
    )


# ── the installer ────────────────────────────────────────────────────────────────────────────


def _setup_summary(tmp_path: Path, dotenv: str = "") -> str:
    root = _checkout(tmp_path, dotenv=dotenv)
    script = "\n".join(
        [
            "set -euo pipefail",
            extract_function(INSTALLER, "describe_streaming_models"),
            extract_function(INSTALLER, "print_model_download_summary"),
            "DETECTED_DEVICE=cuda",
            "print_model_download_summary",
        ]
    )
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        cwd=root,
        check=True,
    ).stdout


def test_the_installer_summary_states_the_streaming_download_and_disk(tmp_path: Path) -> None:
    out = _setup_summary(tmp_path)
    download, disk = _totals()
    assert f"{download} download" in out and f"{disk} disk" in out, out
    assert "nvidia-open-model-license" in out, out


def _install_with(tmp_path: Path, *flags: str, env: str = "") -> str:
    """The .env the installer writes after parsing ``flags`` and detecting a GPU host."""
    (tmp_path / ".env").write_text("A=1\n")
    functions = (
        "require_flag_value",
        "parse_installer_args",
        "_sed_env_inplace",
        "_replace_env_value",
        "_append_env_line",
        "_upsert_env",
        "_write_hardware_settings",
    )
    script = "\n".join(
        [
            "set -euo pipefail",
            *(extract_function(INSTALLER, name) for name in functions),
            f"export OT_ENGINE_STREAMING_MODELS={env}" if env else "",
            "FORCE_CPU=false; LITE_MODE=false; DETECTED_DEVICE=cuda; FOOTPRINT=''",
            f"parse_installer_args {' '.join(flags)}",
            "_write_hardware_settings",
        ]
    )
    subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        cwd=tmp_path,
        check=True,
    )
    return (tmp_path / ".env").read_text()


def test_the_installer_flag_and_variable_persist_the_opt_out(tmp_path: Path) -> None:
    assert "OT_ENGINE_STREAMING_MODELS=false\n" in _install_with(tmp_path, "--no-streaming-models")
    assert "OT_ENGINE_STREAMING_MODELS=false\n" in _install_with(tmp_path, env="false")


def test_the_installer_writes_no_line_when_nobody_chose(tmp_path: Path) -> None:
    dotenv = _install_with(tmp_path)
    assert "DETECTED_DEVICE=cuda" in dotenv, "the control: the step ran"
    assert "OT_ENGINE_STREAMING_MODELS" not in dotenv


# ── the offline installer ────────────────────────────────────────────────────────────────────


def _offline_accepts(tmp_path: Path, env: dict[str, str] | None = None) -> list[str]:
    _stub_docker(tmp_path / "bin", GATED)
    (tmp_path / "install" / "models" / "engine").mkdir(parents=True)
    script = "\n".join(
        [
            "set -euo pipefail",
            "print_info() { :; }; print_warning() { :; }",
            f'if [ -f "{OPTIN_LIB}" ]; then . "{OPTIN_LIB}"; fi',
            extract_function(OFFLINE_INSTALLER, "accept_engine_licences"),
            f'INSTALL_DIR="{tmp_path / "install"}"; CONTAINER_UID_GID=1000:999',
            "OT_ENGINE_IMAGE=engine:test",
            "accept_engine_licences",
        ]
    )
    log = tmp_path / "calls"
    subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "CALL_LOG": str(log),
            **(env or {}),
        },
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=True,
    )
    return [c for c in log.read_text().splitlines() if " models accept " in c]


def test_the_offline_installer_accepts_bundled_streaming_sets_without_asking(
    tmp_path: Path,
) -> None:
    accepts = {c.split("--set ")[1].split()[0]: c for c in _offline_accepts(tmp_path)}
    assert accepts[EN].endswith(f"--accept-licence {EN_TOKEN}"), accepts
    assert accepts[MULTI].endswith(f"--accept-licence {MULTI_TOKEN}"), accepts
    for name in OTHERS:
        assert "--accept-licence" not in accepts[name], accepts


def test_the_offline_installer_leaves_the_streaming_sets_alone_when_opted_out(
    tmp_path: Path,
) -> None:
    accepts = _offline_accepts(tmp_path, {"OT_ENGINE_STREAMING_MODELS": "false"})
    assert not any(EN in c or MULTI in c for c in accepts), accepts
    assert len(accepts) == len(OTHERS), accepts
