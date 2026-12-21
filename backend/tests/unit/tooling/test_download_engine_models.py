"""``download_engine_models`` (scripts/ops/download-models.sh) provisions every set the engine serves.

The step runs the engine image as one-shot containers. Here ``docker`` is a stub that records each
call and answers ``models list`` with a set list, so the test needs no Docker and no network: it
pins that every listed set is pulled, converted where it makes files, exported (native Whisper)
and verified, in that order, that a set that does not verify fails the step, and which image the
step runs.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from tests.unit.support._shell_extract import DOWNLOADER
from tests.unit.support._shell_extract import REPO_ROOT
from tests.unit.support._shell_extract import extract_function

OPTIN_LIB = REPO_ROOT / "scripts" / "lib" / "streaming-optin.sh"

SETS = ["diar", "gender", "vad", "whisper-large-v3-turbo-native", "gliner-pii"]


# `models list --gated` prints `name<TAB>licence@token<TAB>accepted|pending` for the optional sets
# whose licence the operator must accept; none by default.
GATED: list[str] = []


# `models list --optional` names the licence-free sets a default install leaves out (the models the
# catalog does not offer yet); none by default.
OPTIONAL: list[str] = []


def _stub_docker(
    tmp_path: Path,
    body: str = "",
    gated: list[str] = GATED,
    optional: list[str] = OPTIONAL,
) -> Path:
    calls = tmp_path / "calls"
    stub = tmp_path / "bin" / "docker"
    stub.parent.mkdir(exist_ok=True)
    listing = "\\n".join(SETS)
    gated_listing = "".join(f"{line}\\n" for line in gated)
    optional_listing = "".join(f"{name}\\n" for name in optional)
    stub.write_text(
        "#!/bin/bash\n"
        f'echo "$*" >> "{calls}"\n'
        f"{body}"
        'case "$*" in\n'
        f'  *" models list --gated"*) printf "{gated_listing}" ;;\n'
        f'  *" models list --optional"*) printf "{optional_listing}" ;;\n'
        f'  *" models list"*) printf "{listing}\\n" ;;\n'
        "esac\n"
    )
    stub.chmod(0o755)
    return stub


def _step(tmp_path: Path, stub: Path, env: dict[str, str] | None = None):
    script = "\n".join(
        [
            "print_info() { :; }",
            'print_warning() { echo "WARN $*"; }',
            'print_error() { echo "ERR $*"; }',
            'read_env_value() { echo ""; }',
            f'REPO_ROOT="{tmp_path}"',
            f'. "{OPTIN_LIB}"',
            extract_function(DOWNLOADER, "resolve_engine_image"),
            extract_function(DOWNLOADER, "streaming_off_reason"),
            extract_function(DOWNLOADER, "pull_licensed_engine_sets"),
            extract_function(DOWNLOADER, "pull_optional_engine_sets"),
            extract_function(DOWNLOADER, "tune_engine_diar"),
            extract_function(DOWNLOADER, "int8_disclosure"),
            extract_function(DOWNLOADER, "env_or_dotenv"),
            extract_function(DOWNLOADER, "export_int8_whisper"),
            extract_function(DOWNLOADER, "pull_engine_sets"),
            extract_function(DOWNLOADER, "download_engine_models"),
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


def _run(tmp_path: Path) -> list[str]:
    done = _step(tmp_path, _stub_docker(tmp_path))
    assert done.returncode == 0, done.stdout + done.stderr
    return (tmp_path / "calls").read_text().splitlines()


def _index(calls: list[str], suffix: str) -> int:
    return next(i for i, c in enumerate(calls) if c.endswith(suffix))


def test_every_listed_set_is_pulled_converted_and_verified(tmp_path: Path) -> None:
    calls = _run(tmp_path)
    for name in SETS:
        assert any(c.endswith(f"models pull --set {name}") for c in calls), (name, calls)
        assert any(c.endswith(f"models convert --set {name}") for c in calls), (name, calls)
        assert any(c.endswith(f"models verify --set {name}") for c in calls), (name, calls)


def test_conversion_runs_after_every_pull_and_before_every_verify(tmp_path: Path) -> None:
    calls = _run(tmp_path)
    last_pull = max(i for i, c in enumerate(calls) if " models pull " in c)
    first_verify = min(i for i, c in enumerate(calls) if " models verify " in c)
    converts = [i for i, c in enumerate(calls) if " models convert " in c]
    assert converts and last_pull < min(converts) and max(converts) < first_verify, calls


def test_native_whisper_sets_are_exported_after_their_pull(tmp_path: Path) -> None:
    calls = _run(tmp_path)
    export = [i for i, c in enumerate(calls) if "models export-whisper" in c]
    assert [calls[i].split()[-1] for i in export] == ["whisper-large-v3-turbo"], calls
    assert export[0] > _index(calls, "--set whisper-large-v3-turbo-native")
    assert export[0] < _index(calls, "models verify --set diar")


def test_a_set_that_does_not_verify_fails_the_step_and_names_the_set(tmp_path: Path) -> None:
    stub = _stub_docker(
        tmp_path, 'case "$*" in *"models verify --set gliner-pii") exit 1 ;; esac\n'
    )
    done = _step(tmp_path, stub)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "gliner-pii" in done.stdout and "diar" not in done.stdout.split("ERR")[-1]
    calls = (tmp_path / "calls").read_text().splitlines()
    assert any(c.endswith("models verify --set vad") for c in calls), "every set is still checked"


def test_a_licensed_set_is_skipped_unattended_and_pulled_once_named_or_accepted(
    tmp_path: Path,
) -> None:
    """An unaccepted licensed set is never prompted for without a terminal (stdin is closed here, a
    prompt would hang or fail), is installed when the operator names it, and an already accepted
    one is pulled, converted and verified like any other set."""
    gated = [
        "nvidia-stream\tnvidia-open@0123456789ab\tpending",
        "other\tcc-by@ba9876543210\taccepted",
    ]
    stub = _stub_docker(tmp_path, gated=gated)
    done = _step(tmp_path, stub)
    assert done.returncode == 0, done.stdout + done.stderr
    calls = (tmp_path / "calls").read_text().splitlines()
    assert any(c.endswith("models pull --set other --method download-script") for c in calls), calls
    assert not any("--set nvidia-stream" in c for c in calls), calls
    assert any(c.endswith("models verify --set other") for c in calls), calls

    named = _step(tmp_path, stub, {"OT_ENGINE_OPTIONAL_SETS": "nvidia-stream"})
    assert named.returncode == 0, named.stdout + named.stderr
    assert any(
        "models pull --set nvidia-stream" in c
        for c in (tmp_path / "calls").read_text().splitlines()
    )


def test_a_licence_pull_keeps_the_scripts_own_stdin(tmp_path: Path) -> None:
    """The pull runs inside the loop over the licensed sets. Fed that list as its stdin,
    `docker run -it` fails with "the input device is not a TTY", so a typed `accept` never reaches
    the engine, and a container that reads stdin eats the sets still to be asked about."""
    gated = ["a\tlic@0123456789ab\taccepted", "b\tlic@ba9876543210\taccepted"]
    body = 'case "$*" in *" models pull --set "*) cat >> "$(dirname "$0")/../stdin" ;; esac\n'
    done = _step(tmp_path, _stub_docker(tmp_path, body, gated=gated))
    assert done.returncode == 0, done.stdout + done.stderr
    calls = (tmp_path / "calls").read_text()
    assert "models pull --set a " in calls and "models pull --set b " in calls, calls
    assert (tmp_path / "stdin").read_text() == ""


def test_an_optional_set_is_left_out_unless_named_and_then_provisioned_like_any_other(
    tmp_path: Path,
) -> None:
    """A licence-free set the catalog does not offer yet (`models list --optional`) is not pulled
    by a default install, is pulled, exported (native Whisper) and verified once the operator names
    it, and `all` names every one of them."""
    optional = ["whisper-small-native", "whisper-small.en-native"]
    stub = _stub_docker(tmp_path, optional=optional)
    default = _step(tmp_path, stub)
    assert default.returncode == 0, default.stdout + default.stderr
    calls = (tmp_path / "calls").read_text().splitlines()
    assert not any("whisper-small" in c for c in calls), calls

    (tmp_path / "calls").unlink()
    named = _step(tmp_path, stub, {"OT_ENGINE_OPTIONAL_SETS": "whisper-small.en-native"})
    assert named.returncode == 0, named.stdout + named.stderr
    calls = (tmp_path / "calls").read_text().splitlines()
    assert any(c.endswith("models pull --set whisper-small.en-native") for c in calls), calls
    assert any(c.endswith("models export-whisper --model whisper-small.en") for c in calls), calls
    assert any(c.endswith("models verify --set whisper-small.en-native") for c in calls), calls
    assert not any("--set whisper-small-native" in c for c in calls), calls

    (tmp_path / "calls").unlink()
    everything = _step(tmp_path, stub, {"OT_ENGINE_OPTIONAL_SETS": "all"})
    assert everything.returncode == 0, everything.stdout + everything.stderr
    calls = (tmp_path / "calls").read_text().splitlines()
    for name in optional:
        assert any(c.endswith(f"models verify --set {name}") for c in calls), (name, calls)


def test_a_failed_pull_stops_before_anything_is_converted(tmp_path: Path) -> None:
    stub = _stub_docker(tmp_path, 'case "$*" in *"models pull --set gender") exit 1 ;; esac\n')
    done = _step(tmp_path, stub)
    assert done.returncode == 1
    assert " models convert " not in (tmp_path / "calls").read_text()


def test_the_engine_image_is_resolved_like_the_compose_files(tmp_path: Path) -> None:
    def image(env: dict[str, str], *, dev_present: bool) -> str:
        stub = _stub_docker(
            tmp_path,
            ""
            if dev_present
            else 'case "$*" in "image inspect opentranscribe-engine:dev") exit 1 ;; esac\n',
        )
        script = "\n".join(
            [
                'read_env_value() { echo ""; }',
                f'REPO_ROOT="{tmp_path}"',
                extract_function(DOWNLOADER, "resolve_engine_image"),
                "resolve_engine_image",
            ]
        )
        done = subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            env={"PATH": f"{stub.parent}:/usr/bin:/bin", "HOME": str(tmp_path), **env},
            cwd=tmp_path,
            check=False,
        )
        return done.stdout.strip()

    assert image({"OT_ENGINE_IMAGE": "x/y:z"}, dev_present=True) == "x/y:z"
    assert image({"OT_IMAGE_TAG": "v0.8.0"}, dev_present=True) == (
        "davidamacey/opentranscribe-engine:v0.8.0"
    )
    assert image({}, dev_present=True) == "opentranscribe-engine:dev"
    assert image({}, dev_present=False) == "davidamacey/opentranscribe-engine:latest"
    # Lite runs the CPU engine image (deploy/compose/docker-compose.lite.yml): neither the local CUDA dev build
    # nor a CUDA OT_ENGINE_IMAGE may provision it, because the CUDA image has no arm64 manifest.
    lite = {"DEPLOYMENT_MODE": "lite"}
    assert image(lite, dev_present=True) == "davidamacey/opentranscribe-engine-lite:latest"
    assert image({**lite, "OT_ENGINE_IMAGE": "x/y:z"}, dev_present=True) == (
        "davidamacey/opentranscribe-engine-lite:latest"
    )
    assert image({**lite, "OT_IMAGE_TAG": "v0.8.0"}, dev_present=False) == (
        "davidamacey/opentranscribe-engine-lite:v0.8.0"
    )
    assert image({**lite, "OT_ENGINE_LITE_IMAGE": "x/cpu:z"}, dev_present=True) == "x/cpu:z"


def test_models_false_skips_the_engine_and_says_so(tmp_path: Path) -> None:
    done = _step(tmp_path, _stub_docker(tmp_path), {"OT_ENGINE_MODELS": "false"})
    assert done.returncode == 0
    assert "WARN" in done.stdout and "not become ready" in done.stdout
    assert not (tmp_path / "calls").exists()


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


def test_help_prints_the_usage_and_creates_no_directory(tmp_path: Path) -> None:
    for flag in ("-h", "--help"):
        done = _script(tmp_path, flag)
        assert done.returncode == 0, done.stdout + done.stderr
        assert (
            "Usage: ./scripts/ops/download-models.sh [-h|--help] [model_cache_dir]" in done.stdout
        )
    assert list(tmp_path.iterdir()) == [], "--help must not be taken as the cache directory"


def test_an_unknown_flag_is_refused_rather_than_used_as_the_cache_directory(
    tmp_path: Path,
) -> None:
    done = _script(tmp_path, "--bogus")
    assert done.returncode == 2
    assert "--bogus" in done.stderr and "Usage:" in done.stderr
    assert list(tmp_path.iterdir()) == []


def _tune(
    tmp_path: Path,
    *,
    nvidia_smi: bool,
    tune_exists: bool,
    docker_body: str = "",
    env: dict[str, str] | None = None,
):
    """Run `tune_engine_diar` with a stub docker (records calls) and an optional stub nvidia-smi."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    stub = _stub_docker(tmp_path, docker_body)
    (stub.parent / "timeout").symlink_to("/usr/bin/timeout")
    if nvidia_smi:
        smi = stub.parent / "nvidia-smi"
        smi.write_text("#!/bin/bash\nexit 0\n")
        smi.chmod(0o755)
    models = tmp_path / "models" / "engine"
    (models / "tune").mkdir(parents=True)
    if tune_exists:
        (models / "tune" / "speakrs.json").write_text("{}")
    script = "\n".join(
        [
            "print_info() { :; }",
            'print_warning() { echo "WARN $*"; }',
            extract_function(DOWNLOADER, "tune_engine_diar"),
            f'tune_engine_diar img "{models}"',
            'echo "rc=$?"',
        ]
    )
    # Only the stub directory: a host's own nvidia-smi must not leak into the case.
    done = subprocess.run(
        ["/bin/bash", "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": f"{stub.parent}:/nonexistent", "HOME": str(tmp_path), **(env or {})},
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )
    calls = (tmp_path / "calls").read_text().splitlines() if (tmp_path / "calls").exists() else []
    return done, calls


