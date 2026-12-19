"""Baseline-3, the native Whisper dev loop (scripts/bench/wn_oracle/run-baseline3.sh, baseline3.py).

The three files are named once (docs/results/benchmark-corpus/parity_baseline3.json) and must resolve
to entries of the corpus manifests that describe them. The script must refuse GPU 0 before it
plans anything, decode both engines on the same windows, score the system directories, and the
table must report both sides per file and pooled, showing a side that has not run as "-".
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_DIR = _REPO / "scripts" / "bench" / "wn_oracle"
_CORPUS = _REPO / "docs" / "results" / "benchmark-corpus"
_MANIFEST = _CORPUS / "parity_baseline3.json"
_SCRIPT = _DIR / "run-baseline3.sh"
if str(_DIR) not in sys.path:
    sys.path.insert(0, str(_DIR))

import baseline3

_IDS = ["karpathy_full", "ES2004a", "IS1009a"]
_ENV = {
    k: v for k, v in os.environ.items() if k not in {"OT_FORBIDDEN_GPUS", "CUDA_VISIBLE_DEVICES"}
}


def test_the_manifest_names_the_three_files_in_their_corpus_manifests() -> None:
    files = baseline3.load_manifest(_MANIFEST)
    assert [f["recording_id"] for f in files] == _IDS
    for entry in files:
        corpus = json.loads((_CORPUS / entry["manifest"]).read_text())
        match = [f for f in corpus["files"] if f.get("recording_id") == entry["recording_id"]]
        assert len(match) == 1, entry
        assert match[0]["duration_s"] == entry["duration_s"], entry
        assert entry["audio_root"] in {"karpathy", "datasets"}
        assert entry["refs"] in {"karpathy", "ami"}


def test_the_plan_groups_files_by_corpus_manifest_and_audio_root() -> None:
    lines = baseline3.plan_lines(baseline3.load_manifest(_MANIFEST))
    assert lines == [
        "parity_karpathy.json\tkarpathy\tkarpathy_full",
        "parity_ami_test16.json\tdatasets\tES2004a,IS1009a",
        "refs\tkarpathy_full\tkarpathy",
        "refs\tES2004a\tami",
        "refs\tIS1009a\tami",
    ]


def test_an_entry_without_its_audio_root_is_refused(tmp_path: Path) -> None:
    bad = tmp_path / "m.json"
    bad.write_text(json.dumps({"files": [{"recording_id": "x", "manifest": "m", "refs": "r"}]}))
    with pytest.raises(SystemExit, match="audio_root"):
        baseline3.load_manifest(bad)


def _run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(_SCRIPT), *args],
        capture_output=True,
        text=True,
        env=env or _ENV,
        timeout=60,
        check=False,
    )


def test_the_script_documents_itself() -> None:
    done = _run("--help")
    assert done.returncode == 0
    for flag in ("--gpu", "--model", "--beam", "--dry-run", "--native-device"):
        assert flag in done.stdout


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--gpu", "0"],
        ["--gpu", "1,0"],
        ["--gpu", "x"],
        ["--gpu", "1,2"],
        ["--gpu", "1", "--beam", "0"],
        ["--gpu", "1", "--native-device", "gpu0"],
    ],
)
def test_the_script_refuses_before_planning_anything(args: list[str]) -> None:
    done = _run("--dry-run", *args)
    assert done.returncode == 2, done.stdout
    assert "+ " not in done.stdout


def test_the_forbidden_list_is_honoured() -> None:
    env = {**_ENV, "OT_FORBIDDEN_GPUS": "0,1"}
    assert _run("--dry-run", "--gpu", "1", env=env).returncode == 2
    assert _run("--dry-run", "--gpu", "2", env=env).returncode == 0


def _main_checkout() -> Path:
    common = subprocess.run(
        ["git", "-C", str(_REPO), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return Path(common).parent


def test_the_dry_run_plans_both_engines_on_the_same_windows_then_scores_and_tables() -> None:
    done = _run("--dry-run", "--gpu", "1")
    assert done.returncode == 0, done.stderr
    steps = [line[2:] for line in done.stdout.splitlines() if line.startswith("+ ")]
    out = f"{_main_checkout()}/benchmark/results/v080/baseline3/"
    assert all(out in s for s in steps if "hyp " in s or "transcribe" in s), steps
    fw = [s for s in steps if "oracle_real_faster_whisper.py hyp " in s]
    assert len(fw) == 2
    assert "--recordings karpathy_full " in fw[0] and "karpathy_kwSVtQ7dziU " in fw[0]
    assert (
        "--recordings ES2004a,IS1009a " in fw[1]
        and "--audio-root /mnt/nas/datasets/speech " in fw[1]
    )
    assert all("--beam 5 " in s and "/wn-fw-models/turbo " in s for s in fw)
    run = re.search(r"--out (\S+)/fw$", fw[0])
    assert run and all(s.endswith(f"--out {run[1]}/fw") for s in fw)
    native = [s for s in steps if " transcribe " in s]
    assert len(native) == 1
    assert f"--windows {run[1]}/fw/windows " in native[0]
    assert "--recordings karpathy_full,ES2004a,IS1009a " in native[0]
    assert "--device cuda " in native[0] and "--features kernels" in native[0]
    scores = [s for s in steps if "score_asr_parity.py" in s]
    hyps = [re.findall(r"--hyp (\S+)", s) for s in scores]
    assert hyps == [[f"{run[1]}/fw/<system>"], [f"{run[1]}/native/<system>"]]
    assert all(f"--ref {run[1]}/refs " in s for s in scores)
    links = [s for s in steps if s.startswith("ln -sfn ")]
    assert [s.split()[-1] for s in links] == [f"{run[1]}/refs/{i}.json" for i in _IDS]
    assert steps[-1].startswith("python3 ") and " table " in steps[-1]
    assert all("CUDA_VISIBLE_DEVICES" not in s for s in steps)


def test_windows_from_hands_the_regions_to_the_faster_whisper_leg_only(tmp_path: Path) -> None:
    done = _run("--dry-run", "--gpu", "1", "--windows-from", str(tmp_path / "A1-fw"))
    assert done.returncode == 0, done.stderr
    steps = [line[2:] for line in done.stdout.splitlines() if line.startswith("+ ")]
    fw = [s for s in steps if "oracle_real_faster_whisper.py hyp " in s]
    assert len(fw) == 2 and all(f"--speech-regions {tmp_path}/A1-fw/regions.json " in s for s in fw)
    # ot-whisper decodes the windows the faster-whisper leg dumped, so it needs no flag of its own.
    native = [s for s in steps if " transcribe " in s]
    assert len(native) == 1 and "--speech-regions" not in native[0]
    plain = _run("--dry-run", "--gpu", "1").stdout
    assert "--speech-regions" not in plain


def test_windows_from_a_directory_without_regions_is_refused_before_any_step(
    tmp_path: Path,
) -> None:
    done = _run("--gpu", "1", "--windows-from", str(tmp_path))
    assert done.returncode == 2, done.stdout
    assert "regions.json" in done.stderr
    assert "+ " not in done.stdout


def test_the_oracle_passes_regions_through_not_through_clip_timestamps() -> None:
    source = (_DIR / "oracle_real_faster_whisper.py").read_text()
    assert "replaces_vad" in source and "clip_timestamps=" not in source.split("def cmd_hyp")[1]


def _side(
    run: Path,
    side: str,
    words: dict[str, list[str]],
    tokens: dict[str, list[list[int]]],
    walls: dict[str, float],
) -> None:
    """One engine's hypothesis run under ``run/side`` in the layout both engines write."""
    system = run / side / f"{side}-sys"
    system.mkdir(parents=True)
    for rid, ws in words.items():
        doc = {"recording_id": rid, "words": [{"w": w} for w in ws]}
        (system / f"{rid}.json").write_text(json.dumps(doc))
    files = [{"recording_id": r, "audio_s": 100.0, "wall_s": w} for r, w in walls.items()]
    (run / side / f"timing.{side}-sys.json").write_text(json.dumps({"files": files}))
    (run / side / f"tokens.{side}-sys.json").write_text(json.dumps({"recordings": tokens}))


