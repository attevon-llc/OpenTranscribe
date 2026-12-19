"""``scripts/bench/soak_corpus_manifest.py``: which files a run takes, and the hardlinked watch folder."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
sys.path.insert(0, str(_SCRIPTS))
import soak_corpus_manifest as corpus

MIN = 60.0


# --- corpus selection ---------------------------------------------------------------------------


def _manifest(tmp_path: Path, rows: list[tuple[str, Any, str]]) -> Path:
    path = tmp_path / "manifest.tsv"
    lines = ["path\tfile_duration_s\tstatus\textra"]
    lines += [f"{p}\t{d}\t{s}\tz" for p, d, s in rows]
    path.write_text("\n".join(lines) + "\n")
    return path


def _four_tiers(tmp_path: Path, each: int = 9) -> Path:
    rows = []
    for tier, minutes in enumerate((30, 90, 150, 240)):
        rows += [(f"tier{tier}_{i}.mp4", minutes * MIN + i, "ok") for i in range(each)]
    return _manifest(tmp_path, rows)


def test_speed_takes_six_from_each_duration_tier_by_default(tmp_path: Path) -> None:
    doc = corpus.build_selection(_four_tiers(tmp_path), "speed", 1, "root")
    assert doc["tier_counts"] == {"lt60": 6, "60-120": 6, "120-180": 6, "gt180": 6}
    assert len(doc["files"]) == 24
    assert doc["params"]["per_tier"] == 6 and doc["params"]["seed"] == 1


def test_per_tier_overrides_and_a_short_tier_gives_what_it_has(tmp_path: Path) -> None:
    doc = corpus.build_selection(_four_tiers(tmp_path, each=3), "speed", 1, "r", per_tier=5)
    assert doc["tier_counts"] == {"lt60": 3, "60-120": 3, "120-180": 3, "gt180": 3}
    doc = corpus.build_selection(_four_tiers(tmp_path), "speed", 1, "r", per_tier=2)
    assert len(doc["files"]) == 8


def test_tier_edges_are_lower_bound_inclusive() -> None:
    assert corpus.tier_of(59 * MIN) == "lt60"
    assert corpus.tier_of(60 * MIN) == "60-120"
    assert corpus.tier_of(120 * MIN) == "120-180"
    assert corpus.tier_of(180 * MIN) == "gt180"


def test_same_seed_same_selection_whatever_the_row_order(tmp_path: Path) -> None:
    rows = [(f"f{i}.mp4", (20 + i * 13) * MIN, "ok") for i in range(60)]
    a = corpus.build_selection(_manifest(tmp_path, rows), "speed", 5, "r")
    b = corpus.build_selection(_manifest(tmp_path, rows[::-1]), "speed", 5, "r")
    c = corpus.build_selection(_manifest(tmp_path, rows), "speed", 6, "r")
    assert a == b
    assert [f["path"] for f in a["files"]] != [f["path"] for f in c["files"]]


def test_duplicates_empty_paths_and_bad_durations_are_left_out(tmp_path: Path) -> None:
    path = _manifest(
        tmp_path,
        [
            ("a.mp4", 100, "ok"),
            ("dup.mp4", 100, "duplicate_of_a"),
            ("Dup2.mp4", 100, "Duplicate"),
            ("", 100, "ok"),
            ("nodur.mp4", "", "ok"),
            ("b.mp4", 200, "ok"),
        ],
    )
    rows, skipped = corpus.read_manifest(path)
    assert [r["path"] for r in rows] == ["a.mp4", "b.mp4"]
    assert skipped == 4


def test_long_is_the_n_longest_and_soak_is_everything_shuffled(tmp_path: Path) -> None:
    rows = [(f"f{i:02d}.mp4", (i + 1) * MIN, "ok") for i in range(20)]
    path = _manifest(tmp_path, rows)
    longest = corpus.build_selection(path, "long", 1, "r", count=3)
    assert [f["path"] for f in longest["files"]] == ["f19.mp4", "f18.mp4", "f17.mp4"]
    everything = corpus.build_selection(path, "soak", 3, "r")
    names = [f["path"] for f in everything["files"]]
    assert sorted(names) == sorted(r[0] for r in rows)
    assert names != sorted(names)
    assert names == [f["path"] for f in corpus.build_selection(path, "soak", 3, "r")["files"]]


def test_a_manifest_without_the_columns_is_refused(tmp_path: Path) -> None:
    bad = tmp_path / "m.tsv"
    bad.write_text("path\tother\na\tb\n")
    with pytest.raises(ValueError, match="file_duration_s"):
        corpus.read_manifest(bad)


def test_cli_writes_the_selection_with_its_parameters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "sel.json"
    argv = ["--manifest", str(_four_tiers(tmp_path)), "--select", "speed", "--seed", "4"]
    monkeypatch.delenv("OT_SOAK_CORPUS_ROOT", raising=False)
    assert corpus.main([*argv, "--out", str(out)]) == 2
    assert not out.exists()
    monkeypatch.setenv("OT_SOAK_CORPUS_ROOT", "ENVROOT")
    assert corpus.main([*argv, "--out", str(out)]) == 0
    doc = json.loads(out.read_text())
    assert doc["corpus_root"] == "ENVROOT" and doc["params"]["seed"] == 4
    assert corpus.main([*argv, "--corpus-root", "ARG", "--out", str(out)]) == 0
    assert json.loads(out.read_text())["corpus_root"] == "ARG"


# --- materialising a selection ----------------------------------------------------------------


def _corpus(tmp_path: Path, names: list[str]) -> tuple[Path, dict[str, Any]]:
    root = tmp_path / "corpus"
    (root / "sub").mkdir(parents=True)
    for n in names:
        (root / n).write_bytes(n.encode() * 10)
    files = [{"path": n, "duration_s": 100.0, "tier": "lt60"} for n in names]
    return root, {"schema": corpus.SCHEMA, "params": {"seed": 1}, "files": files}


def test_materialize_hardlinks_each_file_and_never_copies(tmp_path: Path) -> None:
    root, sel = _corpus(tmp_path, ["a.mp4", "sub/tier3_x.mp4"])
    dest = tmp_path / "watch" / "sel"
    names = corpus.materialize(sel, root, dest)
    assert names == ["00000_a.mp4", "00001_tier3_x.mp4"]
    assert (dest / names[0]).samefile(root / "a.mp4")
    assert (dest / names[1]).stat().st_nlink == 2
    assert not any(p.is_symlink() for p in dest.iterdir())


def test_a_bad_source_links_nothing_and_a_rerun_is_accepted(tmp_path: Path) -> None:
    root, sel = _corpus(tmp_path, ["a.mp4"])
    sel["files"].append({"path": "gone.mp4", "duration_s": 1.0, "tier": "lt60"})
    dest = tmp_path / "d"
    with pytest.raises(ValueError, match="gone.mp4"):
        corpus.materialize(sel, root, dest)
    assert not dest.exists()
    sel["files"].pop()
    corpus.materialize(sel, root, dest)
    assert corpus.materialize(sel, root, dest) == ["00000_a.mp4"]


def test_a_source_outside_the_corpus_root_is_refused(tmp_path: Path) -> None:
    root, sel = _corpus(tmp_path, ["a.mp4"])
    (tmp_path / "secret.txt").write_text("x")
    (root / "esc.mp4").symlink_to(tmp_path / "secret.txt")
    sel["files"] = [{"path": "esc.mp4", "duration_s": 1.0, "tier": "lt60"}]
    with pytest.raises(ValueError, match="esc.mp4"):
        corpus.materialize(sel, root, tmp_path / "d")
    sel["files"] = [{"path": "../secret.txt", "duration_s": 1.0, "tier": "lt60"}]
    with pytest.raises(ValueError):
        corpus.materialize(sel, root, tmp_path / "d")


def test_a_name_clash_with_another_file_is_never_overwritten(tmp_path: Path) -> None:
    root, sel = _corpus(tmp_path, ["a.mp4"])
    dest = tmp_path / "d"
    dest.mkdir()
    (dest / "00000_a.mp4").write_text("mine")
    with pytest.raises(ValueError, match="another file"):
        corpus.materialize(sel, root, dest)
    assert (dest / "00000_a.mp4").read_text() == "mine"


def test_another_filesystem_is_refused_not_copied_or_symlinked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, sel = _corpus(tmp_path, ["a.mp4"])
    monkeypatch.setattr(corpus, "same_filesystem", lambda a, b: False)
    dest = tmp_path / "other"
    with pytest.raises(ValueError, match="different filesystems"):
        corpus.materialize(sel, root, dest)
    assert list(dest.iterdir()) == []


def test_a_link_the_kernel_refuses_is_reported_not_worked_around(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, sel = _corpus(tmp_path, ["a.mp4"])

    def _exdev(src: Any, dst: Any) -> None:
        raise OSError(18, "cross-device")

    monkeypatch.setattr(corpus.os, "link", _exdev)
    with pytest.raises(ValueError, match="EXDEV"):
        corpus.materialize(sel, root, tmp_path / "d")
    assert list((tmp_path / "d").iterdir()) == []


def test_cli_materialize_writes_selection_json_beside_the_folder_only(
    tmp_path: Path,
) -> None:
    root = tmp_path / "corpus"
    root.mkdir()
    for i in range(3):
        (root / f"f{i}.mp4").write_bytes(b"x")
    manifest = _manifest(tmp_path, [(f"f{i}.mp4", (10 + i) * MIN, "ok") for i in range(3)])
    watch = tmp_path / "watch"
    watch.mkdir()
    before = {p.name for p in tmp_path.iterdir()}
    rc = corpus.main(
        [
            "--manifest",
            str(manifest),
            "--select",
            "soak",
            "--seed",
            "2",
            "--corpus-root",
            str(root),
            "--materialize",
            str(watch / "sel"),
        ]
    )
    assert rc == 0
    assert {p.name for p in tmp_path.iterdir()} == before  # nothing new beside the watch dir
    assert {p.name for p in watch.iterdir()} == {"sel", "sel.selection.json"}
    doc = json.loads((watch / "sel.selection.json").read_text())
    assert doc["params"]["seed"] == 2 and doc["materialized"] == "sel"
    assert sorted(f["link"] for f in doc["files"]) == sorted(
        p.name for p in (watch / "sel").iterdir()
    )