def test_a_cuda_host_without_a_tune_file_runs_the_tuner_in_the_engine_image(
    tmp_path: Path,
) -> None:
    done, calls = _tune(tmp_path, nvidia_smi=True, tune_exists=False)
    assert "rc=0" in done.stdout, done.stdout + done.stderr
    assert len(calls) == 1 and calls[0].endswith("img models tune --set diar"), calls
    assert "--gpus" in calls[0] and "/models/engine" in calls[0]


def test_the_tuner_is_skipped_without_a_gpu_or_with_a_tune_file_already_present(
    tmp_path: Path,
) -> None:
    assert _tune(tmp_path / "a", nvidia_smi=False, tune_exists=False)[1] == []
    assert _tune(tmp_path / "b", nvidia_smi=True, tune_exists=True)[1] == []


def test_ot_engine_tune_false_leaves_the_card_alone(tmp_path: Path) -> None:
    done, calls = _tune(
        tmp_path, nvidia_smi=True, tune_exists=False, env={"OT_ENGINE_TUNE": "false"}
    )
    assert "rc=0" in done.stdout, done.stdout + done.stderr
    assert calls == []


def test_a_failed_tune_is_a_warning_and_never_a_failed_install(tmp_path: Path) -> None:
    done, _ = _tune(
        tmp_path,
        nvidia_smi=True,
        tune_exists=False,
        docker_body='case "$*" in *"models tune"*) exit 5 ;; esac\n',
    )
    assert "rc=0" in done.stdout and "WARN" in done.stdout, done.stdout + done.stderr