def _scores(run: Path, side: str, wer: dict[str, float], total: float) -> None:
    doc = {
        "aggregate": {"wer": {"value": total}},
        "recordings": {r: {"wer": {"value": v}} for r, v in wer.items()},
    }
    (run / f"scores.{side}.json").write_text(json.dumps(doc))


def test_the_table_puts_both_engines_side_by_side_per_file_and_in_total(tmp_path: Path) -> None:
    ids = ["a", "b"]
    _side(
        tmp_path,
        "fw",
        {"a": ["x", "y", "z"], "b": ["p"]},
        {"a": [[1, 2], [3]], "b": [[4]]},
        {"a": 1.0, "b": 3.0},
    )
    _side(
        tmp_path,
        "native",
        {"a": ["x", "q", "z", "w"], "b": ["p"]},
        {"a": [[1, 2], [5]], "b": [[4]]},
        {"a": 10.0, "b": 30.0},
    )
    _scores(tmp_path, "fw", {"a": 0.1, "b": 0.2}, 0.15)
    _scores(tmp_path, "native", {"a": 0.3, "b": 0.2}, 0.25)
    rows = baseline3.summarize(tmp_path, ids)
    assert rows["a"]["wer"] == {"fw": 0.1, "native": 0.3}
    assert rows["total"]["wer"] == {"fw": 0.15, "native": 0.25}
    assert rows["a"]["rtf"] == {"fw": 0.01, "native": 0.1}
    assert rows["total"]["rtf"] == {"fw": 0.02, "native": 0.2}
    assert rows["a"]["token_diff_windows"] == 1 and rows["b"]["token_diff_windows"] == 0
    assert rows["total"]["token_diff_windows"] == 1
    assert rows["a"]["word_diffs"] == 2, "y -> q replaced, w inserted"
    assert rows["total"]["word_diffs"] == 2
    table = baseline3.render(rows)
    assert re.search(r"^a\s+0\.1000 \| 0\.3000", table, re.M), table
    assert re.search(r"^total\s+0\.1500 \| 0\.2500", table, re.M), table


