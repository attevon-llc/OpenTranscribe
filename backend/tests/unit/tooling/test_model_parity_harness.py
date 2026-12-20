"""The model parity harness (RF-A): sets manifest, inputs builder, fixtures and the compare kinds.

Stdlib-only scripts under ``scripts/bench/model_parity`` are imported by path, like the WN oracle tests.
Tests that need the NAS or the built inputs skip when they are absent (CI); the rest are pure.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_DIR = _REPO / "scripts" / "bench" / "model_parity"
if str(_DIR) not in sys.path:
    sys.path.insert(0, str(_DIR))

import build_sets
import compare
import compare_targets
import convert_for_mirror
import e21
import fetch_models
import oracle_common
import oracle_pii_units
import parity_manifest as manifest_rules
from parity_common import SEED
from parity_common import seeded_sample

_MANIFEST = _REPO / "docs" / "results" / "benchmark-corpus" / "model_parity_sets.json"
_FIXTURES = _REPO / "backend" / "tests" / "fixtures" / "model_parity"


def _doc() -> dict:
    doc: dict = json.loads(_MANIFEST.read_text(encoding="utf-8"))
    return doc


# --- the sets manifest -------------------------------------------------------------------------


def test_committed_manifest_is_sound() -> None:
    assert manifest_rules.validate(_doc()) == []


def test_every_plan_set_is_listed() -> None:
    ids = {s["id"] for s in _doc()["sets"]}
    assert ids >= {"B3", "E21", "E21-5", "TOX-1k", "TOX-ML", "PII-300", "NEMO-500", "RQ-50"}
    assert ids >= {"EQ-100", "CLU", "TOK-ADV"}


def test_a_malformed_sha256_is_reported() -> None:
    doc = copy.deepcopy(_doc())
    doc["sets"][0]["sources"][0]["sha256"] = "not-a-hash"
    assert any("no sha256" in p for p in manifest_rules.validate(doc))


def test_a_set_without_a_tier_is_reported() -> None:
    doc = copy.deepcopy(_doc())
    del doc["sets"][0]["tier"]
    assert any("tier" in p for p in manifest_rules.validate(doc))


def test_a_tier_b_path_under_docs_is_reported() -> None:
    doc = copy.deepcopy(_doc())
    tox_ml = next(s for s in doc["sets"] if s["id"] == "TOX-ML")
    assert tox_ml["tier"] == "B"
    tox_ml["sources"].append({"path": "docs/results/benchmarks/tox_ml.json", "sha256": "0" * 64})
    assert any("tier B path under docs/" in p for p in manifest_rules.validate(doc))


def test_the_shipped_tier_b_set_has_no_docs_path() -> None:
    """The positive twin of the test above: the real TOX-ML entry is clean."""
    tox_ml = next(s for s in _doc()["sets"] if s["id"] == "TOX-ML")
    assert not [p for p in manifest_rules._check_set(tox_ml) if "docs/" in p]


def test_a_verdict_and_hosting_that_disagree_are_reported() -> None:
    doc = copy.deepcopy(_doc())
    model = next(m for m in doc["models"] if m["redistribution"] == "not-clearly-permitted")
    model["hosting"] = "hf-mirror"
    assert any("contradicts the verdict" in p for p in manifest_rules.validate(doc))


def test_every_model_verdict_cites_its_licence_source() -> None:
    models = _doc()["models"]
    uncited = [
        m["id"]
        for m in models
        if not m["licence_source"].startswith(("https://", "en_core_web_sm"))
    ]
    assert len(models) == 16
    assert uncited == []


def test_a_model_with_no_declared_licence_is_installed_not_mirrored() -> None:
    by_id = {m["id"]: m for m in _doc()["models"]}
    assert by_id["embed-multiqa-minilm"]["hosting"] == "install-time-conversion"
    assert by_id["toxicity-en"]["hosting"] == "hf-mirror"


# --- seeded selection and the E21 rule ---------------------------------------------------------


def test_seeded_sample_is_deterministic_ordered_and_salted() -> None:
    items = list(range(100))
    first = seeded_sample(items, 10, "a")
    assert first == seeded_sample(items, 10, "a")
    assert first == sorted(first)
    assert first != seeded_sample(items, 10, "b")
    assert _doc()["build"]["seed"] == SEED


def test_seeded_sample_refuses_a_short_pool() -> None:
    with pytest.raises(ValueError, match="asked for 5 of 3"):
        seeded_sample([1, 2, 3], 5, "short")


def test_e21_5_takes_the_quantiles_of_word_count() -> None:
    counts = {f"f{i:02d}": (i * 7) % 41 + i for i in range(44)}
    chosen = build_sets.select_e21_5(counts)
    ordered = sorted(counts, key=lambda k: (counts[k], k))
    assert chosen == [ordered[round(q * 43)] for q in (0.1, 0.3, 0.5, 0.7, 0.9)]
    assert len(set(chosen)) == 5


@pytest.mark.skipif(not Path(build_sets.NAS_E21).is_dir(), reason="/mnt/nas not mounted (CI)")
def test_the_committed_e21_5_list_follows_the_rule() -> None:
    counts = {}
    for file_id in build_sets.e21_ids():
        turns = e21.load_turns(
            Path(build_sets.NAS_E21, "transcripts", "nlp_references", f"{file_id}.nlp"),
            Path(build_sets.NAS_E21, "transcripts", "wer_tags", f"{file_id}.wer_tag.json"),
        )
        counts[file_id] = sum(len(t["text"].split()) for t in turns)
    assert len(counts) == 44
    derived = {s["id"]: s for s in _doc()["sets"]}["E21-5"]["ids"]
    assert derived == build_sets.select_e21_5(counts)


# --- the Earnings-21 projection ----------------------------------------------------------------


def _nlp(tmp_path: Path, rows: list[str], tags: dict[str, str]) -> tuple[Path, Path]:
    nlp = tmp_path / "x.nlp"
    nlp.write_text(
        "token|speaker|ts|endTs|punctuation|case|tags|wer_tags\n" + "\n".join(rows) + "\n"
    )
    sidecar = tmp_path / "x.wer_tag.json"
    sidecar.write_text(json.dumps({k: {"entity_type": v} for k, v in tags.items()}))
    return nlp, sidecar


def test_e21_projection_round_trips_a_known_span_in_code_points(tmp_path: Path) -> None:
    rows = [
        "Hello|0|||,|UC|[]|[]",
        "Zoë|0||||UC|['3:PERSON']|['3']",
        "Núñez|0|||.|UC|['3:PERSON']|['3']",
        "Thanks|1||||UC|[]|[]",
    ]
    nlp, sidecar = _nlp(tmp_path, rows, {"3": "PERSON"})
    turns = e21.load_turns(nlp, sidecar)
    assert [t["speaker"] for t in turns] == ["0", "1"]
    assert turns[0]["text"] == "Hello, Zoë Núñez."
    (span,) = turns[0]["entities"]
    # Code points, not bytes: 'ë', 'ú' and 'ñ' are two bytes each in UTF-8.
    assert (span["start"], span["end"]) == (7, 16)
    assert turns[0]["text"][span["start"] : span["end"]] == "Zoë Núñez"
    assert span["text"] == "Zoë Núñez"
    assert len(turns[0]["text"].encode()) > len(turns[0]["text"])


def test_e21_entity_split_across_a_gap_is_two_spans(tmp_path: Path) -> None:
    rows = ["a|0||||LC|[]|['1']", "b|0||||LC|[]|[]", "c|0||||LC|[]|['1']"]
    nlp, sidecar = _nlp(tmp_path, rows, {"1": "ORG"})
    spans = e21.load_turns(nlp, sidecar)[0]["entities"]
    assert [(s["start"], s["end"]) for s in spans] == [(0, 1), (4, 5)]


def test_e21_rejects_a_row_with_the_wrong_column_count(tmp_path: Path) -> None:
    nlp, sidecar = _nlp(tmp_path, ["only|three|columns"], {})
    with pytest.raises(ValueError, match="3 columns"):
        e21.load_turns(nlp, sidecar)


@pytest.mark.skipif(not Path(build_sets.NAS_E21).is_dir(), reason="/mnt/nas not mounted (CI)")
def test_every_real_e21_entity_span_reads_back_its_own_text() -> None:
    nlp = Path(build_sets.NAS_E21, "transcripts", "nlp_references", "4320211.nlp")
    sidecar = Path(build_sets.NAS_E21, "transcripts", "wer_tags", "4320211.wer_tag.json")
    turns = e21.load_turns(nlp, sidecar)
    spans = [(t["text"], s) for t in turns for s in t["entities"]]
    assert len(spans) > 300
    assert all(text[s["start"] : s["end"]] == s["text"] and s["text"] for text, s in spans)


# --- chunking ----------------------------------------------------------------------------------


def test_chunks_are_100_to_199_words_even_for_one_long_turn() -> None:
    turns = [{"text": " ".join(f"w{i}" for i in range(450))}, {"text": "short turn here"}]
    chunks = build_sets.chunk_turns("d", turns)
    sizes = [len(c["text"].split()) for c in chunks]
    assert sum(sizes) == 453
    assert all(100 <= n <= 199 for n in sizes[:-1])
    assert [c["id"] for c in chunks] == [f"d#{i}" for i in range(len(chunks))]


# --- the in-house PII fixture ------------------------------------------------------------------


def _pii() -> list[dict]:
    sentences: list[dict] = json.loads(
        (_FIXTURES / "pii_synthetic.json").read_text(encoding="utf-8")
    )["sentences"]
    return sentences


def test_pii_set_has_the_planned_shape() -> None:
    sentences = _pii()
    assert len(sentences) == 300
    kinds = [e["type"] for s in sentences for e in s["entities"]]
    assert {k: kinds.count(k) for k in set(kinds)} == dict.fromkeys(
        [
            "EMAIL_ADDRESS",
            "PHONE_NUMBER",
            "US_SSN",
            "CREDIT_CARD",
            "IBAN_CODE",
            "IP_ADDRESS",
            "US_BANK_NUMBER",
        ],
        40,
    )
    assert sum(1 for s in sentences if not s["entities"]) == 20


def _entities() -> list[tuple[dict, dict]]:
    return [(s, e) for s in _pii() for e in s["entities"]]


def test_every_planted_entity_is_in_its_sentence_at_both_offsets() -> None:
    planted = _entities()
    assert len(planted) == 280
    wrong_cp = [s["id"] for s, e in planted if s["text"][e["start"] : e["end"]] != e["value"]]
    wrong_bytes = [
        s["id"]
        for s, e in planted
        if s["text"].encode()[e["byte_start"] : e["byte_end"]].decode() != e["value"]
    ]
    assert wrong_cp == [] and wrong_bytes == []


def test_every_entity_has_non_ascii_text_on_both_sides() -> None:
    planted = _entities()
    ascii_before = [s["id"] for s, e in planted if s["text"][: e["start"]].isascii()]
    ascii_after = [s["id"] for s, e in planted if s["text"][e["end"] :].isascii()]
    assert len(planted) == 280
    assert ascii_before == [] and ascii_after == []


def _luhn_ok(value: str) -> bool:
    digits = [int(c) for c in value if c.isdigit()]
    doubled = [d * 2 - 9 if d * 2 > 9 else d * 2 for d in digits[-2::-2]]
    return (sum(digits[::-1][::2]) + sum(doubled)) % 10 == 0


def _iban_ok(value: str) -> bool:
    compact = value.replace(" ", "")
    moved = compact[4:] + compact[:4]
    return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1


def test_planted_cards_are_luhn_valid_and_ibans_pass_mod_97() -> None:
    cards = [e["value"] for _, e in _entities() if e["type"] == "CREDIT_CARD"]
    ibans = [e["value"] for _, e in _entities() if e["type"] == "IBAN_CODE"]
    assert len(cards) == 40 and len(ibans) == 40
    assert [c for c in cards if not _luhn_ok(c)] == []
    assert [i for i in ibans if not _iban_ok(i)] == []


def test_the_validators_used_above_can_fail() -> None:
    assert not _luhn_ok("4111 1111 1111 1112")
    assert _luhn_ok("4111 1111 1111 1111")
    assert not _iban_ok("DE00 0000 0000 0000 0000 00")


def test_the_committed_pii_set_is_what_the_generator_writes() -> None:
    result = subprocess.run(
        [sys.executable, str(_DIR / "make_fixtures.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout


def test_query_fixtures_have_the_planned_sizes() -> None:
    assert len(json.loads((_FIXTURES / "rerank_queries.json").read_text())["queries"]) == 50
    assert len(json.loads((_FIXTURES / "embed_queries.json").read_text())["queries"]) == 100
    pt_tr = json.loads((_FIXTURES / "toxicity_pt_tr.json").read_text())
    assert {lang: {x["label"] for x in pt_tr[lang]} for lang in ("pt", "tr")} == {
        "pt": {0, 1},
        "tr": {0, 1},
    }


# --- the dataset fetcher group -----------------------------------------------------------------

_FETCH = _REPO / "scripts" / "bench" / "fetch-rag-eval-data.sh"
_MP_KEYS = ("civil-comments", "nemotron-pii", "textdetox")


def _licences(only: str | None = None) -> str:
    argv = ["bash", str(_FETCH), "--licenses"] + (["--only", only] if only else [])
    result = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=60)
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_licences_lists_the_model_parity_group_with_its_tiers() -> None:
    # The fetcher prints the tier on its own line; the notes also say "Tier B", so match the line.
    assert "Tier A — publishable" in _licences("civil-comments")
    assert "CC0" in _licences("civil-comments")
    assert "CC BY 4.0" in _licences("nemotron-pii")
    assert "Tier B — LOCAL USE ONLY, never publish" in _licences("textdetox")


def test_the_beir_arms_still_resolve_after_their_metadata_moved() -> None:
    assert "beir-scifact" in _licences("beir-scifact")


def test_pinned_manifests_exist_for_every_model_parity_arm() -> None:
    for key in _MP_KEYS:
        rows = (
            (_REPO / "scripts" / "bench" / "rag-eval-manifests" / f"{key}.tsv")
            .read_text()
            .splitlines()
        )
        assert rows, key
        for row in rows:
            digest, rel, url = row.split("\t")
            assert len(digest) == 64 and rel.startswith("data/") and "/resolve/" in url, key


def test_the_fetcher_refuses_an_unknown_key_and_names_the_new_group() -> None:
    result = subprocess.run(
        ["bash", str(_FETCH), "--licenses", "--only", "nope"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 2 and "textdetox" in result.stdout


# --- the oracles' shared plumbing --------------------------------------------------------------

_HELPERS = {"oracle_common.py", "oracle_pii_units.py"}
_ORACLES = sorted(p.name for p in _DIR.glob("oracle_*.py") if p.name not in _HELPERS)


# Writes goldens from a corpus held in the file, so there is nothing to limit.
_FIXED_CORPUS_ORACLES = {"oracle_tokenizer.py"}
_EXPECTED_ORACLES = [
    "oracle_embed.py",
    "oracle_gender.py",
    "oracle_gliner.py",
    "oracle_presidio.py",
    "oracle_rerank.py",
    "oracle_tokenizer.py",
    "oracle_toxicity.py",
    "oracle_vad.py",
]


def test_every_oracle_prints_help_in_isolated_mode_without_loading_a_model() -> None:
    assert _ORACLES == _EXPECTED_ORACLES
    for name in _ORACLES:
        result = subprocess.run(
            [sys.executable, "-I", str(_DIR / name), "--help"],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert result.returncode == 0, (name, result.stderr[-300:])
        if name not in _FIXED_CORPUS_ORACLES:
            assert "--limit" in result.stdout, name


# What the gate's test image does not carry; an oracle's `--help` must not need any of it.
_MODEL_RUNTIME_PACKAGES = (
    "transformers",
    "torch",
    "sentence_transformers",
    "gliner",
    "presidio_analyzer",
    "onnxruntime",
    "pyannote",
)
_HELP_WITHOUT_RUNTIME = (
    "import runpy, sys\n"
    "class _Absent:\n"  # a finder, so `import torch` fails as on an image without it
    "    def find_spec(self, name, path=None, target=None):\n"
    f"        if name.split('.')[0] in {_MODEL_RUNTIME_PACKAGES!r}:\n"
    "            raise ModuleNotFoundError(name, name=name)\n"
    "sys.meta_path.insert(0, _Absent())\n"
    "sys.argv = [sys.argv[1], '--help']\n"
    "runpy.run_path(sys.argv[0], run_name='__main__')\n"
)


@pytest.mark.parametrize("name", _EXPECTED_ORACLES)
def test_an_oracle_prints_help_without_the_model_runtime_installed(name: str) -> None:
    """The gate image has none of these packages, and an oracle's help must still print.

    A module-level ``from transformers import ...`` made ``--help`` crash there while passing on
    a host venv that has the package, so the run depended on where it ran.
    """
    result = subprocess.run(
        [sys.executable, "-I", "-c", _HELP_WITHOUT_RUNTIME, str(_DIR / name)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert result.returncode == 0, (name, result.stderr[-300:])
    assert "usage:" in result.stdout, name


def test_chunking_cuts_every_size_characters_and_skips_blanks() -> None:
    units = [
        {"id": "a", "text": "x" * 4500},
        {"id": "b", "text": "  "},
        {"id": "c", "text": "é" * 5},
    ]
    chunks = oracle_common.chunked(units, 2000)
    assert [(c["id"], c["base"], len(c["text"])) for c in chunks] == [
        ("a@0", 0, 2000),
        ("a@2000", 2000, 2000),
        ("a@4000", 4000, 500),
        ("c@0", 0, 5),
    ]


def test_cache_key_follows_input_content_limit_and_model_revision(tmp_path: Path) -> None:
    data = tmp_path / "in.json"
    data.write_text("[1]")
    script = tmp_path / "oracle.py"
    script.write_text("# v1")
    base = oracle_common.cache_key([data], None, str(script), {"limit": 0})
    assert base == oracle_common.cache_key([data], None, str(script), {"limit": 0})
    assert base != oracle_common.cache_key([data], None, str(script), {"limit": 3})
    data.write_text("[2]")
    assert base != oracle_common.cache_key([data], None, str(script), {"limit": 0})
    with_model = oracle_common.cache_key([data], "gender", str(script), {"limit": 0})
    assert with_model != oracle_common.cache_key([data], None, str(script), {"limit": 0})
    script.write_text("# v2")
    assert with_model != oracle_common.cache_key([data], "gender", str(script), {"limit": 0})


def test_an_unknown_model_id_or_missing_snapshot_exits_with_the_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MODEL_PARITY_WORK", str(tmp_path))
    with pytest.raises(SystemExit, match="unknown model id"):
        oracle_common.model_entry("not-a-model")
    with pytest.raises(SystemExit, match="fetch_models.py"):
        oracle_common.snapshot("gender")


def test_result_rows_carry_the_recognizer_name() -> None:
    class Result:
        entity_type, start, end, score = "EMAIL_ADDRESS", 3, 9, 1
        recognition_metadata = {"recognizer_name": "EmailRecognizer"}

    assert oracle_pii_units.result_row(Result()) == ["EMAIL_ADDRESS", 3, 9, 1.0, "EmailRecognizer"]


def test_pii300_units_are_the_committed_sentences() -> None:
    _, items = oracle_pii_units.set_units("pii300")
    assert len(items) == 300 and items[0]["id"].startswith("pii-")


def test_fetch_plan_reads_pickles_only_where_safetensors_are_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MODEL_PARITY_WORK", str(tmp_path))
    models = {m["id"]: m for m in _doc()["models"]}
    assert "*.bin" in fetch_models.snapshot_plan(models["toxicity-en"])["ignore_patterns"]
    assert "*.bin" not in fetch_models.snapshot_plan(models["gliner-pii"])["ignore_patterns"]
    assert "*.bin" not in fetch_models.snapshot_plan(models["toxicity-multi"])["ignore_patterns"]
    assert fetch_models.snapshot_plan(models["deberta-v3-small"])["allow_patterns"] == [
        "config.json",
        "spm.model",
        "tokenizer_config.json",
    ]
    assert fetch_models.snapshot_plan(models["gender"])["revision"] == models["gender"]["revision"]


# --- the comparison kinds ----------------------------------------------------------------------

_RUN = _DIR / "run-model-parity.sh"


def test_scores_pass_inside_tolerance_and_list_a_tie_at_a_threshold() -> None:
    oracle = {"a": {"toxic": 0.4999}, "b": {"toxic": 0.10}}
    rust = {"a": {"toxic": 0.5009}, "b": {"toxic": 0.1004}}
    result = compare.compare_scores(oracle, rust, abs_tol=2e-3, thresholds=(0.5, 0.7), tie_tol=2e-3)
    assert result["ok"] and result["failure_count"] == 0
    assert result["tie_count"] == 1 and "a/toxic@0.5" in result["ties"][0]
    assert result["metrics"]["max_abs_delta"] == pytest.approx(1e-3)


def test_a_score_beyond_tolerance_or_a_flag_flip_away_from_a_threshold_fails() -> None:
    result = compare.compare_scores(
        {"a": {"toxic": 0.20}},
        {"a": {"toxic": 0.80}},
        abs_tol=2e-3,
        thresholds=(0.5,),
        tie_tol=2e-3,
    )
    assert not result["ok"]
    assert result["metrics"]["flag_disagreements"] == 1


def test_scores_report_a_missing_item_and_a_blank_on_one_side() -> None:
    result = compare.compare_scores(
        {"a": {"toxic": 0.1}, "b": None, "c": {"toxic": 0.1}},
        {"a": {"toxic": 0.1}, "b": {"toxic": 0.1}},
        abs_tol=1e-3,
        thresholds=(0.5,),
        tie_tol=1e-3,
    )
    assert not result["ok"] and result["failure_count"] == 2


def test_an_order_swap_beyond_the_gap_fails_and_one_inside_it_is_listed() -> None:
    oracle = {"q": {"p1": 3.0, "p2": 2.0, "p3": 1.995}}
    swapped_far = {"q": {"p1": 2.0, "p2": 3.0, "p3": 1.995}}
    far = compare.compare_order(oracle, swapped_far, abs_tol=2.0, gap_tol=2e-2)
    assert not far["ok"] and far["metrics"]["order_violations"] >= 1
    swapped_near = {"q": {"p1": 3.0, "p2": 1.994, "p3": 1.995}}
    near = compare.compare_order(oracle, swapped_near, abs_tol=2e-2, gap_tol=2e-2)
    assert near["ok"] and near["tie_count"] == 1


def test_an_order_with_equal_rust_scores_does_not_hide_a_large_oracle_gap() -> None:
    result = compare.compare_order(
        {"q": {"a": 2.0, "b": 0.0}}, {"q": {"a": 1.0, "b": 1.0}}, abs_tol=5.0, gap_tol=0.1
    )
    assert not result["ok"]


def test_cosine_requires_the_minimum_and_identical_neighbours() -> None:
    import numpy as np

    rng = np.random.default_rng(1)
    corpus = rng.standard_normal((30, 16)).astype("float32")
    queries = rng.standard_normal((4, 16)).astype("float32")
    oracle = {"queries": queries, "chunks": corpus}
    same = compare.compare_cosine(
        oracle, dict(oracle), min_cosine=0.9999, neighbours=("queries", "chunks", 5)
    )
    assert same["ok"] and same["metrics"]["min_cosine"] == pytest.approx(1.0)
    noisy = {
        "queries": queries,
        "chunks": corpus + rng.standard_normal(corpus.shape).astype("float32"),
    }
    assert not compare.compare_cosine(
        oracle, noisy, min_cosine=0.9999, neighbours=("queries", "chunks", 5)
    )["ok"]


def test_spans_must_match_as_a_set_and_a_near_threshold_span_is_a_tie() -> None:
    oracle = {"c": [["EMAIL", 0, 5, 0.9, "R"], ["NAME", 6, 9, 0.4004, "G"]]}
    rust = {"c": [["EMAIL", 0, 5, 0.9, "R"]]}
    tie = compare.compare_spans(oracle, rust, threshold=0.4, score_tol=2e-3, tie_tol=2e-3)
    assert tie["ok"] and tie["tie_count"] == 1
    shifted = {"c": [["EMAIL", 0, 6, 0.9, "R"], ["NAME", 6, 9, 0.4004, "G"]]}
    bad = compare.compare_spans(oracle, shifted, threshold=0.4, score_tol=2e-3, tie_tol=2e-3)
    assert not bad["ok"]
    assert bad["metrics"]["missing_spans"] == 1 and bad["metrics"]["extra_spans"] == 1


def test_span_scores_must_agree_within_tolerance() -> None:
    result = compare.compare_spans(
        {"c": [["IP", 0, 4, 0.5, "R"]]},
        {"c": [["IP", 0, 4, 0.51, "R"]]},
        threshold=0.0,
        score_tol=1e-9,
        tie_tol=0.0,
    )
    assert not result["ok"]


def test_a_gender_label_flip_fails_and_probabilities_are_compared_per_clip() -> None:
    oracle = {"s": {"label": "female", "clips": [[0.9, 0.1], [0.8, 0.2]]}}
    same = compare.compare_labels(
        oracle, {"s": {"label": "female", "clips": [[0.9005, 0.0995], [0.8, 0.2]]}}, prob_tol=2e-3
    )
    assert same["ok"]
    flipped = compare.compare_labels(
        oracle, {"s": {"label": "male", "clips": [[0.9, 0.1], [0.8, 0.2]]}}, prob_tol=2e-3
    )
    assert not flipped["ok"] and flipped["metrics"]["label_mismatches"] == 1


def test_exact_names_the_first_difference() -> None:
    a = {"x": [{"label": "PERSON", "start": 1}]}
    b = {"x": [{"label": "ORG", "start": 1}]}
    result = compare.compare_exact(a, b)
    assert not result["ok"] and result["failures"] == ["$.x[0].label: 'PERSON' vs 'ORG'"]
    assert compare.compare_exact(a, a)["ok"]


def test_the_score_file_is_what_parity_gate_reads() -> None:
    result = compare.compare_exact({"a": 1}, {"a": 1})
    scores = compare.score_file("t", [result])
    assert scores["schema"] == "ot-parity-score/v1"
    assert scores["aggregate"]["metrics"]["equal"] == {"value": 1.0}


def test_every_target_names_an_existing_oracle_and_a_known_tier() -> None:
    targets = compare_targets.TARGETS
    assert len(targets) == 17
    assert [t for t, v in targets.items() if not (_DIR / v["oracle"]).exists()] == []
    assert {v["tier"] for v in targets.values()} == {"A", "B"}
    assert {t for t, v in targets.items() if v["tier"] == "B"} == {"toxicity-multi"}


def test_the_runner_prints_help_lists_targets_and_dry_runs() -> None:
    def run(*argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(_RUN), *argv], capture_output=True, text=True, check=False, timeout=60
        )

    assert "--side" in run("--help").stdout
    assert len(run("--list").stdout.splitlines()) == 17
    dry = run("--dry-run", "--all", "--gpu", "1", "--no-lock")
    assert dry.returncode == 0, dry.stderr
    assert dry.stdout.count("== ") == 17 and "oracle_toxicity.py --model toxicity-en" in dry.stdout
    assert "CUDA_VISIBLE_DEVICES= " in dry.stdout and "nice -n 19" in dry.stdout


def test_the_runner_refuses_gpu_zero_and_unknown_targets() -> None:
    def run(*argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(_RUN), *argv], capture_output=True, text=True, check=False, timeout=60
        )

    refused = run("--dry-run", "--all", "--gpu", "0", "--no-lock")
    assert refused.returncode == 2 and "never GPU 0" in refused.stderr
    assert run("--dry-run", "--model", "nope", "--no-lock").returncode == 2
    assert run("--dry-run", "--no-lock").returncode == 2


def test_neighbours_can_differ_while_every_row_still_meets_the_cosine_bar() -> None:
    import numpy as np

    def unit(angle: float) -> list[float]:
        return [float(np.cos(angle)), float(np.sin(angle))]

    queries = np.array([[1.0, 0.0]], dtype="float32")
    oracle = {"queries": queries, "chunks": np.array([unit(0.4500), unit(0.4505)], dtype="float32")}
    # Each row rotated by 0.001 rad (cosine 0.9999995) is enough to swap the two chunks' order.
    rust = {"queries": queries, "chunks": np.array([unit(0.4515), unit(0.4505)], dtype="float32")}
    result = compare.compare_cosine(
        oracle, rust, min_cosine=0.9999, neighbours=("queries", "chunks", 1)
    )
    assert result["metrics"]["rows_below_cosine"] == 0
    assert result["metrics"]["neighbour_mismatches"] == 1 and not result["ok"]


# --- the thresholds and the runner end to end --------------------------------------------------

_THRESHOLDS = _REPO / "docs" / "results" / "benchmark-corpus" / "parity_thresholds.json"
# The compare parameter each gated metric's bound must equal (one number, two files).
_PARAM_OF_METRIC = {
    ("scores", "max_abs_delta"): "abs_tol",
    ("order", "max_abs_delta"): "abs_tol",
    ("cosine", "min_cosine"): "min_cosine",
    ("spans", "max_score_delta"): "score_tol",
    ("labels", "max_prob_delta"): "prob_tol",
}
_INFORMATIONAL = {
    "items",
    "pools",
    "pools_identical_order",
    "chunks",
    "chunks_identical",
    "speakers",
}


def _mp_rules() -> dict[str, dict]:
    rules = json.loads(_THRESHOLDS.read_text(encoding="utf-8"))["metrics"]
    return {k: v for k, v in rules.items() if k.startswith("mp.")}


def _empty_metrics(kind: str, params: dict) -> set[str]:
    empty = {
        "scores": compare.compare_scores,
        "order": compare.compare_order,
        "cosine": compare.compare_cosine,
        "spans": compare.compare_spans,
        "labels": compare.compare_labels,
        "exact": compare.compare_exact,
    }[kind]
    args: tuple = ({}, {}) if kind != "exact" else (None, None)
    kwargs = {**params, "neighbours": None} if "neighbours" in params else params
    metrics: dict = empty(*args, **kwargs)["metrics"]
    return set(metrics)


def test_every_gated_metric_of_every_target_has_a_rule_and_no_rule_is_orphaned() -> None:
    rules = _mp_rules()
    assert len(rules) == 47
    for target, spec in compare_targets.TARGETS.items():
        produced: set[str] = set()
        for kind, _view, params in spec["comparisons"]:
            produced |= _empty_metrics(kind, params)
        named = {r["metric"] for k, r in rules.items() if k.startswith(f"mp.{target}.")}
        assert named == produced - _INFORMATIONAL, target
    assert {r["family"] for r in rules.values()} == {"model"}
    assert all(r["why"] for r in rules.values())


def test_the_rule_bounds_equal_the_tolerances_the_comparisons_use() -> None:
    rules = _mp_rules()
    checked = 0
    for target, spec in compare_targets.TARGETS.items():
        for kind, _view, params in spec["comparisons"]:
            for (k, metric), param in _PARAM_OF_METRIC.items():
                if k == kind:
                    assert rules[f"mp.{target}.{metric}"]["bound"] == params[param], (
                        target,
                        metric,
                    )
                    checked += 1
    assert checked == 3 + 2 + 7 + 1 + 3  # scores, order, embed, gender, the three span targets


def test_the_gate_accepts_the_model_family_and_selects_by_target_prefix(tmp_path: Path) -> None:
    gate = _REPO / "scripts" / "bench" / "parity_gate.py"
    scores = tmp_path / "scores.json"
    metrics = {"max_abs_delta": 0.0, "flag_disagreements": 0.0, "missing_or_extra": 0.0}
    doc = {
        "schema": "ot-parity-score/v1",
        "aggregate": {"metrics": {k: {"value": v} for k, v in metrics.items()}},
    }
    scores.write_text(json.dumps(doc))

    def run(prefix: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(gate),
                "--scores",
                str(scores),
                "--thresholds",
                str(_THRESHOLDS),
                "--family",
                "model",
                "--key-prefix",
                prefix,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    assert run("mp.toxicity-en.").returncode == 0
    metrics["flag_disagreements"] = 1.0
    scores.write_text(
        json.dumps({**doc, "aggregate": {"metrics": {k: {"value": v} for k, v in metrics.items()}}})
    )
    assert run("mp.toxicity-en.").returncode == 1
    assert run("mp.no-such-target.").returncode == 2


_FAKE_ORACLE = {
    "items": [
        {"id": "ru#0", "scores": {"insult": 0.20, "obscene": 0.10}, "toxic": 0.90},
        {"id": "es#0", "scores": {"insult": 0.01, "obscene": 0.01}, "toxic": 0.02},
    ]
}


def _runner_env(tmp_path: Path, rust_shift: float | None) -> dict[str, str]:
    """A throwaway work tree, a stub Python for the oracle step and a stub Rust tool."""
    fixture = tmp_path / "oracle-fixture"
    fixture.mkdir()
    (fixture / "outputs.json").write_text(json.dumps(_FAKE_ORACLE))
    (tmp_path / "work" / "inputs").mkdir(parents=True)
    stub = tmp_path / "stub-python"
    stub.write_text(
        f'#!/bin/bash\nfor a in "$@"; do case "$a" in *oracle_*.py) echo "ORACLE_DIR={fixture}"; exit 0;; esac; done\nexec "{sys.executable}" "$@"\n'
    )
    stub.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k not in ("CARGO_TARGET_DIR", "OT_ENCODER_BENCH")}
    env |= {
        "PARITY_PYTHON": str(stub),
        "MODEL_PARITY_WORK": str(tmp_path / "work"),
        "MODEL_PARITY_REPORTS": str(tmp_path / "reports"),
    }
    if rust_shift is not None:
        tool = tmp_path / "fake-tool"
        shifted = json.loads(json.dumps(_FAKE_ORACLE))
        shifted["items"][0]["toxic"] += rust_shift
        tool.write_text(
            '#!/bin/bash\nwhile [[ $# -gt 0 ]]; do [[ "$1" == --out ]] && out="$2"; shift; done\n'
            f'mkdir -p "$out" && cat > "$out/outputs.json" <<\'J\'\n{json.dumps(shifted)}\nJ\n'
        )
        tool.chmod(0o755)
        env["OT_ENCODER_BENCH"] = str(tool)
    return env


def _run_parity(env: dict[str, str], *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "bash",
            str(_RUN),
            "--model",
            "toxicity-multi",
            "--no-lock",
            "--date",
            "2026-12-05",
            *argv,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def test_runner_end_to_end_passes_identical_output_and_keeps_tier_b_out_of_docs(
    tmp_path: Path,
) -> None:
    result = _run_parity(_runner_env(tmp_path, 0.0))
    assert result.returncode == 0, result.stdout + result.stderr
    local = tmp_path / "work" / "reports-local" / "toxicity-multi"
    assert (local / "2026-12-05.json").exists() and (local / "2026-12-05.md").exists()
    assert not (tmp_path / "reports").exists()  # tier B never reaches the docs report root
    assert "pass" in (local / "2026-12-05.gate.md").read_text()


def test_runner_end_to_end_fails_a_shifted_score_and_says_where(tmp_path: Path) -> None:
    result = _run_parity(_runner_env(tmp_path, 0.05))
    assert result.returncode == 1, result.stdout
    report = (tmp_path / "work" / "reports-local" / "toxicity-multi" / "2026-12-05.md").read_text()
    assert "ru#0/toxic" in report and "FAIL" in report
    assert (
        "FAIL"
        in (
            tmp_path / "work" / "reports-local" / "toxicity-multi" / "2026-12-05.gate.md"
        ).read_text()
    )


def test_runner_exits_three_when_the_rust_tool_is_not_built(tmp_path: Path) -> None:
    result = _run_parity(_runner_env(tmp_path, None))
    assert result.returncode == 3 and "not built yet" in result.stdout


def test_runner_oracle_only_side_needs_no_rust_tool(tmp_path: Path) -> None:
    result = _run_parity(_runner_env(tmp_path, None), "--side", "oracle")
    assert result.returncode == 0 and "oracle only" in result.stdout


# --- the mirror conversion ---------------------------------------------------------------------


def _fake_snapshot(root: Path, *, pickle: bool = True, tokenizer_json: bool = False) -> Path:
    torch = pytest.importorskip(
        "torch", reason="needs torch of the host venv (the gate image installs no ML runtime)"
    )
    snap = root / "snap"
    snap.mkdir()
    (snap / "config.json").write_text('{"model_type": "bert"}')
    (snap / "vocab.txt").write_text(
        "\n".join(["[PAD]", "[UNK]", "[CLS]", "[SEP]", "[MASK]", "hello", "world"])
    )
    (snap / "tokenizer_config.json").write_text('{"tokenizer_class": "BertTokenizer"}')
    if pickle:
        shared = torch.arange(6, dtype=torch.float32)
        torch.save(
            {"embed.weight": shared.view(2, 3), "head.weight": shared, "ids": torch.arange(3)},
            snap / "pytorch_model.bin",
        )
    if tokenizer_json:
        (snap / "tokenizer.json").write_text("{}")
    return snap


def _entry(hosting: str = "hf-mirror") -> dict:
    return {
        "id": "toy",
        "repo": "org/toy",
        "revision": "0" * 40,
        "licence": "Apache-2.0",
        "licence_source": "https://example.test/card",
        "notice": "state the changes",
        "redistribution": "permitted" if hosting == "hf-mirror" else "not-clearly-permitted",
        "hosting": hosting,
    }


def test_the_models_without_safetensors_or_tokenizer_json_are_the_ones_the_report_names() -> None:
    models = {m["id"]: m for m in _doc()["models"]}
    no_safetensors = {
        i for i, m in models.items() if not m["safetensors"] and i != "spacy-en-core-web-sm"
    }
    assert no_safetensors == {"toxicity-multi", "gliner-pii", "deberta-v3-small"}
    text_models = [
        i
        for i in models
        if i not in ("gender", "silero-vad-v6", "deberta-v3-small", "spacy-en-core-web-sm")
    ]
    no_tokenizer_json = {i for i in text_models if not models[i]["tokenizer_json"]}
    assert no_tokenizer_json == {"toxicity-en", "toxicity-multi"}


@pytest.mark.host_venv_only
def test_pickle_to_safetensors_keeps_every_tensor_including_aliased_ones(tmp_path: Path) -> None:
    torch = pytest.importorskip(
        "torch", reason="needs torch of the host venv (the gate image installs no ML runtime)"
    )
    safetensors_torch = pytest.importorskip(
        "safetensors.torch",
        reason="needs safetensors of the host venv (the gate image installs no ML runtime)",
    )
    snap = _fake_snapshot(tmp_path)
    report = convert_for_mirror.pickle_to_safetensors(
        snap / "pytorch_model.bin", tmp_path / "m.safetensors"
    )
    back = safetensors_torch.load_file(str(tmp_path / "m.safetensors"))
    assert report["tensors"] == 3 and set(back) == {"embed.weight", "head.weight", "ids"}
    assert torch.equal(back["embed.weight"].flatten(), torch.arange(6, dtype=torch.float32))


@pytest.mark.host_venv_only
def test_a_pickle_that_runs_code_is_refused_and_leaves_no_output(tmp_path: Path) -> None:
    torch = pytest.importorskip(
        "torch", reason="needs torch of the host venv (the gate image installs no ML runtime)"
    )

    class Evil:
        def __reduce__(self):
            return (eval, ("1 + 1",))

    source = tmp_path / "pytorch_model.bin"
    torch.save({"w": Evil()}, source)
    with pytest.raises(Exception, match="(?i)weights_only|unsupported|Unpickl"):
        convert_for_mirror.pickle_to_safetensors(source, tmp_path / "out.safetensors")
    assert not (tmp_path / "out.safetensors").exists()


@pytest.mark.host_venv_only
def test_a_nested_checkpoint_is_refused(tmp_path: Path) -> None:
    torch = pytest.importorskip(
        "torch", reason="needs torch of the host venv (the gate image installs no ML runtime)"
    )
    source = tmp_path / "pytorch_model.bin"
    torch.save({"state": {"w": torch.zeros(2)}}, source)
    with pytest.raises(ValueError, match="flat state dict"):
        convert_for_mirror.pickle_to_safetensors(source, tmp_path / "o.safetensors")


@pytest.mark.host_venv_only
def test_the_tokenizer_json_encodes_like_the_fast_tokenizer_it_came_from(tmp_path: Path) -> None:
    pytest.importorskip(
        "transformers",
        reason="needs transformers of the host venv (the gate image installs no ML runtime)",
    )
    tokenizers = pytest.importorskip(
        "tokenizers",
        reason="needs tokenizers of the host venv (the gate image installs no ML runtime)",
    )
    snap = _fake_snapshot(tmp_path, pickle=False)
    report = convert_for_mirror.write_tokenizer_json(snap, tmp_path / "tokenizer.json")
    loaded = tokenizers.Tokenizer.from_file(str(tmp_path / "tokenizer.json"))
    assert report["class"].startswith("Bert")
    assert loaded.encode("hello world").ids == [2, 5, 6, 3]  # [CLS] hello world [SEP]


@pytest.mark.host_venv_only
def test_convert_is_deterministic_verifiable_and_writes_a_notice_only_when_hosted(
    tmp_path: Path,
) -> None:
    pytest.importorskip(
        "transformers",
        reason="needs transformers of the host venv (the gate image installs no ML runtime)",
    )
    snap = _fake_snapshot(tmp_path)
    first = convert_for_mirror.convert(_entry(), snap, tmp_path / "a")
    second = convert_for_mirror.convert(_entry(), snap, tmp_path / "b")
    assert first["sha256"] == second["sha256"]
    assert first["files"].keys() >= {"model.safetensors", "tokenizer.json", "NOTICE", "config.json"}
    assert convert_for_mirror.verify(tmp_path / "a") == []
    (tmp_path / "a" / "config.json").write_text("{}")
    assert convert_for_mirror.verify(tmp_path / "a") == ["config.json: sha256 differs"]
    installed = convert_for_mirror.convert(_entry("install-time-conversion"), snap, tmp_path / "c")
    assert "NOTICE" not in installed["files"]
    assert installed["files"]["model.safetensors"] == first["files"]["model.safetensors"]


@pytest.mark.host_venv_only
def test_convert_copies_existing_safetensors_and_tokenizer_json_unchanged(tmp_path: Path) -> None:
    snap = _fake_snapshot(tmp_path, pickle=False, tokenizer_json=True)
    (snap / "model.safetensors").write_bytes(b"weights")
    doc = convert_for_mirror.convert(_entry(), snap, tmp_path / "out")
    assert (tmp_path / "out" / "model.safetensors").read_bytes() == b"weights"
    assert (tmp_path / "out" / "tokenizer.json").read_text() == "{}"
    assert doc["steps"]["weights"].startswith("copied")


def test_the_inventory_names_the_conversion_steps_each_snapshot_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MODEL_PARITY_WORK", str(tmp_path))
    entry = {**_entry(), "id": "toy"}
    snapshot = convert_for_mirror.snapshot_dir(entry)
    snapshot.mkdir(parents=True)
    (snapshot / "config.json").write_text("{}")
    (snapshot / "pytorch_model.bin").write_bytes(b"x")
    (row,) = convert_for_mirror.inventory_rows([entry])
    assert row["steps"] == ["pickle-to-safetensors", "write-tokenizer-json"]
    assert (
        convert_for_mirror.inventory_rows([{**entry, "revision": "1" * 40}])[0]["snapshot"] is False
    )


def _vad_dir(path: Path, probs: list[float], regions: list[list[int]]) -> Path:
    path.mkdir()
    doc = {"files": {"a": {"probs": probs, "regions": regions}}}
    (path / "outputs.json").write_text(json.dumps(doc))
    return path


def test_the_silero_target_fails_on_a_probability_or_a_region_that_moves(tmp_path: Path) -> None:
    oracle = _vad_dir(tmp_path / "o", [0.1, 0.9, 0.2], [[512, 1024]])
    same = _vad_dir(tmp_path / "same", [0.1, 0.9 + 5e-5, 0.2], [[512, 1024]])
    assert all(r["ok"] for r in compare_targets.run("silero-vad", oracle, same))

    drifted = _vad_dir(tmp_path / "drift", [0.1, 0.9 + 2e-3, 0.2], [[512, 1024]])
    assert not compare_targets.run("silero-vad", oracle, drifted)[0]["ok"]
    flipped = _vad_dir(tmp_path / "flip", [0.1, 0.4, 0.2], [[512, 1024]])
    assert (
        compare_targets.run("silero-vad", oracle, flipped)[0]["metrics"]["flag_disagreements"] == 1
    )
    moved = _vad_dir(tmp_path / "moved", [0.1, 0.9, 0.2], [[512, 1056]])
    assert not compare_targets.run("silero-vad", oracle, moved)[1]["ok"]


# -- SX-1: the gender oracle over bank recording sets ---------------------------------------------


def _bank_with_attributes(tmp_path: Path):
    sys.path.insert(0, str(_REPO / "scripts" / "bench"))
    from gender_head import data as gender_data
    from speaker_bank import attributes
    from speaker_bank import store

    layout = store.Layout(tmp_path / "bank")
    rows = attributes.build_rows(
        "ami", ["FAA001", "MAA002", "ZZZ999"], {"FAA001": "F", "MAA002": "M"}, "a" * 64
    )
    attributes.write(layout, "ami", rows)
    paths = gender_data.BankPaths(layout, tmp_path / "bank.sha256", tmp_path / "keys.json")
    store.append_manifest(layout, paths.manifest, paths.keys)
    return paths, layout


def _rttm(tmp_path: Path) -> Path:
    path = tmp_path / "R1.rttm"
    path.write_text(
        "SPEAKER R1 1 0.000 2.000 <NA> <NA> FAA001 <NA> <NA>\n"
        "SPEAKER R1 1 3.000 1.500 <NA> <NA> MAA002 <NA> <NA>\n"
        "SPEAKER R1 1 5.000 1.000 <NA> <NA> ZZZ999 <NA> <NA>\n",
        encoding="utf-8",
    )
    return path


def test_gender_sets_build_oracle_inputs_with_sex_from_the_pinned_attributes(tmp_path) -> None:
    import gender_sets
    from speaker_bank.catalog import Recording

    paths, _ = _bank_with_attributes(tmp_path)
    rec = Recording("ami", "R1", "test", tmp_path / "R1.wav", "f" * 64, 6.0, _rttm(tmp_path))
    out = gender_sets.build_inputs([rec], paths, tmp_path / "inputs")
    assert [p.name for p in out] == ["ami_R1.json"]
    doc = json.loads(out[0].read_text(encoding="utf-8"))
    assert doc["name"] == "R1"
    assert doc["audio"] == str(tmp_path / "R1.wav") and doc["audio_sha256"] == "f" * 64
    assert doc["sex"] == {"FAA001": "female", "MAA002": "male"}  # ZZZ999 is excluded
    assert {s["speaker"] for s in doc["rttm"]} == {"FAA001", "MAA002", "ZZZ999"}


def test_gender_sets_refuse_attributes_that_are_not_pinned(tmp_path) -> None:
    import gender_sets
    from speaker_bank.catalog import Recording
    from speaker_bank.errors import BankError

    paths, layout = _bank_with_attributes(tmp_path)
    paths.manifest.write_text("", encoding="utf-8")  # nothing pinned any more
    rec = Recording("ami", "R1", "test", tmp_path / "R1.wav", "f" * 64, 6.0, _rttm(tmp_path))
    with pytest.raises(BankError, match="not pinned"):
        gender_sets.build_inputs([rec], paths, tmp_path / "inputs")
