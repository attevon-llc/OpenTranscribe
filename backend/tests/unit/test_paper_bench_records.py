"""Run schema, stage taxonomy, model table, result assembly, stats collection, numbers and figures."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from bench_parallel import gpu_telemetry as gt
from paper_bench import collect
from paper_bench import figures
from paper_bench import manifest
from paper_bench import numbers
from paper_bench import results
from paper_bench import schema
from paper_bench import stages

pytestmark = pytest.mark.unit


def _run_doc(**over):
    doc = {
        "schema": "ot-paper-run/v1",
        "leg": "T-C",
        "window_id": "W1",
        "pass": {
            "index": 1,
            "kind": "timed",
            "order_seed": 5,
            "order": ["r1", "r2"],
            "start_utc": "2026-12-08T22:00:00Z",
            "end_utc": "2026-12-08T22:10:00Z",
        },
        "system": {"id": "C", "code_commit": "abcdef0123"},
        "identity": {"commit": "abcdef0123", "gpu": {"index": 1, "pci_bus_id": "00000000:04:00.0"}},
        "gpu": {"index": 1, "pci_bus_id": "00000000:04:00.0", "emulated": False},
        "preflight": {"ok": True, "load1": 3.0},
        "files": [
            {
                "recording_id": "r1",
                "duration_s": 100.0,
                "status": "completed",
                "wall_s": 2.0,
                "result_sha256": "h1",
            },
            {
                "recording_id": "r2",
                "duration_s": 200.0,
                "status": "completed",
                "wall_s": 4.0,
                "result_sha256": "h2",
            },
        ],
        "raw": {"dir": "benchmark/results/x"},
    }
    doc.update(over)
    return doc


def test_a_complete_run_validates_and_round_trips(tmp_path: Path):
    path = tmp_path / "run-1.json"
    schema.write_run(path, _run_doc())
    again = schema.load_run(path)
    assert again.pass_.kind == "timed"
    assert again.files[1].wall_s == 4.0
    assert json.loads(path.read_text())["schema"] == "ot-paper-run/v1"


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (lambda d: d.pop("identity"), "identity"),
        (lambda d: d.update(identity={"commit": "x"}), "gpu block"),
        (lambda d: d["gpu"].pop("emulated"), "emulated"),
        (lambda d: d.pop("preflight"), "preflight"),
        (lambda d: d["pass"].update(order=[]), "seed and the order"),
        (lambda d: d["files"][0].update(surprise=1), "surprise"),
        (lambda d: d["system"].update(id="D"), "id"),
        (lambda d: d.update(files=[]), "files"),
    ],
)
def test_a_run_missing_the_facts_that_make_it_readable_is_rejected(
    tmp_path: Path, mutate, needle: str
):
    doc = _run_doc()
    mutate(doc)
    with pytest.raises(schema.ValidationError, match=needle):
        schema.write_run(tmp_path / "run.json", doc)
    assert not (tmp_path / "run.json").exists()


def test_an_accuracy_pass_needs_neither_preflight_nor_order():
    doc = _run_doc()
    doc["pass"].update(kind="accuracy", order_seed=None, order=[])
    doc.pop("preflight")
    assert schema.validate_run(doc).pass_.kind == "accuracy"


def test_v070_stage_seconds_use_the_taxonomy_columns():
    row = {
        "dispatch_timestamp_ms": 1000,
        "preprocess_end_ms": 3500,
        "gpu_received_ms": 4000,
        "gpu_end_ms": 14_000,
        "postprocess_received_ms": 14_500,
        "postprocess_end_ms": None,
    }
    assert stages.v070_stage_seconds(row) == {"ingest_decode": 2.5, "gpu_task": 10.0}


def test_model_table_reads_the_manifest_as_written(tmp_path: Path):
    path = tmp_path / "manifest.toml"
    path.write_text(
        'schema = 1\n[sets.diar]\nrepository = "o/r"\nrevision = "'
        + "a" * 40
        + '"\nlicense = "CC-BY-4.0"\n'
        '[[sets.diar.files]]\nname = "x.bin"\nsize = 1\nsha256 = "' + "b" * 64 + '"\n'
        '[[sets.diar.files]]\nname = "y.bin"\nsize = 0\nsha256 = ""\n'
        '[sets.vad]\nsource = "url"\nrevision = "v6"\n'
    )
    rows = manifest.model_table(path)
    assert [r["set"] for r in rows] == ["diar", "vad"]
    assert rows[0]["n_files"] == 2 and rows[0]["n_unlocked"] == 1
    assert rows[1]["repository"] is None and rows[1]["source"] == "url"
    assert (
        manifest.latex_rows(rows)
        .splitlines()[0]
        .startswith("diar & o/r & aaaaaaaaaaaa & CC-BY-4.0")
    )
    assert len(rows[0]["files_sha256"]) == 64


def test_the_real_engine_manifest_has_a_pinned_diar_set():
    rows = {
        r["set"]: r
        for r in manifest.model_table(_SCRIPTS.parents[1] / "engine" / "models" / "manifest.toml")
    }
    assert rows["diar"]["repository"] == "avencera/speakrs-models"
    assert len(rows["diar"]["revision"]) == 40


def test_result_hash_ignores_the_system_label_and_changes_with_a_word():
    base = {
        "words": [{"w": "a", "start": 0.0, "end": 1.0, "speaker": "S0"}],
        "turns": [],
        "duration_s": 5.0,
    }
    assert results.result_sha256({**base, "system": "B"}) == results.result_sha256(
        {**base, "system": "C"}
    )
    other = {**base, "words": [{"w": "b", "start": 0.0, "end": 1.0, "speaker": "S0"}]}
    assert results.result_sha256(other) != results.result_sha256(base)


def _sample(t: float, process_mib: int, power: float | None, mask: int = 0):
    gpu = gt.GpuReading("00000000:04:00.0", process_mib + 300, 50, 60.0, power, 1800, 9000, mask)
    procs = [gt.ProcessMemory(1, process_mib, "00000000:04:00.0", "p")]
    return gt.TelemetrySample(t, gpu, procs, 3.0, {"engine": int(t * 1e6)})


def test_build_files_attributes_telemetry_to_each_files_window(tmp_path: Path):
    hyp_dir = tmp_path / "hyp"
    hyp_dir.mkdir()
    (hyp_dir / "r1.json").write_text(
        json.dumps({"recording_id": "r1", "words": [], "turns": [], "duration_s": 100.0})
    )
    manifests = [
        {
            "files": [
                {"filename": "a/r1.wav", "recording_id": "r1", "duration_s": 100.0, "sha256": "s1"}
            ]
        }
    ]
    metrics = {
        "files": [
            {
                "uuid": "11111111-1111-1111-1111-111111111111",
                "filename": "a/r1.wav",
                "status": "completed",
                "wall_elapsed_s": 2.0,
                "start_epoch_s": 10.0,
                "end_epoch_s": 12.0,
            }
        ]
    }
    samples = [
        _sample(9.0, 9999, 50.0),
        _sample(10.0, 1000, 100.0),
        _sample(11.0, 1500, 100.0),
        _sample(12.0, 1200, 100.0),
    ]
    timing = {
        "11111111-1111-1111-1111-111111111111": {
            "dispatch_timestamp_ms": 0,
            "preprocess_end_ms": 1500,
        }
    }
    (row,) = results.build_files(metrics, manifests, [hyp_dir], samples, timing)
    assert row["recording_id"] == "r1"
    assert row["wall_s"] == 2.0 and row["rtf"] == pytest.approx(0.02)
    assert row["peak_vram_process_mib"] == 1500  # the 9999 MiB sample is outside the window
    assert row["energy_j"] == pytest.approx(200.0)  # 100 W over 2 s
    assert row["cpu_s"] == {"engine": 2.0}
    assert row["stage_s"] == {"ingest_decode": 1.5}
    assert row["result_sha256"] == results.result_sha256(
        json.loads((hyp_dir / "r1.json").read_text())
    )


def test_a_file_missing_from_every_manifest_is_an_error():
    with pytest.raises(ValueError, match="no corpus manifest"):
        results.build_files(
            {"files": [{"uuid": "u", "filename": "zzz.wav"}]}, [{"files": []}], [], [], {}
        )


def test_pipeline_timing_query_uses_only_constant_columns_and_parsed_uuids():
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["sql"] = cmd[-1]
        row = dict.fromkeys(stages.RECORDED_COLUMNS) | {"dispatch_timestamp_ms": 5}
        return SimpleNamespace(stdout=f"22222222-2222-2222-2222-222222222222\t{json.dumps(row)}\n")

    got = results.fetch_pipeline_timing("pg", ["22222222-2222-2222-2222-222222222222"], fake_run)
    assert got == {"22222222-2222-2222-2222-222222222222": {"dispatch_timestamp_ms": 5}}
    assert "22222222-2222-2222-2222-222222222222" in seen["sql"]
    with pytest.raises(ValueError):
        results.fetch_pipeline_timing("pg", ["1'; DROP TABLE x;--"], fake_run)
    assert isinstance(subprocess.run, object)


# ---- collect, numbers, figures ---------------------------------------------------------------


def _score_doc(system: str, kind: str, errors: dict[str, tuple[float, float]]) -> dict:
    metric = {"asr": "wer", "diar_words": "der_collar_0.25"}[kind]
    return {
        "schema": "ot-parity-score/v1",
        "kind": "asr" if kind == "asr" else "diar",
        "system": system,
        "recordings": {rid: {metric: {"value": e / n, "n": n}} for rid, (e, n) in errors.items()},
    }


def _write_scores(root: Path):
    ids = ["r1", "r2", "r3", "r4", "r5"]
    ref = {rid: 1000.0 * (i + 1) for i, rid in enumerate(ids)}
    for system, scale in (("B", 0.05), ("C", 0.0505)):
        errs = {rid: (n * scale * (1 + 0.01 * i), n) for i, (rid, n) in enumerate(ref.items())}
        for kind in ("asr", "diar_words"):
            path = root / f"A-{system}" / f"scores_{system}_paper_tonight_ami8_ami_{kind}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(_score_doc(system, kind, errs)))


def _write_timing_runs(root: Path):
    for system, wall in (("B", 20.0), ("C", 10.0)):
        for index in (1, 2):
            doc = (
                _run_doc(
                    system={"id": system, "code_commit": "abcdef0123"},
                    leg=f"T-{system}",
                    pass_={},
                )
                if False
                else _run_doc(leg=f"T-{system}")
            )
            doc["system"] = {"id": system, "code_commit": "abcdef0123"}
            doc["pass"]["index"] = index
            doc["files"] = [
                {
                    "recording_id": "r1",
                    "duration_s": 100.0,
                    "status": "completed",
                    "wall_s": wall + index,
                    "result_sha256": "h1",
                    "peak_vram_process_mib": 3000 if system == "B" else 2000,
                },
                {
                    "recording_id": "r2",
                    "duration_s": 200.0,
                    "status": "completed",
                    "wall_s": 2 * wall + index,
                    "result_sha256": "h2",
                    "peak_vram_process_mib": 3100 if system == "B" else 2100,
                },
                {
                    "recording_id": "r3",
                    "duration_s": 300.0,
                    "status": "completed",
                    "wall_s": 3 * wall + index,
                    "result_sha256": "h3",
                    "peak_vram_process_mib": 3200 if system == "B" else 2200,
                },
            ]
            schema.write_run(root / f"T-{system}" / "W1" / f"run-{index}.json", doc)


def test_stats_document_from_synthetic_results(tmp_path: Path):
    _write_scores(tmp_path)
    _write_timing_runs(tmp_path)
    thresholds = (
        _SCRIPTS.parents[1] / "docs" / "results" / "benchmark-corpus" / "parity_thresholds.json"
    )
    doc = collect.build_stats(tmp_path, thresholds, n_resamples=500, seed=11)
    wer_c = doc["accuracy"]["asr"]["ami"]["wer"]["C"]
    assert wer_c["n_recordings"] == 5
    assert wer_c["value"] == pytest.approx(0.0505 * 1.02, rel=0.02)
    assert doc["accuracy"]["asr"]["meetings"]["wer"]["B"]["n_recordings"] == 5
    cmp = doc["comparisons"]["asr"]["meetings"]["wer"]["C-B"]
    assert cmp["margin"] == 0.003 and cmp["margin_source"] == "whisper.wer"
    assert cmp["estimate"] == pytest.approx(0.0005 * 1.02, rel=0.05)
    assert cmp["equivalent"] is True and cmp["verdict"] in {"equivalent", "better"}
    pair = doc["speed"]["pairs"]["B/C"]["with_flagged"]
    assert pair["ratio"] == pytest.approx(2.0, rel=0.05)
    assert pair["h1_supported"] is True and pair["n_passes"] == [2, 2]
    assert doc["identity"]["C"]["identity_rate"] == 1.0
    assert doc["memory"]["h3_c_below_b_on_every_file"] is True
    assert doc["n_run_files"] == 4


def test_results_of_legs_outside_the_pre_registration_never_reach_the_statistics(tmp_path: Path):
    _write_scores(tmp_path)
    _write_timing_runs(tmp_path)
    thresholds = (
        _SCRIPTS.parents[1] / "docs" / "results" / "benchmark-corpus" / "parity_thresholds.json"
    )
    before = collect.build_stats(tmp_path, thresholds, n_resamples=300, seed=11)
    # a forced-alignment leg of system C: ten times slower, errors ten times higher
    doc = json.loads((tmp_path / "T-C" / "W1" / "run-1.json").read_text())
    doc["leg"] = "T-C-align"
    for f in doc["files"]:
        f["wall_s"] *= 10
    schema.write_run(tmp_path / "T-C-align" / "W6" / "run-1.json", doc)
    (tmp_path / "A-C-align").mkdir()
    (tmp_path / "A-C-align" / "scores_C_paper_tonight_ami8_ami_asr.json").write_text(
        json.dumps(_score_doc("C", "asr", {"r1": (900.0, 1000.0)}))
    )
    after = collect.build_stats(tmp_path, thresholds, n_resamples=300, seed=11)
    assert after == before | {"n_run_files": before["n_run_files"]}
    assert after["n_run_files"] == 4


def test_numbers_tex_has_letters_only_macro_names_and_the_values(tmp_path: Path):
    _write_scores(tmp_path)
    _write_timing_runs(tmp_path)
    thresholds = (
        _SCRIPTS.parents[1] / "docs" / "results" / "benchmark-corpus" / "parity_thresholds.json"
    )
    doc = collect.build_stats(tmp_path, thresholds, n_resamples=300, seed=11)
    tex = numbers.tex_numbers(doc)
    assert "\\newcommand{\\accAsrAmiWerC}{0.05" in tex
    assert "\\newcommand{\\speedBCWithFlaggedRatio}{1.9" in tex
    assert "\\newcommand{\\identityC}{1.0000}" in tex
    for line in tex.splitlines()[1:]:
        name = line.split("{")[1].rstrip("}").lstrip("\\")
        assert name.isalpha(), name
    assert numbers.macro_name("diar", "der_collar_0.25") == "diarDerCollarZeroTwoFive"


def test_figures_are_written_as_pdf(tmp_path: Path):
    _write_scores(tmp_path)
    _write_timing_runs(tmp_path)
    thresholds = (
        _SCRIPTS.parents[1] / "docs" / "results" / "benchmark-corpus" / "parity_thresholds.json"
    )
    doc = collect.build_stats(tmp_path, thresholds, n_resamples=300, seed=11)
    acc = figures.accuracy_figure(doc, tmp_path / "fig" / "acc.pdf")
    spd = figures.speed_figure(doc, tmp_path / "fig" / "speed.pdf")
    assert acc is not None and acc.read_bytes().startswith(b"%PDF")
    assert spd is not None and spd.read_bytes().startswith(b"%PDF")
    assert figures.speed_figure({}, tmp_path / "none.pdf") is None
