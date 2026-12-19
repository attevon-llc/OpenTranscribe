"""The human report of a benchmark run (scripts/bench/run_report.py).

Synthetic runs only: ten-word meetings with hand-derived errors, no media and no stack. The numbers
of the report must equal the scorer CLIs' own, the deltas must have the right sign and size, a
recording with no reference must carry speed only, and the Markdown, the HTML and the paper's
``numbers.tex`` macro must show the same figures.

Hand derivation (three labelled meetings of 10 reference words each):
  run "base": errors 1, 2, 0  -> WER 0.1, 0.2, 0.0; pooled 3/30 = 0.1000; mean 0.1
  run "new":  errors 0, 1, 0  -> WER 0.0, 0.1, 0.0; pooled 1/30 = 0.0333
  pooled change (new minus base) = (1/30 - 0.1) * 100 = -6.667 pp, printed "−6.7 pp"
  median RTFx 20 -> 40 is "2.0× faster"
"""

from __future__ import annotations

import html.parser
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import run_report
import score_asr_parity
from paper_bench import collect
from paper_bench import numbers
from paper_bench.systems import ACCURACY_LEGS

pytestmark = pytest.mark.unit

_WORDS = [
    "alpha",
    "bravo",
    "charlie",
    "delta",
    "echo",
    "foxtrot",
    "golf",
    "hotel",
    "india",
    "juliet",
]
_MINUS = "\u2212"


def _words(wrong: int, speakers: bool) -> list[dict[str, Any]]:
    out = []
    for i, w in enumerate(_WORDS):
        text = "zulu" if i < wrong else w
        spk = ("A" if i < 5 else "B") if speakers else None
        out.append({"w": text, "start": i * 0.5, "end": (i + 1) * 0.5, "speaker": spk, "p": None})
    return out


def _hyp(rid: str, wrong: int, *, speakers: bool) -> dict[str, Any]:
    turns = [
        {"start": 0.0, "end": 2.5, "speaker": "s0"},
        {"start": 2.5, "end": 5.0, "speaker": "s1"},
    ]
    return {
        "schema": "ot-parity-hyp/v1",
        "recording_id": rid,
        "system": "ot-app",
        "system_meta": {"asr_model": "large-v3"},
        "audio_sha256": None,
        "duration_s": 20.0,
        "words": _words(wrong, speakers),
        "turns": turns if speakers else [],
    }


def _write_refs(root: Path, ids: list[str], corpus: str = "ami") -> Path:
    ref_dir = root / "refs"
    ref_dir.mkdir()
    for rid in ids:
        doc = {
            "schema": "ot-parity-ref/v1",
            "recording_id": rid,
            "corpus": corpus,
            "words": [
                {"w": w, "start": i * 0.5, "end": (i + 1) * 0.5, "speaker": "A" if i < 5 else "B"}
                for i, w in enumerate(_WORDS)
            ],
            "turns_rttm": f"{rid}.rttm",
            "scored_region": [0.0, 20.0],
        }
        (ref_dir / f"{rid}.json").write_text(json.dumps(doc))
        (ref_dir / f"{rid}.rttm").write_text(
            f"SPEAKER {rid} 1 0.000 2.500 <NA> <NA> A <NA> <NA>\n"
            f"SPEAKER {rid} 1 2.500 2.500 <NA> <NA> B <NA> <NA>\n"
        )
    return ref_dir


def _write_run(
    root: Path,
    name: str,
    wrongs: dict[str, int],
    rtfx: dict[str, float],
    *,
    speakers: bool,
    vram: bool,
) -> Path:
    run = root / name
    (run / "hyp").mkdir(parents=True)
    jobs: dict[str, Any] = {}
    for rid, wrong in wrongs.items():
        (run / "hyp" / f"{rid}.json").write_text(json.dumps(_hyp(rid, wrong, speakers=speakers)))
    for rid in [*wrongs, "R5"]:
        ok = rid != "R5"
        jobs[rid] = {
            "status": "completed" if ok else "error",
            "duration": "20",
            "rtfx": rtfx.get(rid),
            "asr_rtfx": 100.0 if ok else None,
            "upload_to_done_s": 20.0 / rtfx[rid] if ok else None,
            "queue_wait_s": 0.5 if ok else None,
            "stages_ms": {"asr": 1000, "diarize": 500} if ok else {},
        }
    (run / "run.json").write_text(json.dumps({"label": name, "model": "-", "jobs": jobs}))
    if vram:
        (run / "vram.tsv").write_text("1.0\t1000\n1.5\t2500\n2.0\t2000\n")
    return run


