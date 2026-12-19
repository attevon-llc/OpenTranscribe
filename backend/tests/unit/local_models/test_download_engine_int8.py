"""``scripts/ops/download-models.sh``: the INT8 Whisper copies an operator asks for, with their trade.

FP16 stays the only precision provisioned by default. ``OT_ENGINE_INT8_MODELS`` (or ``--int8``)
names Whisper models whose INT8 copy is written after their FP16 sets verify, by the engine image's
``models export-whisper --dtype i8``. Before each one the script prints the measured trade from the
same facts as the model library (``app.services.local_models.local_asr_precision``) or "not measured", never a guess.
``docker`` is a stub that records each call, as in ``test_download_engine_models``.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.core import local_asr_catalog as catalog
from app.services.local_models import local_asr_precision
from tests.unit.support._shell_extract import DOWNLOADER
from tests.unit.support._shell_extract import extract_function
from tests.unit.tooling.test_download_engine_models import _stub_docker

TURBO = "whisper-large-v3-turbo"


def _step(tmp_path: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    stub = _stub_docker(tmp_path)
    script = "\n".join(
        [
            'print_info() { echo "INFO $*"; }',
            'print_warning() { echo "WARN $*"; }',
            'print_error() { echo "ERR $*"; }',
            'read_env_value() { echo ""; }',
            f'REPO_ROOT="{tmp_path}"',
            *(
                extract_function(DOWNLOADER, name)
                for name in (
                    "resolve_engine_image",
                    "pull_licensed_engine_sets",
                    "pull_optional_engine_sets",
                    "tune_engine_diar",
                    "int8_disclosure",
                    "env_or_dotenv",
                    "export_int8_whisper",
                    "pull_engine_sets",
                    "download_engine_models",
                )
            ),
            f'MODEL_CACHE_DIR="{tmp_path / "models"}"',
            "download_engine_models",
        ]
    )
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": f"{stub.parent}:/usr/bin:/bin", "HOME": str(tmp_path), **(env or {})},
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )


def _calls(tmp_path: Path) -> list[str]:
    return (tmp_path / "calls").read_text().splitlines()


def _int8_exports(calls: list[str]) -> list[str]:
    return [c for c in calls if "models export-whisper" in c and "--dtype i8" in c]


def _script(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(DOWNLOADER), *args],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )


def test_by_default_no_int8_copy_is_written(tmp_path: Path) -> None:
    done = _step(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _int8_exports(_calls(tmp_path)) == []


def test_a_named_model_gets_its_int8_copy_after_every_verify_with_its_trade_shown(
    tmp_path: Path,
) -> None:
    done = _step(tmp_path, {"OT_ENGINE_INT8_MODELS": TURBO})
    assert done.returncode == 0, done.stdout + done.stderr
    calls = _calls(tmp_path)
    exports = _int8_exports(calls)
    assert [c.split(" models ")[-1] for c in exports] == [
        f"export-whisper --model {TURBO} --dtype i8"
    ]
    last_verify = max(i for i, c in enumerate(calls) if " models verify " in c)
    assert calls.index(exports[0]) > last_verify, "the INT8 copy is written once FP16 verified"
    assert "+0.18" in done.stdout and "450 MiB" in done.stdout, done.stdout


def test_all_names_every_provisioned_whisper_model(tmp_path: Path) -> None:
    done = _step(tmp_path, {"OT_ENGINE_INT8_MODELS": "all"})
    assert done.returncode == 0, done.stdout + done.stderr
    assert len(_int8_exports(_calls(tmp_path))) == 1, "the stub provisions one native set"


def test_a_model_that_is_not_provisioned_is_skipped_with_a_warning(tmp_path: Path) -> None:
    done = _step(tmp_path, {"OT_ENGINE_INT8_MODELS": f"whisper-small,{TURBO}"})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "WARN" in done.stdout and "whisper-small" in done.stdout
    assert [c.split()[-3] for c in _int8_exports(_calls(tmp_path))] == [TURBO]


def test_a_failed_int8_copy_fails_the_step_and_names_the_model(tmp_path: Path) -> None:
    stub = _stub_docker(tmp_path, 'case "$*" in *"--dtype i8"*) exit 1 ;; esac\n')
    script = "\n".join(
        [
            "print_info() { :; }",
            'print_warning() { echo "WARN $*"; }',
            'print_error() { echo "ERR $*"; }',
            extract_function(DOWNLOADER, "int8_disclosure"),
            extract_function(DOWNLOADER, "env_or_dotenv"),
            extract_function(DOWNLOADER, "export_int8_whisper"),
            f'export_int8_whisper img "{TURBO}-native" docker run --rm',
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{stub.parent}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "OT_ENGINE_INT8_MODELS": TURBO,
        },
        timeout=60,
        check=False,
    )
    assert done.returncode == 1, done.stdout + done.stderr
    assert TURBO in done.stdout.split("ERR")[-1]


NATIVE_WHISPER = [m for m in catalog.offered_models("self_hosted") if m.native_source is not None]


def test_every_native_whisper_model_is_checked() -> None:
    assert len(NATIVE_WHISPER) > 1


@pytest.mark.parametrize("model", NATIVE_WHISPER, ids=lambda m: m.id)
def test_the_printed_trade_is_the_model_librarys(model: catalog.LocalAsrModel) -> None:
    done = subprocess.run(
        ["bash", str(DOWNLOADER), "--describe-int8", model.engine_id],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    trade = local_asr_precision.trade(model.id, "int8")
    if trade is None:
        assert "not measured" in done.stdout
        return
    assert "not measured" not in done.stdout
    for fact in (
        f"+{trade.wer_delta_pp:.2f}",
        f"+{trade.worst_file_wer_delta_pp:.2f}",
        f"{trade.speed_change_pct:.0f}% faster",
        f"{-trade.vram_change_mib} MiB",
        trade.measured_on,
    ):
        assert fact in done.stdout, (fact, done.stdout)


def test_the_int8_flag_needs_a_value(tmp_path: Path) -> None:
    done = _script(tmp_path, "--int8")
    assert done.returncode == 2
    assert "--int8" in done.stderr
    assert list(tmp_path.iterdir()) == []


def test_the_help_names_the_int8_option(tmp_path: Path) -> None:
    done = _script(tmp_path, "--help")
    assert done.returncode == 0
    assert "--int8" in done.stdout and "OT_ENGINE_INT8_MODELS" in done.stdout
