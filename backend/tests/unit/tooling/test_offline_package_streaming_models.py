"""An offline package carries the NVIDIA streaming models, or its build fails (owner ruling).

The installing machine has no network, so what the package lacks is missing for good. The model
opt-in is silent where it does not apply: a build host whose ``.env`` said ``lite`` or
``FORCE_CPU_MODE=true`` produced a package without the two live-transcription sets and reported
success.

The real builder functions run the real ``download-models.sh`` from a scratch tree (its own
``.env``), against a fake ``docker`` whose ``models pull`` writes the set it is asked for.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import REPO_ROOT
from tests.unit.support._shell_extract import extract_function

BUILDER = REPO_ROOT / "scripts" / "build" / "build-offline-package.sh"
SETS = ("nemotron-speech-streaming-en-0_6b", "nemotron-3_5-asr-streaming-0_6b")

_DOCKER = r"""#!/bin/bash
echo "$*" >> "$DOCKER_LOG"
engine=""
for arg in "$@"; do [[ $arg == *:/models/engine ]] && engine="${arg%:/models/engine}"; done
case "$*" in
    *"models list --gated"*)
        [ "${FAKE_NO_GATED_SETS:-}" = 1 ] || printf '%s\t%s\tpending\n' \
            nemotron-speech-streaming-en-0_6b nvidia-open-model-license@0123456789ab \
            nemotron-3_5-asr-streaming-0_6b openmdw-1.1@0123456789ab ;;
    *"models list --optional"*) ;;
    *"models list"*) echo vad ;;
    *"models pull --set "*)
        line="$*"; name="${line##*models pull --set }"; name="${name%% *}"
        rev="$(sed -n "/^\[sets\.$name\]$/,/^revision/s/^revision = \"\(.*\)\"$/\1/p" "$MANIFEST")"
        rev="${FAKE_REVISION:-$rev}"
        mkdir -p "$engine/$name/$rev" && echo weights > "$engine/$name/$rev/model.safetensors" ;;
    *"models verify"*)
        # The record `models verify` writes, with the search embedder's tokenizer verified unless
        # the test says the downloader never delivered it.
        tok="$engine/embed-minilm-l6/rev1/tokenizer.json"
        if [ "${FAKE_NO_SEARCH_TOKENIZER:-}" = 1 ]; then
            echo '{}' > "$engine/engine-provision.json"
        else
            mkdir -p "${tok%/*}" && echo '{}' > "$tok"
            printf '{\n  "schema": 1,\n  "sets": {\n    "embed-minilm-l6": {\n      "revision": "rev1",\n      "files": {\n        "tokenizer.json": "%s"\n      }\n    }\n  }\n}\n' \
                "$(sha256sum "$tok" | cut -d' ' -f1)" > "$engine/engine-provision.json"
        fi ;;