@pytest.fixture
def whisper_normaliser() -> None:
    """Skip where transformers is absent: every scored report normalises with its Whisper
    ``EnglishTextNormalizer`` (``score_asr_parity``), the normaliser the published WERs use. The
    gate image deliberately lacks transformers, so those tests are also ``host_venv_only``."""
    pytest.importorskip(
        "transformers.models.whisper.english_normalizer",
        reason="the Whisper normaliser needs transformers (host venv only)",
    )


@pytest.fixture
def world(tmp_path: Path, whisper_normaliser: None) -> dict[str, Path]:
    refs = _write_refs(tmp_path, ["R1", "R2", "R3"])
    base = _write_run(
        tmp_path,
        "base",
        {"R1": 1, "R2": 2, "R3": 0, "R4": 0},
        {"R1": 10, "R2": 20, "R3": 30, "R4": 20},
        speakers=False,
        vram=True,
    )
    new = _write_run(
        tmp_path,
        "new",
        {"R1": 0, "R2": 1, "R3": 0, "R4": 0},
        {"R1": 20, "R2": 40, "R3": 60, "R4": 40},
        speakers=True,
        vram=False,
    )
    return {"root": tmp_path, "refs": refs, "base": base, "new": new}


def _report(world: dict[str, Path], *runs: str, extra: list[str] | None = None) -> dict[str, Any]:
    out = world["root"] / "out"
    argv = ["--out", str(out), "--ref", str(world["refs"]), *(extra or [])]
    for name in runs:
        argv += ["--run", f"{name}={world[name]}"]
    assert run_report.main(argv) == 0
    report: dict[str, Any] = json.loads((out / "report.json").read_text())
    return report


def _md(world: dict[str, Path]) -> str:
    return (world["root"] / "out" / "report.md").read_text()


@pytest.mark.host_venv_only
def test_report_numbers_equal_the_scorer_cli(world: dict[str, Path]) -> None:
    report = _report(world, "new")
    cli = world["root"] / "cli.json"
    assert (
        score_asr_parity.main(
            [
                "--hyp",
                str(world["new"] / "hyp"),
                "--ref",
                str(world["refs"]),
                "--out",
                str(cli),
                "--recordings",
                "R1,R2,R3",
            ]
        )
        == 0
    )
    expected = json.loads(cli.read_text())
    summary = report["runs"][0]["summary"]
    assert summary["wer_pooled"] == pytest.approx(expected["aggregate"]["wer"]["value"], abs=1e-6)
    assert summary["wer_pooled"] == pytest.approx(1 / 30, abs=1e-6)
    assert summary["wer_mean"] == pytest.approx(0.1 / 3, abs=1e-6)
    by_id = {r["id"]: r["scores"]["wer"] for r in report["runs"][0]["recordings"]}
    assert by_id["R2"] == pytest.approx(0.1) and by_id["R1"] == 0.0
    assert summary["cpwer_pooled"] == pytest.approx(
        expected["aggregate"]["cpwer"]["value"], abs=1e-6
    )
    assert summary["der_025"] == pytest.approx(0.0, abs=1e-9)


@pytest.mark.host_venv_only
def test_comparison_deltas_have_the_right_sign_and_size(world: dict[str, Path]) -> None:
    report = _report(world, "base", "new")
    rows = {(c["metric"], c["other"]): c["delta"] for c in report["comparison"]}
    assert rows[("wer_pooled", "new")]["points"] == pytest.approx(-20 / 3, abs=1e-4)
    assert rows[("rtfx_median", "new")]["speed_ratio"] == pytest.approx(2.0)
    assert rows[("upload_to_done_median_s", "new")]["speed_ratio"] == pytest.approx(2.0)
    md = _md(world)
    assert f"{_MINUS}6.7 pp" in md and "2.0\u00d7 faster" in md
    assert "+6.7 pp" not in md


@pytest.mark.host_venv_only
def test_unlabelled_recording_gets_speed_only(world: dict[str, Path]) -> None:
    report = _report(world, "new")
    rec = {r["id"]: r for r in report["runs"][0]["recordings"]}["R4"]
    assert rec["labelled"] is False and rec["rtfx"] == 40.0
    assert all(v is None for v in rec["scores"].values())
    assert "no reference" in rec["reasons"]["wer"]
    md = _md(world)
    assert "Accuracy not measured for 1 recordings with no reference (R4)" in md
    row = next(line for line in md.splitlines() if line.startswith("| R4 |"))
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert cells[4:8] == ["n/m"] * 4, "WER, cpWER, DER and JER of an unlabelled recording"
    assert "40.0\u00d7" in cells and "0.00 %" not in row
    assert report["runs"][0]["summary"]["scored"] == 3