def test_a_side_that_did_not_run_is_shown_as_not_run(tmp_path: Path) -> None:
    _side(tmp_path, "fw", {"a": ["x"]}, {"a": [[1]]}, {"a": 1.0})
    _scores(tmp_path, "fw", {"a": 0.1}, 0.1)
    out = subprocess.run(
        [
            sys.executable,
            str(_DIR / "baseline3.py"),
            "table",
            "--manifest",
            str(_MANIFEST),
            "--out",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert list(summary) == [*_IDS, "total"]
    assert summary["total"]["wer"] == {"fw": 0.1, "native": None}
    assert summary["total"]["rtf"]["fw"] is None, "fw timed one of the three files only"
    assert summary["total"]["token_diff_windows"] is None
    assert summary["total"]["word_diffs"] is None
    assert "0.1000 | -" in out.stdout


def test_windows_of_different_counts_are_not_compared() -> None:
    assert baseline3.token_differences([[1]], [[1], [2]]) is None
    assert baseline3.word_differences(["a", "b"], ["a", "b"]) == 0
    assert baseline3.word_differences([], ["a", "b"]) == 2


def _timed_side(
    run: Path, side: str, words: list[tuple[str, float]], tokens: list[list[int]]
) -> None:
    """One recording ``r`` of one engine, words with start times."""
    system = run / side / f"{side}-sys"
    system.mkdir(parents=True)
    doc = {"recording_id": "r", "words": [{"w": w, "start": s, "end": s + 0.2} for w, s in words]}
    (system / "r.json").write_text(json.dumps(doc))
    (run / side / f"tokens.{side}-sys.json").write_text(json.dumps({"recordings": {"r": tokens}}))


def _dump_windows(run: Path, ranges: list[list[list[int]]]) -> None:
    rec = run / "fw" / "windows" / "r"
    rec.mkdir(parents=True)
    (rec / "windows.json").write_text(json.dumps({"windows": [{"ranges": r} for r in ranges]}))


def test_word_starts_are_compared_with_faster_whispers_on_identical_token_windows(
    tmp_path: Path,
) -> None:
    # Window 0 (0-10 s) decodes the same tokens on both sides: three words compared, starts
    # 0.00, 0.02 and 0.06 s apart. Window 1 (20-30 s) differs in tokens and is not compared.
    _timed_side(tmp_path, "fw", [("a", 1.0), ("b", 2.0), ("c", 3.0), ("d", 21.0)], [[1], [2]])
    _timed_side(tmp_path, "native", [("a", 1.0), ("b", 2.02), ("c", 3.06), ("e", 25.0)], [[1], [3]])
    _dump_windows(tmp_path, [[[0, 160_000]], [[320_000, 480_000]]])
    got = baseline3.start_agreement(tmp_path, "r")
    assert got == {"words": 3, "within_20ms": 2, "within_100ms": 3, "windows": 1}
    rows = baseline3.summarize(tmp_path, ["r"])
    assert rows["r"]["start_vs_fw"] == {"within_20ms": 2 / 3, "within_100ms": 1.0, "words": 3}
    assert rows["total"]["start_vs_fw"] == rows["r"]["start_vs_fw"]
    assert re.search(r"0\.6667 \| 1\.0000 \(3\)", baseline3.render(rows)), baseline3.render(rows)


def test_a_window_whose_words_differ_is_not_compared_and_a_missing_side_is_not_run(
    tmp_path: Path,
) -> None:
    _timed_side(tmp_path, "fw", [("a", 1.0), ("b", 2.0)], [[1]])
    _timed_side(tmp_path, "native", [("a", 1.0), ("x", 2.0)], [[1]])
    _dump_windows(tmp_path, [[[0, 160_000]]])
    assert baseline3.start_agreement(tmp_path, "r") == {
        "words": 0,
        "within_20ms": 0,
        "within_100ms": 0,
        "windows": 0,
    }
    assert baseline3.start_agreement(tmp_path / "nothing", "r") is None
