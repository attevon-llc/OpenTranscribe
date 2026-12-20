"""scripts/lib/model_matrix.py and scripts/test/model-matrix-smoke.sh: leg 2e's list, judging and verdicts.

Nothing here needs a card or a stack. The WER function, the word normalisation, the model-list
resolution, the missing-set detection, the lease and serving checks, and the runner's exit codes
(4 for a model that is not provisioned, 1 for a failure, never a pass for either) are proven with
a stand-in pytest. Each judging rule has a case that must fail.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.fixtures import model_matrix_checks
from tests.unit.tooling._pipeline_pkg import ROOT

pytestmark = pytest.mark.unit

mm = model_matrix_checks.matrix
checks = model_matrix_checks

RUNNER = ROOT / "scripts/test/model-matrix-smoke.sh"
TURBO = "whisper-large-v3-turbo"


def _fill(cache: Path, models=mm.MODELS) -> None:
    """Write the files the engine reads for each model, at the paths the engine's defaults name."""
    for model in models:
        directory = mm.export_dir(model, cache)
        directory.mkdir(parents=True, exist_ok=True)
        for name in mm.required_files(model):
            (directory / name).write_bytes(b"x")


# ---- the word error rate -------------------------------------------------------------------


def test_the_exact_sentence_has_no_errors_whatever_its_case_and_punctuation() -> None:
    assert mm.wer("The quick brown fox jumps over the lazy dog.") == 0.0
    assert mm.wer("THE QUICK, BROWN FOX -- jumps over the lazy dog!") == 0.0


def test_one_wrong_word_of_nine_is_a_ninth() -> None:
    assert mm.wer("the quick brown fox jumps over the lazy log") == pytest.approx(1 / 9)


def test_a_dropped_and_an_inserted_word_each_count_one() -> None:
    assert mm.word_errors(["a", "b", "c"], ["a", "c"]) == 1
    assert mm.word_errors(["a", "c"], ["a", "b", "c"]) == 1


def test_garbage_and_silence_are_far_over_every_bound() -> None:
    worst = max(m.max_wer for m in mm.MODELS)
    assert mm.wer("") == 1.0
    assert mm.wer("you") > worst
    assert mm.wer("thanks for watching") > worst
    assert mm.wer("a b c d e f g h i") > worst


def test_the_bounds_allow_a_flipped_word_but_not_a_different_sentence() -> None:
    for model in mm.MODELS:
        assert 1 / 9 <= model.max_wer <= 0.34, model.id
    assert mm.wer("the quick brown fox jumps over the lazy dog") <= min(
        m.max_wer for m in mm.MODELS
    )


def test_numbers_and_contractions_are_words() -> None:
    assert mm.normalise("It's 3 o'clock") == ["it's", "3", "o'clock"]
    assert mm.normalise("it\u2019s") == ["it's"]


# ---- the model list --------------------------------------------------------------------------


def test_the_matrix_names_the_models_the_engine_serves() -> None:
    ids = [m.id for m in mm.MODELS]
    assert ids == [
        "whisper-tiny",
        "whisper-base",
        "whisper-small",
        "whisper-small.en",
        "whisper-medium",
        "whisper-distil-large-v3",
        "parakeet-tdt-0_6b-v2",
        "parakeet-tdt-0_6b-v3",
    ]
    assert {m.route for m in mm.MODELS if m.family == "parakeet"} == {mm.ENGINE_JOB}
    assert {m.route for m in mm.MODELS if m.family == "whisper"} == {mm.FACADE}


def test_every_model_resolves_to_a_manifest_set_and_a_default_directory() -> None:
    cache = Path("/c")
    dirs = [mm.export_dir(m, cache) for m in mm.MODELS]
    assert len(dirs) == 8
    assert all(d.is_relative_to(cache) for d in dirs)
    assert all(mm.required_files(m) for m in mm.MODELS)
    # a set the manifest lacks is a KeyError here
    assert len(mm.optional_sets([m.manifest_set for m in mm.MODELS])) == 6