@pytest.mark.host_venv_only
def test_missing_vram_is_not_measured_and_present_vram_is_read(world: dict[str, Path]) -> None:
    report = _report(world, "base", "new")
    base, new = report["runs"]
    assert base["vram"]["peak_mib"] == 2500 and new["vram"] is None
    assert new["summary"]["peak_vram_mib"] is None
    md = _md(world)
    assert "new: peak VRAM not measured" in md
    assert "base: card memory peaked at 2,500 MiB" in md


@pytest.mark.host_venv_only
def test_missing_inputs_print_not_measured_never_zero(world: dict[str, Path]) -> None:
    report = _report(world, "base")
    base = report["runs"][0]
    # the base hypotheses carry no speaker labels or turns: cpWER and DER must not appear as numbers
    assert base["summary"]["cpwer_pooled"] is None and base["summary"]["der_025"] is None
    assert "no speaker labels" in base["recordings"][0]["reasons"]["cpwer"]
    md = _md(world)
    cp_row = next(line for line in md.splitlines() if line.startswith("| cpWER, pooled"))
    assert cp_row.split("|")[2].strip() == "n/m"
    for rid in ("R1", "R2", "R3", "R4", "R5"):
        assert f"| {rid} |" in md, "every recording of the run has a row"
    assert {f["id"] for f in base["summary"]["failures"]} == {"R5"}


def _cells_md(text: str) -> list[str]:
    cells: list[str] = []
    for line in text.splitlines():
        if line.startswith("| ") and not line.startswith("|---"):
            cells += [
                c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line.strip())[1:-1]
            ]
    return cells


class _Cells(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.cells: list[str] = []
        self._in = False

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        self._in = tag in ("td", "th")
        if self._in:
            self.cells.append("")

    def handle_endtag(self, tag: str) -> None:
        self._in = False

    def handle_data(self, data: str) -> None:
        if self._in:
            self.cells[-1] += data


@pytest.mark.host_venv_only
def test_html_and_markdown_carry_the_same_numbers(world: dict[str, Path]) -> None:
    _report(world, "base", "new")
    out = world["root"] / "out"
    parser = _Cells()
    parser.feed((out / "report.html").read_text())
    assert parser.cells == _cells_md((out / "report.md").read_text())
    assert "<script" not in (out / "report.html").read_text()
    assert "prefers-color-scheme: dark" in (out / "report.html").read_text()


@pytest.mark.host_venv_only
def test_paper_macro_and_report_show_the_same_wer(world: dict[str, Path], tmp_path: Path) -> None:
    report = _report(world, "new")
    # the paper's pipeline reads the same score file the report read
    docs_root = tmp_path / "paper-results"
    leg = docs_root / next(iter(ACCURACY_LEGS))
    leg.mkdir(parents=True)
    scores = world["root"] / "out" / "scores" / "scores_new_run_ami_asr.json"
    (leg / "scores_C_run_ami_asr.json").write_text(scores.read_text())
    rows = collect.accuracy_rows(collect.load_scores(docs_root), n_resamples=200, seed=1)
    tex = numbers.tex_numbers({"accuracy": rows})
    macro = numbers.macro_name("acc", "asr", "ami", "wer", "C")
    shown = re.search(rf"\\newcommand\{{\\{macro}\}}\{{([^}}]*)\}}", tex)
    assert shown is not None
    wer = report["runs"][0]["summary"]["wer_pooled"]
    assert shown.group(1) == f"{wer:.4f}" == "0.0333"
    assert f"{wer * 100:.2f} %" in _md(world)


@pytest.mark.host_venv_only
def test_non_ami_icsi_runs_are_labelled_local_only(
    tmp_path: Path, whisper_normaliser: None
) -> None:
    refs = _write_refs(tmp_path, ["R1"], corpus="devclip")
    run = _write_run(tmp_path, "dev", {"R1": 0}, {"R1": 20.0}, speakers=True, vram=False)
    out = tmp_path / "out"
    argv = ["--run", f"dev={run}", "--ref", str(refs), "--out", str(out)]
    assert run_report.main(argv) == 0
    md = (out / "report.md").read_text()
    assert "local only \u2014 not paper-eligible" in md
    assert "paper-eligible (AMI/ICSI only)" not in md


@pytest.mark.host_venv_only
def test_ami_runs_are_paper_eligible_and_carry_the_licence(world: dict[str, Path]) -> None:
    report = _report(world, "new")
    assert report["runs"][0]["eligibility"] == "paper-eligible (AMI/ICSI only)"
    assert "CC BY 4.0" in _md(world)


def test_bad_input_exits_two(tmp_path: Path) -> None:
    assert run_report.main(["--run", str(tmp_path / "nope"), "--out", str(tmp_path / "o")]) == 2
