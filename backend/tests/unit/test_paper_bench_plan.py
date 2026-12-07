"""Leg planning: the commands each leg would run (dry-run), the checks that refuse a wrong system."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from paper_bench import admin
from paper_bench import cli
from paper_bench import plan
from paper_bench import run
from paper_bench import schedule
from paper_bench.systems import ACCURACY_LEGS
from paper_bench.systems import SYSTEMS
from paper_bench.systems import TIMING_LEGS
from paper_bench.systems import dataset_spec

pytestmark = pytest.mark.unit

_MAIN = Path("/main")


def _dry(leg: str, **over) -> list[str]:
    lines: list[str] = []
    opts = run.Options(dry_run=True, window_id="dry", **over)
    assert run.accuracy_leg(leg, opts, lines.append) == 0
    return lines


def test_groups_split_a_set_by_dataset_and_unknown_ids_are_refused():
    groups = plan.groups_of("paper_timing_t3")
    assert {g.dataset for g in groups} == {"ami", "icsi"}
    only = plan.groups_of("paper_timing_t3", ["IS1009a"])
    assert [e["recording_id"] for g in only for e in g.entries] == ["IS1009a"]
    with pytest.raises(ValueError, match="does not contain"):
        plan.groups_of("paper_timing_t3", ["nope"])


def test_corpus_keeps_the_upload_shape_and_follows_the_requested_order():
    (group,) = plan.groups_of("paper_timing_t3", ["IS1009a", "ES2004a"])
    corpus = plan.corpus_for(group, ["IS1009a", "ES2004a"])
    assert [f["recording_id"] for f in corpus["files"]] == ["IS1009a", "ES2004a"]
    assert {"uuid", "filename", "duration_s", "tier"} <= corpus["files"][0].keys()
    assert corpus["total_audio_h"] == pytest.approx((838.833 + 1049.355) / 3600, abs=1e-3)


def test_system_c_starts_a_fresh_engine_stack_on_gpu_one():
    up = plan.stack_up_steps(SYSTEMS["C"], Path("/wt/paper-v080"))
    start = up[0]
    assert start.argv[:5] == ("./opentr.sh", "start", "dev", "--fresh", "ppc")
    assert start.argv[5:9] == ("--port-offset", "720", "--gpu-device", "1")
    assert start.cwd == Path("/wt/paper-v080") and start.timeout_s > 0
    assert [s.capture for s in up[2:]] == ["db_container", "worker_container"]


def test_system_a_has_no_sidecar_and_names_the_pytorch_diarizer():
    start = plan.stack_up_steps(SYSTEMS["A"], Path("/wt/paper-v070"))[0]
    assert "--no-diar-native" in start.argv
    assert SYSTEMS["A"].env_file["ENGINE_DIARIZER_BACKEND"] == "pyannote"
    assert "--no-diar-native" not in plan.stack_up_steps(SYSTEMS["B"], Path("/wt"))[0].argv


def test_b_fp16_differs_from_b_only_in_the_compute_type():
    b, f = SYSTEMS["B"], SYSTEMS["B-fp16"]
    assert (
        f.env_file["WHISPER_COMPUTE_TYPE"] == "float16"
        and b.env_file["WHISPER_COMPUTE_TYPE"] is None
    )
    assert (f.start_flags, f.bench_flags, f.diarization_provider) == (
        b.start_flags,
        b.bench_flags,
        b.diarization_provider,
    )


def test_the_environment_probe_refuses_a_system_that_is_not_what_it_claims():
    spec = SYSTEMS["B-fp16"]
    observed = plan.parse_env_probe(
        "ENGINE_DIARIZER_BACKEND=native\nENGINE_DIARIZER_REQUIRE_SIDECAR=true\nWHISPER_COMPUTE_TYPE=\n"
    )
    bad = plan.check_env(spec, observed)
    assert len(bad) == 1 and "WHISPER_COMPUTE_TYPE" in bad[0] and "float16" in bad[0]
    assert (
        plan.check_env(
            spec,
            {
                "ENGINE_DIARIZER_BACKEND": "native",
                "ENGINE_DIARIZER_REQUIRE_SIDECAR": "true",
                "WHISPER_COMPUTE_TYPE": "float16",
            },
        )
        == []
    )


def test_bench_step_is_a_sequential_upload_pass_keeping_uploads_and_asks_for_whisper_native_on_c():
    step = plan.bench_step(
        SYSTEMS["C"], Path("c.json"), Path("/a"), Path("/o"), label="L", total_audio_s=1000
    )
    for flag in ("--upload", "--keep-uploads", "--sequential"):
        assert flag in step.argv
    assert step.argv[step.argv.index("--gpu-id") + 1] == "1"
    assert step.argv[step.argv.index("--asr-family") + 1] == "whisper"
    assert step.argv[step.argv.index("--asr-runtime") + 1] == "native"
    assert step.sampled and step.env["COMPOSE_PROJECT_NAME"] == "otfresh-ppc"
    assert (
        "--asr-family"
        not in plan.bench_step(
            SYSTEMS["B"], Path("c"), Path("/a"), Path("/o"), label="L", total_audio_s=1
        ).argv
    )


def test_scores_cover_asr_and_der_against_segment_and_word_references():
    (group,) = plan.groups_of("paper_timing_t3", ["IS1009a"])
    paths = plan.LegPaths(Path("/raw"), Path("/docs"))
    got = plan.score_steps(
        SYSTEMS["C"], group, Path("/h"), Path("/refs"), paths, _MAIN, Path("/e.json")
    )
    assert len(got) == 3
    assert "--whisper-spelling" in got[0].argv
    assert got[0].argv[got[0].argv.index("--tcpwer-collar") + 1] == "5"
    default = plan.score_steps(SYSTEMS["C"], group, Path("/h"), Path("/refs"), paths, _MAIN, None)
    assert "--whisper-spelling" not in default[0].argv and "whisper" in default[0].argv
    assert (
        "--ref-turns" not in got[1].argv
        and got[2].argv[got[2].argv.index("--ref-turns") + 1] == "words"
    )
    assert got[2].argv[got[2].argv.index("--ref") + 1] == "/refs/ami"
    assert (
        paths.score("C", "paper_timing_t3", "ami", "diar_words").name
        == "scores_C_paper_timing_t3_ami_diar_words.json"
    )


def test_karpathy_audio_and_references_live_under_the_main_checkout():
    spec = dataset_spec("karpathy", _MAIN)
    assert spec.audio_root == spec.rttm_root and str(spec.audio_root).startswith("/main/benchmark/")
    with pytest.raises(ValueError):
        dataset_spec("earnings21", _MAIN)


def test_the_accuracy_leg_dry_run_lists_stack_references_benchmark_export_scores_and_stop():
    lines = _dry("A-C", sets=("paper_timing_t3",), only=("IS1009a",))
    text = "\n".join(lines).replace("'", "")
    order = [
        text.index(x)
        for x in (
            "opentr.sh start dev --fresh ppc",
            "build_word_refs.py",
            "benchmark_parallel.py",
            "export_hypotheses.py",
            "score_asr_parity.py",
            "score_diar_parity.py",
            "opentr.sh stop --fresh ppc",
        )
    ]
    assert order == sorted(order)
    assert "--ref-turns words" in text and "[python] write-run-0" in text
    assert "/mnt/nas/datasets/speech" in text and "--db-container {db_container}" in text


def test_a_v070_leg_probes_the_worker_environment_before_any_upload_but_the_engine_leg_does_not():
    text = "\n".join(_dry("A-B", sets=("paper_timing_t3",), only=("IS1009a",))).replace("'", "")
    assert "docker exec {worker_container}" in text and "[python] verify-env" in text
    assert text.index("verify-env") < text.index("benchmark_parallel.py")
    assert "verify-env" not in "\n".join(_dry("A-C", sets=("paper_timing_t3",), only=("IS1009a",)))


def test_no_leg_touches_gpu_zero_and_every_step_has_a_timeout():
    for leg in ACCURACY_LEGS:
        for line in _dry(leg, only=("IS1009a", "ES2004a", "Bro011", "karpathy_full")):
            assert "CUDA_VISIBLE_DEVICES=0" not in line and "--gpu-device 0" not in line
    spec = SYSTEMS["C"]
    steps_ = [*plan.stack_up_steps(spec, Path("/w")), *plan.stack_down_steps(spec, Path("/w"))]
    assert all(s.timeout_s > 0 for s in steps_)


def test_a_selection_that_matches_nothing_exits_with_usage_error():
    lines: list[str] = []
    opts = run.Options(
        dry_run=True, window_id="d", sets=("paper_tonight_icsi4",), only=("IS1009a",)
    )
    assert run.accuracy_leg("A-C", opts, lines.append) == 2


def test_timing_session_dry_run_has_one_warmup_and_two_timed_passes_in_seeded_orders():
    lines: list[str] = []
    assert (
        run.timing_session("W1", "C", run.Options(dry_run=True, window_id="d"), lines.append) == 0
    )
    text = "\n".join(lines)
    assert text.count("benchmark_parallel.py") == 3
    assert text.count("[python] write-run-") == 3
    assert "T-C-W1-warmup0" in text and "T-C-W1-timed2" in text
    assert (
        text.index("opentr.sh start")
        < text.index("benchmark_parallel.py")
        < text.index("opentr.sh stop")
    )


def test_cli_run_and_window_dry_runs_exit_zero_and_unknown_legs_exit_two(capsys):
    assert (
        cli.main(
            ["run", "--leg", "A-B", "--dry-run", "--set", "paper_timing_t3", "--only", "ES2004a"]
        )
        == 0
    )
    assert "ppb" in capsys.readouterr().out
    assert cli.main(["run", "--leg", "T-A", "--window", "W1", "--dry-run"]) == 0
    assert cli.main(["run", "--leg", "T-C", "--dry-run"]) == 2
    assert cli.main(["run", "--leg", "X-Z", "--dry-run"]) == 2
    capsys.readouterr()
    assert cli.main(["window", "--window", "W2", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert out.count("opentr.sh start dev --fresh") == 3 and "SKIP" not in out


def test_cli_schedule_prints_seeded_orders(capsys):
    assert cli.main(["schedule", "--window", "W1"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert [s["system"] for s in doc["sessions"]] == list(schedule.WINDOWS["W1"])
    assert [p["kind"] for p in doc["sessions"][0]["passes"]] == ["warmup", "timed", "timed"]


def test_every_timing_leg_names_a_known_system():
    assert set(TIMING_LEGS.values()) == set(SYSTEMS)


def test_forced_alignment_is_switched_on_after_the_stack_is_up_and_off_before_it_stops():
    lines: list[str] = []
    opts = run.Options(dry_run=True, window_id="w6", forced_alignment=("en",), only=("IS1009a",))
    assert run.timing_session("W1", "C", opts, lines.append) == 0
    text = "\n".join(lines).replace("'", "")
    assert text.count("forced-alignment --languages en") == 1
    assert text.count("forced-alignment --reset") == 1
    order = [
        text.index(x)
        for x in (
            "opentr.sh start dev --fresh ppc",
            "forced-alignment --languages en",
            "benchmark_parallel.py",
            "forced-alignment --reset",
            "opentr.sh stop --fresh ppc",
        )
    ]
    assert order == sorted(order)
    assert "/T-C-align/" in text and "T-C-align-W1-warmup0" in text


def test_forced_alignment_is_ignored_for_a_v070_system_and_the_leg_keeps_its_name():
    lines: list[str] = []
    opts = run.Options(dry_run=True, window_id="w6", forced_alignment=("en",), only=("IS1009a",))
    assert run.timing_session("W1", "B", opts, lines.append) == 0
    text = "\n".join(lines)
    assert "forced-alignment" not in text and "/T-B/" in text


def test_forced_alignment_command_sets_and_resets_through_the_admin_api(monkeypatch, capsys):
    calls: list[tuple[str, str, object]] = []

    def fake(method, path, body=None):
        calls.append((method, path, body))
        return type("R", (), {"json": lambda self: {"forced_alignment_languages": "en,de"}})()

    monkeypatch.setattr(admin, "_call", fake)
    assert cli.main(["forced-alignment", "--languages", "en,de"]) == 0
    assert cli.main(["forced-alignment", "--reset"]) == 0
    assert calls == [
        ("POST", "/api/admin/engine-settings/update", {"forced_alignment_languages": "en,de"}),
        ("DELETE", "/api/admin/engine-settings/forced_alignment_languages", None),
    ]
    assert "en,de" in capsys.readouterr().out

    def refuse(*_a, **_k):
        raise admin.AdminError("down")

    monkeypatch.setattr(admin, "_call", refuse)
    assert cli.main(["forced-alignment", "--reset"]) == admin.EXIT_UNREACHABLE