def test_models_from_env_unset_is_all_empty_is_none_and_a_list_is_that_list() -> None:
    assert checks.models_from_env(None) == list(mm.MODELS)
    assert checks.models_from_env("") == []
    assert [m.id for m in checks.models_from_env("whisper-small,whisper-tiny")] == [
        "whisper-tiny",
        "whisper-small",
    ]


def test_an_unknown_model_id_is_refused_by_name() -> None:
    with pytest.raises(ValueError, match="whisper-huge"):
        mm.by_id(["whisper-tiny", "whisper-huge"])
    with pytest.raises(ValueError, match=TURBO):
        mm.by_id([TURBO])  # the default model is covered by every other leg, not by this matrix


# ---- what the cache holds ----------------------------------------------------------------------


def test_a_full_cache_has_every_model_present(tmp_path: Path) -> None:
    _fill(tmp_path)
    present, missing = mm.assess(tmp_path)
    assert [m.id for m in present] == [m.id for m in mm.MODELS]
    assert missing == []


def test_an_empty_cache_has_every_model_missing_and_names_the_provisioning_command(
    tmp_path: Path,
) -> None:
    present, missing = mm.assess(tmp_path)
    assert present == []
    assert len(missing) == len(mm.MODELS)
    command = mm.provision_command(missing)
    assert command.startswith("OT_ENGINE_OPTIONAL_SETS=whisper-tiny-native,")
    assert "whisper-distil-large-v3-native" in command
    assert command.endswith("./scripts/ops/download-models.sh")
    assert (
        "parakeet" not in command
    )  # a default install provisions Parakeet, no optional set names it


def test_one_missing_file_makes_that_model_missing_and_only_that_one(tmp_path: Path) -> None:
    _fill(tmp_path)
    small = mm.by_id(["whisper-small"])[0]
    (mm.export_dir(small, tmp_path) / "weights.safetensors").unlink()

    present, missing = mm.assess(tmp_path)

    assert [m.model.id for m in missing] == ["whisper-small"]
    assert missing[0].absent == ("weights.safetensors",)
    assert "whisper-small" not in [m.id for m in present]
    assert len(present) == len(mm.MODELS) - 1
    assert mm.provision_command(missing).startswith("OT_ENGINE_OPTIONAL_SETS=whisper-small-native ")


def test_an_empty_weights_file_does_not_count_as_provisioned(tmp_path: Path) -> None:
    _fill(tmp_path)
    parakeet = mm.by_id(["parakeet-tdt-0_6b-v2"])[0]
    (mm.export_dir(parakeet, tmp_path) / "model.safetensors").write_bytes(b"")

    _present, missing = mm.assess(tmp_path)

    assert [m.model.id for m in missing] == ["parakeet-tdt-0_6b-v2"]
    assert mm.provision_command(missing) == "./scripts/ops/download-models.sh"


def test_the_report_says_not_measured_for_each_missing_model(tmp_path: Path) -> None:
    _fill(tmp_path, mm.by_id(["whisper-tiny"]))
    present, missing = mm.assess(tmp_path, mm.by_id(["whisper-tiny", "whisper-base"]))
    report = mm.report(present, missing)
    assert "present      whisper-tiny" in report
    assert "NOT MEASURED whisper-base: set whisper-base-native is not provisioned" in report
    assert "no internet before publish" in report


# ---- profile and budget -------------------------------------------------------------------------


def test_the_two_release_cards_map_to_their_profiles_and_budgets() -> None:
    assert mm.profile_for_card("NVIDIA GeForce RTX 3080 Ti") == "rtx3080ti-12g"
    assert mm.profile_for_card("NVIDIA RTX A6000") == "a6000-48g"
    assert mm.profile_budget_mb("rtx3080ti-12g") == 11908
    assert mm.profile_budget_mb("a6000-48g") == 47620


