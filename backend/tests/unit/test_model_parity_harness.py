"""The model parity harness (RF-A): sets manifest, inputs builder, fixtures and the compare kinds.

Stdlib-only scripts under ``scripts/model_parity`` are imported by path, like the WN oracle tests.
Tests that need the NAS or the built inputs skip when they are absent (CI); the rest are pure.
"""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_DIR = _REPO / "scripts" / "model_parity"
if str(_DIR) not in sys.path:
    sys.path.insert(0, str(_DIR))

import build_sets
import e21
import fetch_models
import oracle_common
import oracle_pii_units
import parity_manifest as manifest_rules
from parity_common import SEED
from parity_common import seeded_sample

_MANIFEST = _REPO / "docs" / "benchmark-corpus" / "model_parity_sets.json"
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
    tox_ml["sources"].append({"path": "docs/benchmark-results/tox_ml.json", "sha256": "0" * 64})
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

_FETCH = _REPO / "scripts" / "fetch-rag-eval-data.sh"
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
        rows = (_REPO / "scripts" / "rag-eval-manifests" / f"{key}.tsv").read_text().splitlines()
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


def test_every_oracle_prints_help_in_isolated_mode_without_loading_a_model() -> None:
    assert len(_ORACLES) == 6
    for name in _ORACLES:
        result = subprocess.run(
            [sys.executable, "-I", str(_DIR / name), "--help"],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert result.returncode == 0, (name, result.stderr[-300:])
        assert "--limit" in result.stdout, name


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


def test_fetch_plan_reads_pickles_only_where_safetensors_are_missing() -> None:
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