def _timed_pull(fail: str = "") -> str:
    """A stub body: each `models pull --set X` logs start/end around a short sleep (and may fail)."""
    exit_line = f'    [ "$s" = "{fail}" ] && exit 1\n' if fail else ""
    return (
        'case "$*" in *"models pull --set "*)\n'
        '    s="${@: -1}"; echo "start $s" >> "$(dirname "$0")/../events"; sleep 0.3\n'
        f"{exit_line}"
        '    echo "end $s" >> "$(dirname "$0")/../events" ;;\n'
        "esac\n"
    )


def _max_concurrent(tmp_path: Path) -> int:
    running = peak = 0
    for line in (tmp_path / "events").read_text().splitlines():
        running += 1 if line.startswith("start ") else -1
        peak = max(peak, running)
    return peak


def test_sets_are_pulled_three_at_a_time_by_default(tmp_path: Path) -> None:
    done = _step(tmp_path, _stub_docker(tmp_path, _timed_pull()))
    assert done.returncode == 0, done.stdout + done.stderr
    assert _max_concurrent(tmp_path) == 3
    calls = (tmp_path / "calls").read_text().splitlines()
    for name in SETS:
        assert sum(c.endswith(f"models pull --set {name}") for c in calls) == 1, (name, calls)


def test_ot_model_pull_jobs_bounds_the_concurrency(tmp_path: Path) -> None:
    done = _step(tmp_path, _stub_docker(tmp_path, _timed_pull()), {"OT_MODEL_PULL_JOBS": "2"})
    assert done.returncode == 0, done.stdout + done.stderr
    assert _max_concurrent(tmp_path) == 2