def test_a_card_with_no_profile_is_unknown_not_guessed() -> None:
    assert mm.profile_for_card("NVIDIA GeForce RTX 3090") is None
    assert mm.profile_for_card("NVIDIA L40S") is None  # \bL4\b must not match L40S


# ---- what /healthz must say ---------------------------------------------------------------------


def _model(model_id: str):
    return mm.by_id([model_id])[0]


def test_a_whisper_model_in_the_on_demand_list_is_served() -> None:
    health = {"loaded_models": [TURBO], "whisper_on_demand": [TURBO, "whisper-tiny"]}
    assert checks.not_served_reason(health, _model("whisper-tiny")) is None


def test_a_skipped_whisper_model_is_reported_with_the_engines_own_reason() -> None:
    health = {
        "loaded_models": [TURBO],
        "whisper_on_demand": [TURBO],
        "whisper_on_demand_skipped": ["whisper-base: the export is missing weights.safetensors"],
    }
    reason = checks.not_served_reason(health, _model("whisper-base"))
    assert reason == "whisper-base: the export is missing weights.safetensors"


def test_a_whisper_model_the_engine_never_mentions_is_not_served() -> None:
    reason = checks.not_served_reason({"loaded_models": [TURBO]}, _model("whisper-medium"))
    assert reason is not None and "whisper-medium" in reason


def test_parakeet_needs_state_ready_and_the_model_loaded() -> None:
    ready = {"parakeet_state": "ready", "loaded_models": ["parakeet-tdt-0_6b-v2"]}
    assert checks.not_served_reason(ready, _model("parakeet-tdt-0_6b-v2")) is None
    assert checks.not_served_reason(ready, _model("parakeet-tdt-0_6b-v3")) is not None
    down = {
        "parakeet_state": "unavailable",
        "parakeet_reason": ["this build has no Parakeet backend"],
    }
    reason = checks.not_served_reason(down, _model("parakeet-tdt-0_6b-v2"))
    assert reason is not None and "this build has no Parakeet backend" in reason


def _sample(*rows: tuple[str, int]) -> dict:
    return {
        "profile": "rtx3080ti-12g",
        "vram_leases": [{"model": m, "leased_mib": n, "measured_mib": None} for m, n in rows],
    }


def test_leases_inside_the_budget_with_the_model_resident_have_no_problem() -> None:
    samples = [_sample(("whisper-tiny", 600)), _sample(("whisper-tiny", 600), ("speakrs", 2600))]
    assert checks.lease_problems(samples, _model("whisper-tiny"), 11908) == []


def test_a_total_lease_over_the_profile_budget_is_a_problem() -> None:
    samples = [_sample(("whisper-medium", 9000), ("speakrs", 3000))]
    problems = checks.lease_problems(samples, _model("whisper-medium"), 11908)
    assert any("12000 MiB leased is over the profile budget of 11908" in p for p in problems)


def test_a_model_that_never_held_a_lease_is_a_problem() -> None:
    problems = checks.lease_problems([_sample(("speakrs", 2600))], _model("whisper-small"), 11908)
    assert any("no vram lease row for whisper-small" in p for p in problems)
    assert checks.lease_problems([_sample(("whisper-small", 0))], _model("whisper-small"), 11908)


def test_a_model_lease_bigger_than_the_whole_budget_is_a_problem() -> None:
    problems = checks.lease_problems(
        [_sample(("whisper-medium", 12000))], _model("whisper-medium"), 11908
    )
    assert any("whisper-medium leases 12000 MiB" in p for p in problems)


def test_no_sample_is_a_problem() -> None:
    assert checks.lease_problems([], _model("whisper-tiny"), 11908) == [
        "no /healthz sample was taken"
    ]


# ---- the runner's verdicts ----------------------------------------------------------------------


def _fake_pytest(tmp_path: Path, body: str, code: int) -> Path:
    script = tmp_path / "fake-pytest.sh"
    script.write_text(f"#!/bin/bash\n{body}\nexit {code}\n", encoding="utf-8")
    script.chmod(0o755)
    return script


