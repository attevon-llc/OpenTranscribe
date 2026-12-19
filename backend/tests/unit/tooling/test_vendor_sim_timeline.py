"""Simulated vendor speaker timelines (SX-4): recipes, cues, Embed items, the build command.

Labels only: no audio and no real data. The speed experiments design notes.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from parity.schema import SchemaError
from vendor_sim import cues
from vendor_sim import items
from vendor_sim import recipes
from vendor_sim import spans
from vendor_sim import timeline
from vendor_sim.model import Participant
from vendor_sim.model import Timeline
from vendor_sim.model import parse_timeline
from vendor_sim.model import timeline_doc

DURATION = 100.0


def _timeline(duration: float = DURATION) -> Timeline:
    """Three participants with an overlap (A and B), a nested turn (C inside A) and a gap."""
    return Timeline(
        recording_id="REC1",
        dataset="ami",
        duration_s=duration,
        recipe="clean",
        seed=1,
        reference_rttm_sha256="0" * 64,
        participants=(
            Participant("ami:A", ("ami:A",), ((0.0, 10.0), (30.0, 40.0), (70.0, 90.0))),
            Participant("ami:B", ("ami:B",), ((8.0, 20.0), (50.0, 60.0), (95.0, 100.0))),
            Participant("ami:C", ("ami:C",), ((2.0, 4.0), (21.0, 23.0), (61.0, 62.0))),
        ),
    )


def _union(t: Timeline) -> list[tuple[float, float]]:
    merged: list[tuple[float, float]] = spans.merge([s for p in t.participants for s in p.turns])
    return merged


def _by_id(t: Timeline) -> dict[str, Participant]:
    return {p.id: p for p in t.participants}


def test_clean_is_the_reference() -> None:
    base = _timeline()
    assert recipes.apply_recipe(base, "clean", seed=1).participants == base.participants


def test_room_merges_two_participants_and_keeps_the_speech() -> None:
    base = _timeline()
    out = recipes.apply_recipe(base, "room:A+B", seed=1)
    assert len(out.participants) == len(base.participants) - 1
    shared = _by_id(out)["ami:A"]
    assert shared.members == ("ami:A", "ami:B")
    assert "ami:B" not in _by_id(out)
    assert _union(out) == _union(base)
    # the device holds both people's talk, overlap merged
    assert shared.turns[0] == (0.0, 20.0)


def test_room_accepts_reference_codes_and_refuses_unknown_ones() -> None:
    base = _timeline()
    assert recipes.apply_recipe(base, "room:C+A", seed=1).recipe == "room:C+A"
    with pytest.raises(ValueError, match="ZZZ"):
        recipes.apply_recipe(base, "room:A+ZZZ", seed=1)


def test_every_pair_of_participants_is_a_room_recipe() -> None:
    pairs = recipes.room_recipes(_timeline())
    assert pairs == ["room:A+B", "room:A+C", "room:B+C"]


def test_shift_moves_every_boundary_and_clamps() -> None:
    base = _timeline()
    out = recipes.apply_recipe(base, "shift:+0.5", seed=1)
    a = _by_id(out)["ami:A"].turns
    assert a == ((0.5, 10.5), (30.5, 40.5), (70.5, 90.5))
    b = _by_id(out)["ami:B"].turns
    assert b[-1] == (95.5, 100.0)  # clamped at the duration
    back = recipes.apply_recipe(base, "shift:-0.5", seed=1)
    assert _by_id(back)["ami:A"].turns[0] == (0.0, 9.5)  # clamped at 0
    # a turn pushed wholly past the end disappears
    late = recipes.apply_recipe(base, "shift:+5", seed=1)
    assert all(
        end <= DURATION and start >= 0.0 for p in late.participants for start, end in p.turns
    )
    assert _by_id(late)["ami:B"].turns == ((13.0, 25.0), (55.0, 65.0))


def test_late_off_extends_every_end_only() -> None:
    out = recipes.apply_recipe(_timeline(), "late_off:1", seed=1)
    a = _by_id(out)["ami:A"].turns
    assert a == ((0.0, 11.0), (30.0, 41.0), (70.0, 91.0))
    assert _by_id(out)["ami:B"].turns[-1] == (95.0, 100.0)


def test_coarse_merges_close_turns_then_drops_short_ones() -> None:
    base = Timeline(
        recording_id="R",
        dataset="ami",
        duration_s=50.0,
        recipe="clean",
        seed=1,
        reference_rttm_sha256="0" * 64,
        participants=(
            Participant("ami:A", ("ami:A",), ((0.0, 5.0), (6.5, 9.0), (20.0, 20.3), (30.0, 33.0))),
        ),
    )
    out = recipes.apply_recipe(base, "coarse:2", seed=1)
    assert _by_id(out)["ami:A"].turns == ((0.0, 9.0), (30.0, 33.0))


def test_active_only_gives_the_overlap_to_the_earlier_speaker() -> None:
    base = _timeline()
    out = recipes.apply_recipe(base, "active_only", seed=1)
    assert _union(out) == _union(base)
    by = _by_id(out)
    assert by["ami:B"].turns[0] == (10.0, 20.0)  # A held 8-10
    assert by["ami:C"].turns[0:1] != ((2.0, 4.0),)  # C's first turn sat inside A's: gone
    everyone = sorted((s, e, p.id) for p in out.participants for s, e in p.turns)
    for (_, end, who), (start, _, other) in zip(everyone, everyone[1:], strict=False):
        assert end <= start + 1e-9 or who == other


def test_join_late_removes_the_first_seconds_of_one_participant() -> None:
    base = _timeline()
    out = recipes.apply_recipe(base, "join_late:35@A", seed=1)
    assert _by_id(out)["ami:A"].turns == ((35.0, 40.0), (70.0, 90.0))
    assert _by_id(out)["ami:B"].turns == _by_id(base)["ami:B"].turns


def test_join_late_without_a_target_is_seeded() -> None:
    base = _timeline()
    first = recipes.apply_recipe(base, "join_late:15", seed=3)
    again = recipes.apply_recipe(base, "join_late:15", seed=3)
    assert first == again
    assert first != base


def test_unknown_recipe_is_refused() -> None:
    with pytest.raises(ValueError, match="recipe"):
        recipes.apply_recipe(_timeline(), "warp:3", seed=1)


def test_document_round_trip_and_schema_check() -> None:
    base = _timeline()
    doc = timeline_doc(base)
    assert doc["schema"] == "ot-vendor-timeline/v1"
    assert parse_timeline(json.loads(json.dumps(doc))) == base
    with pytest.raises(SchemaError):
        parse_timeline({**doc, "schema": "nope"})
    bad = json.loads(json.dumps(doc))
    bad["participants"][0]["turns"][0] = [5.0, 1.0]
    with pytest.raises(SchemaError):
        parse_timeline(bad)


def _select(segments):
    """The app's rule stand-in: each label's two longest stretches."""
    out: dict[str, list[tuple[float, float]]] = {}
    for label in sorted({s[0] for s in segments}):
        mine = sorted(((e - s, s, e) for lab, s, e in segments if lab == label), reverse=True)
        out[label] = [(s, e) for _, s, e in mine[:2]]
    return out


def test_probe_windows_stay_in_the_participants_own_clean_speech() -> None:
    base = _timeline()
    plan = items.plan_items(base, select=_select, probes=12)
    others = {
        p.id: spans.merge([s for q in base.participants if q.id != p.id for s in q.turns])
        for p in base.participants
    }
    owner = {k: v["participant_id"] for k, v in plan["participants"].items()}
    own = {p.id: p.turns for p in base.participants}
    probes = [i for i in plan["items"] if i["kind"] == "probe"]
    assert probes
    for item in probes:
        ((start, end),) = item["windows"]
        who = owner[item["participant"]]
        assert 2.0 <= end - start <= 10.0
        assert spans.subtract([(start, end)], others[who]) == [(start, end)]  # no other voice
        assert any(a <= start and end <= b for a, b in own[who])


def test_probes_are_capped_ordered_and_spread() -> None:
    long_turns = tuple((float(i * 20), float(i * 20 + 15)) for i in range(10))
    base = Timeline(
        "R", "ami", 300.0, "clean", 1, "0" * 64, (Participant("ami:A", ("ami:A",), long_turns),)
    )
    plan = items.plan_items(base, select=_select, probes=12)
    windows = [i["windows"][0] for i in plan["items"] if i["kind"] == "probe"]
    assert len(windows) == 12
    starts = [w[0] for w in windows]
    assert starts == sorted(starts)
    assert starts[0] < 40 and starts[-1] > 150  # spread over the whole talk, not the head of it
    assert all(b <= a2 for (_, b), (a2, _) in zip(windows, windows[1:], strict=False))


def test_item_ids_are_opaque_and_the_map_names_the_participants() -> None:
    plan = items.plan_items(_timeline(), select=_select, probes=4)
    for item in plan["items"]:
        assert "ami" not in item["item_id"] and ":" not in item["item_id"]
    assert plan["schema"] == "ot-vendor-items/v1"
    assert {v["participant_id"] for v in plan["participants"].values()} == {
        "ami:A",
        "ami:B",
        "ami:C",
    }
    voice = [i for i in plan["items"] if i["kind"] == "voiceprint"]
    assert len(voice) == 3 and all(i["windows"] for i in voice)


def test_a_participant_without_enough_speech_is_flagged_not_dropped() -> None:
    plan = items.plan_items(_timeline(), select=_select, probes=4, min_speech_s=10.0)
    flags = {v["participant_id"]: v["insufficient_speech"] for v in plan["participants"].values()}
    assert flags == {"ami:A": False, "ami:B": False, "ami:C": True}


def test_cues_group_a_speakers_words_and_split_on_pauses() -> None:
    words = [
        {"w": "hello", "start": 0.0, "end": 0.4, "speaker": "A"},
        {"w": "there", "start": 0.5, "end": 0.9, "speaker": "A"},
        {"w": "right", "start": 1.0, "end": 1.3, "speaker": "B"},
        {"w": "so", "start": 5.0, "end": 5.2, "speaker": "A"},
        {"w": "um", "start": None, "end": None, "speaker": "A"},
        {"w": "yes", "start": 5.3, "end": 5.6, "speaker": "A"},
    ]
    doc = cues.words_to_cues(words, dataset="ami", recording_id="R", max_gap_s=1.0)
    assert doc["schema"] == "ot-vendor-cues/v1"
    assert [(c["participant_id"], c["text"]) for c in doc["cues"]] == [
        ("ami:A", "hello there"),
        ("ami:B", "right"),
        ("ami:A", "so um yes"),
    ]
    assert doc["cues"][2]["start"] == 5.0 and doc["cues"][2]["end"] == 5.6


def test_cues_split_a_long_run_at_the_maximum_length() -> None:
    words = [
        {"w": f"w{i}", "start": i * 0.5, "end": i * 0.5 + 0.4, "speaker": "A"} for i in range(60)
    ]
    doc = cues.words_to_cues(words, dataset="ami", recording_id="R", max_gap_s=1.0, max_len_s=10.0)
    assert len(doc["cues"]) >= 3
    assert all(c["end"] - c["start"] <= 10.0 + 1e-9 for c in doc["cues"])
    assert sum(c["n_words"] for c in doc["cues"]) == 60


RTTM = """\
SPEAKER REC1 1 0.000 10.000 <NA> <NA> A <NA> <NA>
SPEAKER REC1 1 8.000 12.000 <NA> <NA> B <NA> <NA>
SPEAKER REC1 1 30.000 10.000 <NA> <NA> A <NA> <NA>
"""


def _write_reference(tmp_path: Path) -> Path:
    root = tmp_path / "speech"
    (root / "ami" / "references").mkdir(parents=True)
    (root / "ami" / "references" / "REC1.rttm").write_text(RTTM)
    ref = tmp_path / "REC1.json"
    ref.write_text(
        json.dumps(
            {
                "schema": "ot-parity-ref/v1",
                "corpus": "ami",
                "recording_id": "REC1",
                "scored_region": [0.0, 50.0],
                "turns_rttm": "ami/references/REC1.rttm",
                "words": [],
            }
        )
    )
    return ref


def test_build_is_deterministic_and_writes_one_file_per_recipe(tmp_path: Path) -> None:
    ref = _write_reference(tmp_path)
    out = tmp_path / "out"
    argv = [
        "build",
        "--ref",
        str(ref),
        "--rttm-root",
        str(tmp_path / "speech"),
        "--recipe",
        "room:A+B",
        "--recipe",
        "join_late:5",
        "--seed",
        "1",
        "--out",
        str(out),
    ]
    assert timeline.main(argv) == 0
    path = out / "room_A+B" / "REC1.timeline.json"
    assert path.is_file() and (out / "join_late_5" / "REC1.timeline.json").is_file()
    first = path.read_bytes()
    assert timeline.main(argv) == 0
    assert path.read_bytes() == first
    doc = json.loads(first)
    assert doc["recipe"] == "room:A+B" and doc["seed"] == 1
    assert len(doc["participants"]) == 1


def test_build_expands_every_room_pair(tmp_path: Path) -> None:
    ref = _write_reference(tmp_path)
    out = tmp_path / "out"
    argv = [
        "build",
        "--ref",
        str(ref),
        "--rttm-root",
        str(tmp_path / "speech"),
        "--recipe",
        "room:all",
        "--out",
        str(out),
    ]
    assert timeline.main(argv) == 0
    assert (out / "room_A+B" / "REC1.timeline.json").is_file()


def test_items_command_writes_next_to_the_timeline(tmp_path: Path) -> None:
    ref = _write_reference(tmp_path)
    out = tmp_path / "out"
    timeline.main(
        [
            "build",
            "--ref",
            str(ref),
            "--rttm-root",
            str(tmp_path / "speech"),
            "--recipe",
            "clean",
            "--out",
            str(out),
        ]
    )
    path = out / "clean" / "REC1.timeline.json"
    assert timeline.main(["items", "--timeline", str(path), "--probes", "4"]) == 0
    doc = json.loads((out / "clean" / "REC1.items.json").read_text())
    assert doc["schema"] == "ot-vendor-items/v1" and doc["recording_id"] == "REC1"