def test_one_job_is_the_old_serial_loop(tmp_path: Path) -> None:
    done = _step(tmp_path, _stub_docker(tmp_path, _timed_pull()), {"OT_MODEL_PULL_JOBS": "1"})
    assert done.returncode == 0, done.stdout + done.stderr
    assert _max_concurrent(tmp_path) == 1


def test_a_bad_job_count_is_reported_and_replaced_by_the_default(tmp_path: Path) -> None:
    done = _step(tmp_path, _stub_docker(tmp_path, _timed_pull()), {"OT_MODEL_PULL_JOBS": "lots"})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "WARN OT_MODEL_PULL_JOBS='lots'" in done.stdout
    assert _max_concurrent(tmp_path) == 3


def test_a_failed_concurrent_pull_is_named_and_stops_the_step_before_conversion(
    tmp_path: Path,
) -> None:
    """Must fire: a failure in a background pull that nobody waits on would let the step go on to
    convert and verify sets that were never downloaded."""
    done = _step(tmp_path, _stub_docker(tmp_path, _timed_pull(fail="gender")))
    assert done.returncode == 1, done.stdout + done.stderr
    assert "ERR engine set(s) failed to download: gender" in done.stdout, done.stdout
    calls = (tmp_path / "calls").read_text()
    assert " models convert " not in calls and " models verify " not in calls
