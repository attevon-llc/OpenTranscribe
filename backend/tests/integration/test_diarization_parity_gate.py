"""Diarization parity gate: DER/JER of the CURRENT engine against hand and corpus references.

The diarization accuracy gate (it replaced a manual DER script). It drives the engine the worker
resolves through ``ModelManager.get_diarizer()`` (the sidecar today, the engine later) over the
Karpathy 10-minute clip and two AMI test meetings, scores with the parity scorers, and runs
``scripts/parity_gate.py --family diar`` against the recorded smoke-set baseline.

Needs the live dev stack, a GPU and the NAS corpora; pending M0 / the wave run.

The scored region is the audio length. ``reference.rttm`` labels the whole 66-minute Karpathy
video while the clip is its first 10 minutes: scoring without cropping reports DER of about
0.86 for every engine, which reads as a catastrophic regression and is only an artefact.

Recording the baseline (once, on the v0.7.0 engine)::

    PARITY_RECORD_BASELINE=1 pytest -m "integration and gpu" \\
        tests/integration/test_diarization_parity_gate.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.compose_project import compose_service_container
from tests.integration.diar_gate_inputs import rebase_thresholds
from tests.integration.diar_gate_inputs import reference_doc

pytestmark = [pytest.mark.integration, pytest.mark.gpu]

_REPO = Path(__file__).resolve().parents[3]
_SCRIPTS = _REPO / "scripts"
_KARPATHY = Path(
    "/mnt/nvm/repos/transcribe-app/benchmark/diarization-boundary/karpathy/karpathy_kwSVtQ7dziU"
)
_SPEECH = Path("/mnt/nas/datasets/speech")
_BASELINE = _REPO / "docs" / "benchmark-results" / "v080" / "baseline" / "scores_diar_gate.json"
_CONTAINER_DIR = "/tmp/diar_gate"  # noqa: S108 -- inside the worker container, removed after the run
_KARPATHY_SECONDS = 600.0
_MAX_ABSOLUTE_DER = 0.15  # "parity" means nothing if the engine is simply bad


def _recordings() -> list[dict]:
    """The three recordings: id, audio path, reference RTTM, corpus, duration."""
    corpus = json.loads((_REPO / "docs/benchmark-corpus/parity_ami_test16.json").read_text())
    ami = [
        {
            "id": e["recording_id"],
            "audio": _SPEECH / e["filename"],
            "rttm": _SPEECH / e["reference_rttm"],
            "corpus": "ami",
            "duration": e["duration_s"],
        }
        for e in corpus["files"][:2]
    ]
    karpathy = {
        "id": "karpathy_10m",
        "audio": _KARPATHY / "karpathy_10m.wav",
        "rttm": _KARPATHY / "reference.rttm",
        "corpus": "karpathy",
        "duration": _KARPATHY_SECONDS,
    }
    return [karpathy, *ami]


def _run(args: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, timeout=7200, check=False, **kwargs)


def _diarize_in_worker(container: str, recordings: list[dict], hyp_dir: Path) -> None:
    _run(["docker", "exec", container, "mkdir", "-p", _CONTAINER_DIR])
    try:
        pairs = []
        for rec in recordings:
            target = f"{_CONTAINER_DIR}/{rec['id']}.wav"
            copied = _run(["docker", "cp", str(rec["audio"]), f"{container}:{target}"])
            assert copied.returncode == 0, copied.stderr
            pairs.append(f"{rec['id']}={target}")
        probe = (Path(__file__).parent / "diar_parity_probe.py").read_text()
        proc = _run(["docker", "exec", "-i", container, "python3", "-", *pairs], input=probe)
        assert proc.returncode == 0, f"probe failed: {proc.stderr[-2000:]!r}"
    finally:
        _run(["docker", "exec", container, "rm", "-rf", _CONTAINER_DIR])
    hyps = [ln[4:] for ln in proc.stdout.splitlines() if ln.startswith("HYP=")]
    assert len(hyps) == len(recordings), f"probe printed {len(hyps)} hypotheses: {proc.stdout!r}"
    hyp_dir.mkdir(parents=True)
    for line in hyps:
        doc = json.loads(line)
        (hyp_dir / f"{doc['recording_id']}.json").write_text(line)


def test_engine_der_stays_within_the_recorded_baseline(tmp_path):
    container = compose_service_container("celery-worker")
    if not container:
        pytest.skip("no running celery-worker in this compose project; start ./opentr.sh start dev")
    recordings = _recordings()
    missing = [str(r[k]) for r in recordings for k in ("audio", "rttm") if not r[k].exists()]
    if missing:
        pytest.skip(f"corpus files not mounted: {missing[:3]}")

    hyp_dir, ref_dir, scores = tmp_path / "hyp", tmp_path / "ref", tmp_path / "scores.json"
    ref_dir.mkdir()
    _diarize_in_worker(container, recordings, hyp_dir)
    for rec in recordings:
        doc = reference_doc(rec["id"], rec["corpus"], str(rec["rttm"]), rec["duration"])
        (ref_dir / f"{rec['id']}.json").write_text(json.dumps(doc))

    scored = _run(
        [sys.executable, str(_SCRIPTS / "score_diar_parity.py"),
         "--hyp", str(hyp_dir), "--ref", str(ref_dir), "--out", str(scores)]
    )  # fmt: skip
    assert scored.returncode == 0, scored.stderr
    aggregate = json.loads(scores.read_text())["aggregate"]
    aggregate = aggregate.get("metrics", aggregate)
    assert aggregate["der_collar_0.25"]["value"] <= _MAX_ABSOLUTE_DER

    if os.environ.get("PARITY_RECORD_BASELINE") == "1":
        _BASELINE.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(scores, _BASELINE)
        return
    if not _BASELINE.exists():
        pytest.skip(f"no baseline at {_BASELINE}; record it with PARITY_RECORD_BASELINE=1 (M0)")

    thresholds = json.loads((_REPO / "docs/benchmark-corpus/parity_thresholds.json").read_text())
    rebased = tmp_path / "thresholds.json"
    rebased.write_text(json.dumps(rebase_thresholds(thresholds, str(_BASELINE))))
    gate = _run(
        [sys.executable, str(_SCRIPTS / "parity_gate.py"), "--scores", str(scores),
         "--thresholds", str(rebased), "--family", "diar"]
    )  # fmt: skip
    assert gate.returncode == 0, gate.stdout + gate.stderr