def _run_runner(tmp_path: Path, cache: Path, pytest_body: str, code: int, *args: str):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OT_", "RELEASE_"))}
    env |= {
        "OT_MODEL_MATRIX_CACHE": str(cache),
        "OT_MODEL_MATRIX_CARD_NAME": "NVIDIA GeForce RTX 3080 Ti",
        "OT_MODEL_MATRIX_SKIP_STACK": "1",
        "OT_MODEL_MATRIX_PYTEST": str(_fake_pytest(tmp_path, pytest_body, code)),
    }
    return subprocess.run(
        [str(RUNNER), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _passed_lines(models) -> str:
    return "\n".join(
        f"echo 'PASSED tests/integration/test_engine_model_matrix.py::test_model_transcribes_the_clip[{m.id}]'"
        for m in models
    )


def test_every_model_present_and_passing_is_a_pass(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    _fill(cache)
    done = _run_runner(tmp_path, cache, _passed_lines(mm.MODELS), 0)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "every model passed" in done.stdout


def test_a_failing_model_fails_the_runner_with_one(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    _fill(cache)
    done = _run_runner(tmp_path, cache, "echo 'FAILED x::test_model_transcribes[whisper-tiny]'", 1)
    assert done.returncode == 1


def test_a_missing_set_is_not_measured_even_when_the_others_pass(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    present = [m for m in mm.MODELS if m.id != "whisper-medium"]
    _fill(cache, present)
    done = _run_runner(tmp_path, cache, _passed_lines(present), 0)
    assert done.returncode == 4, done.stdout + done.stderr
    assert "NOT MEASURED whisper-medium" in done.stdout
    assert (
        "OT_ENGINE_OPTIONAL_SETS=whisper-medium-native ./scripts/ops/download-models.sh"
        in done.stdout
    )


def test_an_empty_cache_is_not_measured_and_runs_no_pytest(tmp_path: Path) -> None:
    marker = tmp_path / "pytest-ran"
    done = _run_runner(tmp_path, tmp_path / "empty", f"touch {marker}", 0)
    assert done.returncode == 4
    assert not marker.exists()


def test_a_run_that_passed_fewer_models_than_it_was_given_is_not_a_pass(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    _fill(cache)
    done = _run_runner(tmp_path, cache, _passed_lines(mm.MODELS[:-1]), 0)
    assert done.returncode == 4, done.stdout + done.stderr


def test_a_skipping_run_is_not_a_pass(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    _fill(cache)
    body = _passed_lines(mm.MODELS) + "\necho '== 8 passed, 1 skipped in 3s =='"
    assert _run_runner(tmp_path, cache, body, 0).returncode == 4


def test_the_runner_hands_pytest_the_present_models_and_the_expected_profile(
    tmp_path: Path,
) -> None:
    cache = tmp_path / "cache"
    present = mm.by_id(["whisper-tiny", "parakeet-tdt-0_6b-v3"])
    _fill(cache, present)
    out = tmp_path / "env.txt"
    body = (
        f'echo "$OT_MODEL_MATRIX_MODELS $OT_MODEL_MATRIX_EXPECT_PROFILE" > {out}\n'
        + _passed_lines(present)
    )
    _run_runner(tmp_path, cache, body, 0)
    assert out.read_text(encoding="utf-8").split() == [
        "whisper-tiny,parakeet-tdt-0_6b-v3",
        "rtx3080ti-12g",
    ]


def test_a_card_with_no_profile_is_not_measured(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    _fill(cache)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OT_", "RELEASE_"))}
    env |= {
        "OT_MODEL_MATRIX_CACHE": str(cache),
        "OT_MODEL_MATRIX_CARD_NAME": "NVIDIA GeForce RTX 3090",
    }
    done = subprocess.run(
        [str(RUNNER), "--preflight"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 4
    assert "no engine profile" in done.stderr
