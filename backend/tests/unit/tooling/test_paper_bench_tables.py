"""LaTeX result tables: numbers equal numbers.tex, missing legs are marked, non-AMI/ICSI is refused."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from paper_bench import numbers
from paper_bench import tables

pytestmark = pytest.mark.unit


def _acc(value: float, lo: float, hi: float, n: int = 12) -> dict:
    return {"value": value, "n_recordings": n, "ci95": {"low": lo, "high": hi}}


def _doc() -> dict:
    """A, B and C on AMI and the pooled meetings; no ICSI, no B-fp16."""
    asr = {}
    for pool in ("ami", "meetings"):
        asr[pool] = {
            "wer": {
                "A": _acc(0.123456, 0.1, 0.15),
                "B": _acc(0.124449, 0.11, 0.14),
                "C": _acc(0.1250051, 0.12, 0.13),
            },
            "cpwer": {"C": _acc(0.2, 0.19, 0.21)},
        }
    diar = {"meetings": {"der_collar_0.25": {"C": _acc(0.05, 0.04, 0.06)}}}
    cmp_row = {
        "estimate": 0.00056,
        "ci95": {"low": -0.001, "high": 0.002},
        "margin": 0.003,
        "verdict": "equivalent",
    }
    return {
        "accuracy": {"asr": asr, "diar_words": diar},
        "comparisons": {"asr": {"meetings": {"wer": {"C-B": cmp_row}}}},
        "speed": {
            "pairs": {
                "B/C": {
                    "with_flagged": {
                        "ratio": 3.14159,
                        "ci95_two_sided": {"low": 2.5, "high": 3.9},
                        "lower_bound_one_sided_95": 2.61,
                    }
                }
            },
            "per_system": {"C": {"rtf_pooled": 0.01234567}, "B": {"rtf_pooled": 0.0765}},
        },
        "identity": {"C": {"identity_rate": 1.0}},
        "memory": {"peak_vram_process_mib": {"C": {"r1": 3000, "r2": 4100}}},
    }


def _macros(doc: dict) -> dict[str, str]:
    return dict(re.findall(r"\\newcommand\{\\(\w+)\}\{(.*)\}", numbers.tex_numbers(doc)))


def test_accuracy_cells_equal_the_numbers_tex_macros():
    doc = _doc()
    macros = _macros(doc)
    text = tables.accuracy_asr(doc)
    for pool in ("ami", "meetings"):
        for system in ("A", "B", "C"):
            value = macros[numbers.macro_name("acc", "asr", pool, "wer", system)]
            ci = macros[numbers.macro_name("acc", "asr", pool, "wer", system, "ci")]
            assert f"{value} {ci}" in text
    assert "0.1235 [0.1000, 0.1500]" in text  # 4 decimals, as numbers.tex rounds


def test_h1_h2_and_f3_cells_equal_the_numbers_tex_macros():
    doc = _doc()
    macros = _macros(doc)
    h1 = tables.h1(doc)
    for suffix in ("ratio", "ci", "lower"):
        assert macros[numbers.macro_name("speed", "B/C", "with_flagged", suffix)] in h1
    h2 = tables.h2(doc)
    for suffix in ("diff", "ci", "verdict"):
        key = numbers.macro_name("cmp", "asr", "meetings", "wer", "C-B", suffix)
        assert macros[key] in h2
    assert macros[numbers.macro_name("rtf", "C")] in tables.f3(doc)
    assert macros[numbers.macro_name("identity", "C")] in tables.h3_h5(doc)
    assert "4100" in tables.h3_h5(doc)


def test_missing_legs_are_marked_not_run_and_never_zero():
    doc = _doc()
    text = tables.accuracy_asr(doc)
    assert r"\todo{not run: asr ami system B-fp16}" in text
    assert r"\todo{not run: asr icsi system A}" in text  # whole pool missing
    assert r"\todo{not run: asr ami cpwer A}" in text  # system present, metric missing
    assert "0.0000" not in text and "n/a" not in text
    assert r"\todo{not run: C-B asr cpwer meetings}" in tables.h2(doc)
    assert r"\todo{not run: speed A/C all passes}" in tables.h1(doc)
    assert r"\todo{F3-1 B-fp16}" in tables.f3(doc).replace("not run: ", "")


def test_an_empty_stats_document_is_all_markers_with_booktabs_rules():
    assert len(tables.TABLES) == 6
    for name, render in tables.TABLES.items():
        text = render({})
        assert r"\todo{" in text, name
        assert r"\toprule" in text and r"\bottomrule" in text, name


def test_a_stats_pool_outside_ami_icsi_is_refused(tmp_path: Path):
    doc = _doc()
    doc["accuracy"]["asr"]["localclip"] = doc["accuracy"]["asr"]["ami"]
    with pytest.raises(tables.TablesError, match="not AMI/ICSI"):
        tables.write_tables(doc, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_a_non_ami_icsi_score_file_is_refused_and_ami_icsi_pass(tmp_path: Path):
    leg = tmp_path / "A-C"
    leg.mkdir()
    (leg / "scores_C_test_ami_asr.json").write_text("{}")
    (leg / "scores_C_test_icsi_diar_words.json").write_text("{}")
    written = tables.write_tables(_doc(), tmp_path / "out", tmp_path)
    assert {p.name for p in written} == set(tables.TABLES)
    (leg / "scores_C_full_localclip_asr.json").write_text("{}")
    with pytest.raises(tables.TablesError, match="localclip"):
        tables.write_tables(_doc(), tmp_path / "out2", tmp_path)


def test_underscore_in_a_label_is_escaped():
    assert tables._esc("a_b%c&d#e") == r"a\_b\%c\&d\#e"


_PDFLATEX = Path(shutil.which("pdflatex") or "/usr/local/texlive/2026/bin/x86_64-linux/pdflatex")


def test_every_table_is_one_balanced_tabular(tmp_path: Path):
    """Structural check, independent of a TeX install."""
    paths = tables.write_tables(_doc(), tmp_path)
    assert len(paths) == 6
    for p in paths:
        t = p.read_text()
        assert t.count(r"\begin{tabular}") == t.count(r"\end{tabular}") == 1, p.name


@pytest.mark.skipif(not _PDFLATEX.exists(), reason="pdflatex not installed on this host")
def test_every_table_compiles_with_pdflatex(tmp_path: Path):
    paths = tables.write_tables(_doc(), tmp_path)
    body = "\n".join(rf"\input{{{p.name}}}\par" for p in paths)
    wrapper = (
        "\\documentclass{article}\n\\usepackage{booktabs}\n\\usepackage[margin=0.5in]{geometry}\n"
        "\\newcommand{\\todo}[1]{\\textbf{[TODO: #1]}}\n"
        f"\\begin{{document}}\n{body}\n\\end{{document}}\n"
    )
    (tmp_path / "wrap.tex").write_text(wrapper)
    result = subprocess.run(
        [str(_PDFLATEX), "-halt-on-error", "-interaction=nonstopmode", "wrap.tex"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-1500:]
