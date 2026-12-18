"""Every file a checksum manifest names is tracked by git.

The ``*.bin`` and ``*.safetensors`` rules in ``.gitignore`` silently dropped oracle fixtures
twice (the synthetic Whisper safetensors, then ``gelu/gelu_f16.bin``, fixed in fdf393d8c): the
manifest named the file, the working tree had it, the commit did not, and a fresh checkout failed.
A manifest (``MANIFEST.sha256``, ``*.sha256``, ``SHA256SUMS``) lists ``<hash>  <path>`` lines with
paths relative to the manifest's directory; each must appear in ``git ls-files``.

A manifest that deliberately describes git-ignored data is excluded by NAME in ``_IGNORED_DATA``,
with a reason, never by pattern.
"""

from __future__ import annotations

import functools
import re
import subprocess
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
_ROOTS = (
    "engine",
    "backend/tests/fixtures",
    "backend/third_party",
    "docs/results/benchmark-corpus",
    "docs/results/benchmarks",
    "scripts",
)
_SKIP_DIRS = {"node_modules", "target", "venv", ".venv", ".git"}
_LINE = re.compile(r"^[0-9a-fA-F]{64}\s+\*?(?P<path>\S.*)$")

# Manifest (repo-relative) -> why its files are not in git.
_IGNORED_DATA = {
    "backend/third_party/fonts/SHA256SUMS": (
        "pins the upstream Noto font files the Docker image downloads to "
        "/usr/share/fonts/opentranscribe/; the fonts are never committed (NOTICE, OFL.txt only)"
    ),
    "docs/results/benchmark-corpus/parity_refs.sha256": (
        "hashes of the parity reference files built under benchmark/parity_refs/ in the main "
        "checkout, which is git-ignored by design (the v0.8.0 engine baseline design notes)"
    ),
    "docs/results/benchmark-corpus/parity_refs_karpathy.sha256": (
        "same as parity_refs.sha256, for the hand-labelled Karpathy corpus; the reference files "
        "are git-ignored"
    ),
    "docs/results/benchmarks/v080/hyp.sha256": (
        "hashes of ASR hypothesis outputs the benchmark writes at run time; the outputs are "
        "git-ignored by design (the v0.8.0 engine baseline design notes)"
    ),
    "docs/results/benchmarks/v080/video_fixtures.sha256": (
        "hashes of large benchmark video fixtures kept off git; "
        "the v0.8.0 engine baseline design notes"
    ),
    "docs/results/benchmark-corpus/speaker_bank.sha256": (
        "pins the speaker bank under the main checkout's git-ignored benchmark/speaker_bank/ "
        "(scripts/bench/speaker_bank/CLAUDE.md); committed empty until the first bank run fills it"
    ),
    "engine/crates/ot-encoder/tests/fixtures/real/MANIFEST.sha256": (
        "pins the real-model encoder oracle outputs that reference_real.rs reads from "
        "OT_ENCODER_REAL_DIR (.claude/work/model-parity/encoder-real), outside git by design"
    ),
    "engine/crates/ot-encoder/tests/fixtures/real-relpos/MANIFEST.sha256": (
        "pins the MPNet and DeBERTa real-model oracle outputs (42 MB) that relpos_refs.py real "
        "writes to OT_ENCODER_RELPOS_DIR (.claude/work/model-parity/encoder-relpos), outside git "
        "by design like the sibling real/ manifest; device_gpu.rs hashes them against this file"
    ),
    "engine/crates/ot-encoder/tests/fixtures/real-wav2vec2/MANIFEST.sha256": (
        "pins the gender-model oracle clips and outputs that wav2vec2_refs.py real writes to "
        "OT_ENCODER_W2V_DIR; the clips are cut from third-party recordings that are not "
        "redistributable (Karpathy, AMI, ICSI), so only the sha256 lines are committed"
    ),
    "engine/crates/ot-encoder/tests/fixtures/real-wav2vec2/align-en.sha256": (
        "pins the alignment-model (align-en) oracle that wav2vec2_refs.py writes with --manifest "
        "to .claude/work/model-parity/encoder-real/align-en, outside git; it is computed over "
        "the same non-redistributable third-party recordings as the sibling MANIFEST.sha256, so "
        "only the sha256 lines are committed"
    ),
    "engine/crates/ot-engine-text/tests/fixtures/gliner_real.sha256": (
        "pins the recorded real GLiNER-PII calls over PII-300, PII-ADV, Nemotron-PII and the "
        "baseline-3 and Earnings-21 transcripts that scripts/bench/pii_oracle/dump_patterns.py "
        "--gliner real writes to .claude/work/model-parity/gliner-real; third-party text, so "
        "only the sha256 lines are committed (gliner_parity.rs header)"
    ),
    "engine/crates/ot-engine-text/tests/fixtures/gliner_refs.sha256": (
        "pins the GLiNER forward-pass oracle (pii, e21, edge) that scripts/bench/encoder_oracle/"
        "gliner_refs.py writes to .claude/work/model-parity/gliner-refs; the e21 case is "
        "Earnings-21 text (CC BY-SA 4.0), so the outputs stay outside git"
    ),
    "engine/crates/ot-pii/tests/fixtures/third_party.sha256": (
        "pins the third-party pattern-oracle sets (b3, b3v070, e21, nemo500) that "
        "scripts/bench/pii_oracle/dump_patterns.py writes outside git; its header says only the "
        "sha256 is committed for them, the in-house sets beside it are committed in full"
    ),
    "engine/crates/ot-spacy/tests/fixtures/pipeline_parity.sha256": (
        "pins the RF-S3 whole-pipeline oracle dumps over Earnings-21 and baseline-3 inputs "
        "(CC BY-SA 4.0 third-party text) in .claude/work/model-parity/spacy; the manifest's "
        "own header says none of them are committed"
    ),
    "engine/crates/ot-spacy/tests/fixtures/s1_oracle.sha256": (
        "pins the spaCy token oracle dumps in .claude/work/model-parity/spacy/, outside git "
        "(the manifest's own header says so)"
    ),
    "engine/crates/ot-spacy/tests/fixtures/tok_e21.sha256": (
        "pins Earnings-21 tokenizer windows (CC BY-SA 4.0 third-party text, never committed) in "
        "the git-ignored benchmark/model_parity/spacy/"
    ),
    "engine/crates/ot-spacy-nn/tests/fixtures/e21-final.sha256": (
        "pins every Earnings-21 turn under the git-ignored benchmark/model_parity/spacy-nn/e21 "
        "(third-party text; tests/nn/main.rs)"
    ),
    "engine/crates/ot-spacy-nn/tests/fixtures/e21-goldens.sha256": (
        "pins the Earnings-21 goldens under the git-ignored benchmark/model_parity/spacy-nn/goldens "
        "or OT_SPACY_E21_GOLDENS (third-party text; tests/nn/main.rs)"
    ),
}


