"""Speaker attribute labels (SX-1 step 0): sex per participant, written once and never overwritten."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_bank import attributes
from speaker_bank import store
from speaker_bank.errors import BankError

# Placeholder participants: ids shaped like AMI's and ICSI's, not read from either corpus.
_AMI_XML = b"""<?xml version="1.0" encoding="ISO-8859-1" standalone="yes"?>
<nite:root nite:id="participants.00" xmlns:nite="http://nite.sourceforge.net/">
  <participant nite:id="FAA001" sex="F" age_at_collection="20.0"/>
  <participant nite:id="MAA002" sex="M" age_at_collection="25.0"/>
  <participant nite:id="MAA003" sex="M" age_at_collection="31.0"/>
</nite:root>
"""
_ICSI_XML = b"""<?xml version="1.0" encoding="ISO-8859-1" standalone="yes"?>
<nite:root nite:id="speakers.1" xmlns:nite="http://nite.sourceforge.net/">
  <speaker nite:id="speakers.2" gender="Male" tag="ma001"/>
  <speaker nite:id="speakers.3" gender="female" tag="fa002"/>
  <speaker nite:id="speakers.4" tag="xa003"/>
</nite:root>
"""


def test_ami_sex_is_read_from_the_participants_xml():
    assert attributes.read_ami_sex(_AMI_XML) == {"FAA001": "F", "MAA002": "M", "MAA003": "M"}


def test_icsi_gender_accepts_both_capitalisations_and_keeps_a_missing_one_as_none():
    assert attributes.read_icsi_sex(_ICSI_XML) == {"ma001": "M", "fa002": "F", "xa003": None}


def test_an_unknown_sex_value_is_an_error_not_a_guess():
    bad = _AMI_XML.replace(b'sex="F"', b'sex="X"')
    with pytest.raises(BankError, match="FAA001"):
        attributes.read_ami_sex(bad)


def test_ami_ids_without_an_xml_row_use_the_id_letter_and_say_so():
    rows = attributes.build_rows(
        "ami", ["FAA001", "MTD009PM", "FTD019UID"], attributes.read_ami_sex(_AMI_XML), "a" * 64
    )
    by_id = {r["participant_id"]: r for r in rows}
    assert (by_id["ami:FAA001"]["sex"], by_id["ami:FAA001"]["source"]) == ("F", "participants.xml")
    assert (by_id["ami:MTD009PM"]["sex"], by_id["ami:MTD009PM"]["source"]) == (
        "M",
        "global_id_letter",
    )
    assert by_id["ami:FTD019UID"]["sex"] == "F"
    assert all(r["source_sha256"] == "a" * 64 for r in rows)


def test_an_ami_id_whose_letter_is_neither_f_nor_m_is_excluded_with_a_reason():
    (row,) = attributes.build_rows("ami", ["ZZZ999"], {}, "a" * 64)
    assert row["sex"] is None
    assert "global id" in row["excluded"]


def test_an_icsi_speaker_without_gender_is_excluded_not_read_from_its_tag():
    rows = attributes.build_rows(
        "icsi", ["xa003", "ma001"], attributes.read_icsi_sex(_ICSI_XML), "b" * 64
    )
    by_id = {r["participant_id"]: r for r in rows}
    assert by_id["icsi:xa003"]["sex"] is None
    assert "no gender" in by_id["icsi:xa003"]["excluded"]
    assert by_id["icsi:ma001"]["sex"] == "M"


def test_icsi_never_falls_back_to_the_tag_letter():
    # ICSI's first letter is also a code, but the plan's rule names XML only for ICSI.
    (row,) = attributes.build_rows("icsi", ["me999"], {}, "b" * 64)
    assert row["sex"] is None


def test_rows_are_sorted_and_carry_the_schema():
    rows = attributes.build_rows(
        "ami", ["MAA003", "FAA001"], attributes.read_ami_sex(_AMI_XML), "a" * 64
    )
    assert [r["participant_id"] for r in rows] == ["ami:FAA001", "ami:MAA003"]
    assert {r["schema"] for r in rows} == {"ot-speaker-bank-attributes/v1"}


def test_a_written_file_is_never_overwritten_with_other_content(tmp_path):
    layout = store.Layout(tmp_path / "bank")
    rows = attributes.build_rows("ami", ["FAA001"], attributes.read_ami_sex(_AMI_XML), "a" * 64)
    attributes.write(layout, "ami", rows)
    attributes.write(layout, "ami", rows)  # identical bytes: a no-op
    other = attributes.build_rows("ami", ["MAA002"], attributes.read_ami_sex(_AMI_XML), "a" * 64)
    with pytest.raises(BankError, match="refusing to overwrite"):
        attributes.write(layout, "ami", other)


def test_load_returns_sex_by_participant_and_drops_the_excluded(tmp_path):
    layout = store.Layout(tmp_path / "bank")
    rows = attributes.build_rows(
        "icsi", ["xa003", "ma001", "fa002"], attributes.read_icsi_sex(_ICSI_XML), "b" * 64
    )
    attributes.write(layout, "icsi", rows)
    assert attributes.load(layout, "icsi") == {"icsi:ma001": "M", "icsi:fa002": "F"}


def test_load_of_a_missing_file_names_the_command_that_writes_it(tmp_path):
    with pytest.raises(BankError, match="attributes.py build"):
        attributes.load(store.Layout(tmp_path / "bank"), "ami")


def test_verify_names_a_changed_file_and_a_changed_source(tmp_path):
    layout = store.Layout(tmp_path / "bank")
    source = tmp_path / "participants.xml"
    source.write_bytes(_AMI_XML)
    rows = attributes.build_rows(
        "ami", ["FAA001", "MAA002"], attributes.read_ami_sex(_AMI_XML), store.sha256_bytes(_AMI_XML)
    )
    attributes.write(layout, "ami", rows)
    assert attributes.verify_dataset(layout, "ami", ["FAA001", "MAA002"], source) == []
    source.write_bytes(_AMI_XML.replace(b"MAA002", b"MAA009"))
    problems = attributes.verify_dataset(layout, "ami", ["FAA001", "MAA002"], source)
    assert any("source_sha256" in p or "differs" in p for p in problems)


def test_the_file_is_jsonl_with_one_participant_per_line(tmp_path):
    layout = store.Layout(tmp_path / "bank")
    rows = attributes.build_rows(
        "ami", ["FAA001", "MAA002"], attributes.read_ami_sex(_AMI_XML), "a" * 64
    )
    attributes.write(layout, "ami", rows)
    lines = layout.attributes("ami").read_text().splitlines()
    assert [json.loads(line)["participant_id"] for line in lines] == ["ami:FAA001", "ami:MAA002"]
    assert layout.relative(layout.attributes("ami")) == "labels/attributes/ami.participants.jsonl"


_AMI_REAL = Path(
    "/mnt/nas/opentranscribe-benchmarks/ami/ami_public_manual_1.6.2/corpusResources/participants.xml"
)


@pytest.mark.skipif(not _AMI_REAL.is_file(), reason="AMI participants.xml is not on this host")
def test_the_real_ami_xml_has_the_counts_the_plan_recorded():
    sex = attributes.read_ami_sex(_AMI_REAL.read_bytes())
    assert (len(sex), sum(v == "M" for v in sex.values()), sum(v == "F" for v in sex.values())) == (
        189,
        123,
        66,
    )
    # the id's first letter is AMI's own coding and agrees with `sex` on every row
    assert all(pid[0] == value for pid, value in sex.items())