esac
"""


def _build(
    tmp_path: Path, dotenv: str = "", env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """The builder's model steps, in ``main``'s order, from a scratch checkout."""
    repo = tmp_path / "repo"
    (repo / "scripts" / "ops").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "scripts/ops/download-models.sh", repo / "scripts" / "ops")
    (repo / "scripts" / "lib").symlink_to(REPO_ROOT / "scripts/lib")
    (repo / "engine").symlink_to(REPO_ROOT / "engine")
    (repo / ".env").write_text(dotenv)
    (repo / "models" / "nltk_data" / "tokenizers" / "punkt_tab").mkdir(parents=True)
    (tmp_path / "package" / "models" / "engine").mkdir(parents=True)
    (tmp_path / "package" / "models" / "nltk_data").mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    script = "\n".join(
        [
            "set -e",
            f'source "{REPO_ROOT}/scripts/lib/log.sh"',
            f'source "{REPO_ROOT}/scripts/lib/streaming-optin.sh"',
            f'source "{REPO_ROOT}/scripts/lib/search-tokenizer.sh"',
            "get_dir_size() { echo 1K; }",
            "PACKAGE_STREAMING_MODELS=true",
            extract_function(BUILDER, "require_streaming_models_choice"),
            extract_function(BUILDER, "require_streaming_models_in_package"),
            extract_function(BUILDER, "require_search_tokenizer_in_package"),
            extract_function(BUILDER, "download_models"),
            "require_streaming_models_choice",
            "download_models",
        ]
    )
    return subprocess.run(
        ["bash", "-c", script],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        stdin=subprocess.DEVNULL,
        timeout=120,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "DOCKER_LOG": str(tmp_path / "docker.log"),
            "MANIFEST": str(REPO_ROOT / "engine/models/manifest.toml"),
            "PACKAGE_DIR": str(tmp_path / "package"),
            "BUILD_DIR": str(tmp_path / "build"),
            "OT_ENGINE_IMAGE": "img",
            "OT_ENGINE_TUNE": "false",
            "DOWNLOADER_IMAGE": "downloader",
            "INCLUDE_PASSWORD_BLOCKLIST": "false",
            **(env or {}),
        },
    )


def _packaged(tmp_path: Path) -> list[str]:
    engine = tmp_path / "package" / "models" / "engine"
    return [name for name in SETS if list(engine.glob(f"{name}/*/model.safetensors"))]


@pytest.mark.unit
def test_a_built_package_holds_the_two_streaming_sets(tmp_path: Path) -> None:
    proc = _build(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _packaged(tmp_path) == list(SETS)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("dotenv", "env"),
    [
        ("DEPLOYMENT_MODE=lite\n", {}),
        ("FORCE_CPU_MODE=true\n", {}),
        ("DETECTED_DEVICE=cpu\n", {}),
        ("DETECTED_DEVICE=mps\n", {}),
        ("", {"FORCE_CPU_MODE": "true"}),
        ("", {"OT_ENGINE_STREAMING_MODELS": "0"}),
    ],
    ids=[
        "dotenv-lite",
        "dotenv-force-cpu",
        "dotenv-cpu-device",
        "dotenv-mps-device",
        "env-force-cpu",
        "not-false",
    ],
)
def test_sets_left_out_for_any_reason_but_false_stop_the_build_before_it_downloads(
    tmp_path: Path, dotenv: str, env: dict[str, str]
) -> None:
    proc = _build(tmp_path, dotenv, env)
    assert proc.returncode != 0, proc.stdout
    assert "would be left out of this package" in proc.stderr, proc.stdout + proc.stderr
    assert dotenv.strip() in proc.stdout, "the refusal does not name this cause"
    assert not (tmp_path / "docker.log").exists(), "the build went on to the models"


@pytest.mark.unit
def test_the_build_page_names_every_setting_that_stops_the_build() -> None:
    page = REPO_ROOT / "docs-site/docs/installation/offline-building-package.md"
    text = page.read_text(encoding="utf-8")
    for cause in ("lite", "FORCE_CPU_MODE=true", "DETECTED_DEVICE=cpu", "DETECTED_DEVICE=mps"):
        assert cause in text, cause


@pytest.mark.unit
def test_an_environment_value_overrides_the_build_hosts_dotenv(tmp_path: Path) -> None:
    proc = _build(tmp_path, "FORCE_CPU_MODE=true\n", {"FORCE_CPU_MODE": "false"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _packaged(tmp_path) == list(SETS)


@pytest.mark.unit
def test_an_explicit_false_builds_a_package_without_them(tmp_path: Path) -> None:
    proc = _build(tmp_path, "OT_ENGINE_STREAMING_MODELS=false\nDEPLOYMENT_MODE=lite\n")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _packaged(tmp_path) == []


@pytest.mark.unit
def test_sets_the_downloader_never_delivers_fail_the_build(tmp_path: Path) -> None:
    """The last line of defence: whatever the reason, the package itself is checked."""
    proc = _build(tmp_path, env={"FAKE_NO_GATED_SETS": "1"})
    assert proc.returncode != 0, proc.stdout
    assert "lacks the NVIDIA streaming model set(s)" in proc.stderr, proc.stdout + proc.stderr


@pytest.mark.unit
def test_weights_of_another_revision_than_the_manifest_pins_fail_the_build(tmp_path: Path) -> None:
    """The engine loads the pinned revision only; an older one in the cache is not the model."""
    proc = _build(tmp_path, env={"FAKE_REVISION": "0" * 40})
    assert proc.returncode != 0, proc.stdout
    assert "lacks the NVIDIA streaming model set(s)" in proc.stderr, proc.stdout + proc.stderr


@pytest.mark.unit
def test_the_builder_asks_before_it_pulls_any_image() -> None:
    main = extract_function(BUILDER, "main")
    assert main.index("require_streaming_models_choice") < main.index("pull_and_save_images")