def _tracked() -> set[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=_REPO, check=True, capture_output=True, text=True
    ).stdout
    return {p for p in out.split("\0") if p}


@functools.cache
def _manifests() -> list[Path]:
    found: list[Path] = []
    for root in _ROOTS:
        base = _REPO / root
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if _SKIP_DIRS & set(path.relative_to(_REPO).parts):
                continue
            if path.is_file() and (path.suffix == ".sha256" or path.name == "SHA256SUMS"):
                found.append(path)
    return sorted(found)


def _listed(manifest: Path) -> list[str]:
    rel_dir = manifest.parent.relative_to(_REPO)
    paths = []
    for line in manifest.read_text().splitlines():
        match = _LINE.match(line.strip())
        if match:
            paths.append((rel_dir / match["path"]).as_posix())
    return paths


def test_the_scan_finds_the_known_manifests() -> None:
    names = {m.relative_to(_REPO).as_posix() for m in _manifests()}
    assert "engine/crates/ot-whisper/tests/fixtures/gelu/MANIFEST.sha256" in names
    assert len(names) >= 5


def test_every_ignored_data_exclusion_has_a_reason() -> None:
    assert all(reason.strip() for reason in _IGNORED_DATA.values())


def test_every_file_a_manifest_names_is_tracked() -> None:
    """One test over every manifest: the repo scan runs in the test body, not at collection."""
    tracked = _tracked()
    checked: list[str] = []
    problems: list[str] = []
    for manifest in _manifests():
        rel = manifest.relative_to(_REPO).as_posix()
        if rel in _IGNORED_DATA:
            continue
        checked.append(rel)
        listed = _listed(manifest)
        if not listed:
            problems.append(f"{rel} lists no files; the parser or the manifest is wrong")
            continue
        untracked = [p for p in listed if p not in tracked]
        if untracked:
            problems.append(
                f"{rel} names files git does not track (a .gitignore rule such as *.bin or "
                f"*.safetensors dropped them): {untracked}. `git add -f` them, or add a "
                f"negation to .gitignore."
            )
    assert checked, "no manifest outside _IGNORED_DATA was checked; the scan is vacuous"
    assert not problems, "\n".join(problems)
